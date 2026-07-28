"""Fantia HTTP クライアント（認証・CSRF・API）。"""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from threading import Lock
from typing import Any

import httpx

from fantia_downloader.errors import (
    AuthenticationError,
    CsrfError,
    PermanentDownloadError,
    RetryableDownloadError,
)

logger = logging.getLogger(__name__)

ROOT = "https://fantia.jp"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
_CSRF_RE = re.compile(
    r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)


class FantiaClient:
    """_session_id と CSRF を用いて Fantia にアクセスする。

    CSRF は初期取得後に再利用し、API が 403 のときだけ取り直して 1 回再試行する。
    """

    def __init__(
        self,
        session_id: str,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        request_interval: float = 0.5,
        timeout: float = 60.0,
        download_timeout: float = 600.0,
        max_retries: int = 3,
    ) -> None:
        self._request_interval = request_interval
        self._last_request_at = 0.0
        self._csrf_token: str | None = None
        self._max_retries = max_retries
        self._download_timeout = download_timeout
        self._lock = Lock()
        self._client = httpx.Client(
            base_url=ROOT,
            cookies={"_session_id": session_id},
            headers={
                "User-Agent": user_agent,
                "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
            },
            follow_redirects=True,
            timeout=timeout,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> FantiaClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @property
    def csrf_token(self) -> str | None:
        return self._csrf_token

    def ensure_session(self) -> None:
        """トップページから CSRF を取り、セッションが使えることを確認する。"""
        self.refresh_csrf()
        logger.info("セッション確認に成功した（CSRF 取得済み）")

    def refresh_csrf(self) -> str:
        """トップページから CSRF を取り直す。"""
        self.get_html("/")
        if not self._csrf_token:
            raise CsrfError("csrf-token を HTML から抽出できなかった")
        return self._csrf_token

    def get_html(self, path: str, *, params: dict[str, Any] | None = None) -> str:
        """HTML ページを取得し、応答にあれば CSRF を更新する。"""
        response = self._request(
            "GET",
            path,
            params=params,
            headers={
                "Accept": (
                    "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
                ),
            },
        )
        html = response.text
        self._update_csrf(html)
        return html

    def get_json(self, path: str) -> dict[str, Any]:
        """JSON API を取得する。403 時は CSRF を更新して 1 回だけ再試行する。"""
        return self._get_json_with_csrf_retry(path)

    def fetch_post(self, post_id: str) -> dict[str, Any]:
        """投稿詳細 API を呼び出す（CSRF は再利用）。"""
        data = self._get_json_with_csrf_retry(f"/api/v1/posts/{post_id}")
        post = data.get("post")
        if not isinstance(post, dict):
            raise ValueError(f"投稿 {post_id} の応答に post が無い")
        return post

    def download_to_file(self, url: str, dest: Path) -> dict[str, str]:
        """メディアをストリーミングで dest に保存する。

        応答ボディはメモリに載せない。リクエスト開始間隔だけロックで制御する。
        """
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            wait_before_retry: float | None = None
            self._begin_request()
            try:
                with self._client.stream(
                    "GET",
                    url,
                    headers={
                        "Accept": "*/*",
                        "Referer": f"{ROOT}/",
                    },
                    timeout=self._download_timeout,
                    follow_redirects=True,
                ) as response:
                    status = response.status_code
                    if status == 401:
                        raise AuthenticationError(f"認証失敗 (401): {url}")
                    if status == 403:
                        raise AuthenticationError(f"アクセス拒否 (403): {url}")
                    if status == 404:
                        raise PermanentDownloadError(
                            f"リソースが見つからない (404): {url}"
                        )
                    if status == 429 or status >= 500:
                        retry_after = _parse_retry_after(response)
                        wait_before_retry = (
                            retry_after
                            if retry_after is not None
                            else min(2 ** (attempt - 1), 30)
                        )
                        # エラーボディを消費して接続を返す
                        response.read()
                        last_error = RetryableDownloadError(f"HTTP {status}: {url}")
                        logger.warning(
                            "一時エラー %s (attempt %s/%s)。%.1f 秒待機する",
                            status,
                            attempt,
                            self._max_retries,
                            wait_before_retry,
                        )
                    elif status >= 400:
                        response.read()
                        raise PermanentDownloadError(f"HTTP {status}: {url}")
                    else:
                        headers = {
                            "content-type": response.headers.get("content-type", ""),
                            "content-length": response.headers.get(
                                "content-length", ""
                            ),
                        }
                        written = 0
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with dest.open("wb") as fh:
                            for chunk in response.iter_bytes(chunk_size=256 * 1024):
                                if chunk:
                                    fh.write(chunk)
                                    written += len(chunk)
                            fh.flush()
                            os.fsync(fh.fileno())

                        content_length = headers.get("content-length") or ""
                        if content_length.isdigit():
                            expected = int(content_length)
                            if expected > 0 and written != expected:
                                raise RetryableDownloadError(
                                    f"サイズ不一致: expected={expected} actual={written}"
                                )
                        return headers
            except (PermanentDownloadError, AuthenticationError):
                raise
            except (RetryableDownloadError, httpx.TransportError, OSError, TimeoutError) as exc:
                last_error = (
                    exc
                    if isinstance(exc, RetryableDownloadError)
                    else RetryableDownloadError(str(exc))
                )
                wait_before_retry = wait_before_retry or min(2 ** (attempt - 1), 30)

            if wait_before_retry is not None and attempt < self._max_retries:
                time.sleep(wait_before_retry)
                continue
            break

        assert last_error is not None
        raise last_error

    def _begin_request(self) -> None:
        """リクエスト開始前の間隔制御（本体の読み取りはロック外）。"""
        with self._lock:
            self._throttle()
            self._mark_request()

    def _get_json_with_csrf_retry(self, path: str) -> dict[str, Any]:
        if not self._csrf_token:
            self.refresh_csrf()

        response = self._request_raw(
            "GET",
            path,
            headers=self._api_headers(),
            treat_403_as_soft=True,
        )
        if response.status_code == 403:
            logger.warning("API が 403 を返したため CSRF を更新して再試行する: %s", path)
            self.refresh_csrf()
            response = self._request_raw(
                "GET",
                path,
                headers=self._api_headers(),
                treat_403_as_soft=True,
            )
            if response.status_code == 403:
                raise AuthenticationError(
                    f"API が CSRF 再取得後も 403 を返した: {path}"
                )

        self._raise_for_status(response, path)
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError(f"予期しない JSON 応答: {path}")
        return data

    def _api_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json, text/plain, */*",
            "X-Requested-With": "XMLHttpRequest",
            "X-CSRF-Token": self._csrf_token or "",
        }

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        response = self._request_raw(
            method,
            url,
            params=params,
            headers=headers,
            timeout=timeout,
        )
        self._raise_for_status(response, url)
        return response

    def _request_raw(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        treat_403_as_soft: bool = False,
        timeout: float | None = None,
    ) -> httpx.Response:
        last_error: Exception | None = None
        request_timeout = timeout

        for attempt in range(1, self._max_retries + 1):
            wait_before_retry: float | None = None
            with self._lock:
                self._throttle()
                try:
                    response = self._client.request(
                        method,
                        url,
                        params=params,
                        headers=headers,
                        timeout=request_timeout,
                    )
                except httpx.TransportError as exc:
                    last_error = RetryableDownloadError(str(exc))
                    self._mark_request()
                    wait_before_retry = min(2 ** (attempt - 1), 30)
                else:
                    self._mark_request()
                    status = response.status_code

                    if status == 401:
                        raise AuthenticationError(f"認証失敗 (401): {url}")
                    if status == 403 and treat_403_as_soft:
                        return response
                    if status == 403:
                        raise AuthenticationError(f"アクセス拒否 (403): {url}")
                    if status == 404:
                        raise PermanentDownloadError(
                            f"リソースが見つからない (404): {url}"
                        )
                    if status == 429 or status >= 500:
                        retry_after = _parse_retry_after(response)
                        wait_before_retry = (
                            retry_after
                            if retry_after is not None
                            else min(2 ** (attempt - 1), 30)
                        )
                        logger.warning(
                            "一時エラー %s (attempt %s/%s)。%.1f 秒待機する: %s",
                            status,
                            attempt,
                            self._max_retries,
                            wait_before_retry,
                            url,
                        )
                        last_error = RetryableDownloadError(f"HTTP {status}: {url}")
                    elif status >= 400:
                        raise PermanentDownloadError(f"HTTP {status}: {url}")
                    else:
                        return response

            if wait_before_retry is not None and attempt < self._max_retries:
                time.sleep(wait_before_retry)
                continue

        assert last_error is not None
        raise last_error

    def _raise_for_status(self, response: httpx.Response, url: str) -> None:
        status = response.status_code
        if status == 401:
            raise AuthenticationError(f"認証失敗 (401): {url}")
        if status == 403:
            raise AuthenticationError(f"アクセス拒否 (403): {url}")
        if status == 404:
            raise PermanentDownloadError(f"リソースが見つからない (404): {url}")
        if status == 429 or status >= 500:
            raise RetryableDownloadError(f"HTTP {status}: {url}")
        if status >= 400:
            raise PermanentDownloadError(f"HTTP {status}: {url}")

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request_at
        wait = self._request_interval - elapsed
        if wait > 0:
            time.sleep(wait)

    def _mark_request(self) -> None:
        self._last_request_at = time.monotonic()

    def _update_csrf(self, html: str) -> None:
        match = _CSRF_RE.search(html)
        if match:
            self._csrf_token = match.group(1)
            logger.debug("CSRF トークンを更新した")


def _parse_retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None
