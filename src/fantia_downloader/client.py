"""Fantia HTTP クライアント（認証・CSRF・API）。"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.cookiejar import Cookie
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import urljoin

import httpx

from fantia_downloader.errors import (
    AuthenticationError,
    CsrfError,
    PermanentDownloadError,
    RetryableDownloadError,
    StructureError,
)
from fantia_downloader.util import (
    looks_like_html_or_json,
    redact_url,
    validate_download_url,
)

logger = logging.getLogger(__name__)

ROOT = "https://fantia.jp"
DEFAULT_USER_AGENT = "fantia-downloader/0.1 (+https://github.com/fluxrozin/fantia-downloader)"
_REJECTED_MEDIA_CONTENT_TYPES = frozenset(
    {
        "text/html",
        "application/json",
        "application/problem+json",
        "text/json",
    }
)
_SIGNIN_MARKERS = ("/sessions/signin", "/signin", "/login")
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_MEDIA_REDIRECTS = 5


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
        if request_interval < 0:
            raise ValueError("request_interval は 0 以上である")
        if max_retries < 1:
            raise ValueError("max_retries は 1 以上である")
        self._request_interval = request_interval
        self._last_request_at = 0.0
        self._blocked_until = 0.0
        self._csrf_token: str | None = None
        self._max_retries = max_retries
        self._download_timeout = download_timeout
        self._lock = Lock()
        self._client = httpx.Client(
            base_url=ROOT,
            cookies=create_fantia_cookies(session_id),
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
        """CSRF を取得し、/api/v1/me でログイン状態を確認する。"""
        self.refresh_csrf()
        data = self.get_json("/api/v1/me")
        if not is_authenticated_me_response(data):
            raise AuthenticationError("Fantiaへのログインを確認できなかった")
        logger.info("セッション確認に成功した（ログイン確認済み）")

    def refresh_csrf(self) -> str:
        """トップページから CSRF を取り直す。"""
        self._csrf_token = None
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
        _assert_not_signin_response(response)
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

    def probe_media_headers(self, url: str) -> dict[str, str] | None:
        """可能なら HEAD でメディアメタを取得する。

        405 など HEAD 非対応は None。401/403 は AuthenticationError。
        一時エラーは GET と同様に再試行する。
        """
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            wait_before_retry: float | None = None
            self._begin_request()
            try:
                response = self._request_media_with_safe_redirects(
                    "HEAD",
                    url,
                    headers={
                        "Accept": "*/*",
                        "Referer": f"{ROOT}/",
                    },
                )
            except PermanentDownloadError:
                raise
            except AuthenticationError:
                raise
            except httpx.TransportError as exc:
                logger.debug("HEAD 失敗: %s (%s)", redact_url(url), exc)
                if attempt >= self._max_retries:
                    return None
                wait_before_retry = min(2 ** (attempt - 1), 30)
                time.sleep(wait_before_retry)
                continue

            status = response.status_code
            final = str(response.url) if response.url else url
            if status in {401, 403}:
                raise AuthenticationError(
                    f"HEAD 認証失敗 ({status}): {redact_url(final)}"
                )
            if status == 429:
                retry_after = _parse_retry_after(response)
                wait_before_retry = (
                    retry_after if retry_after is not None else min(2 ** (attempt - 1), 30)
                )
                self._set_blocked_until(wait_before_retry)
                last_error = RetryableDownloadError(
                    f"HEAD HTTP 429: {redact_url(final)}"
                )
                logger.warning(
                    "HEAD 一時エラー 429 (attempt %s/%s)。%.1f 秒待機する",
                    attempt,
                    self._max_retries,
                    wait_before_retry,
                )
            elif status == 405 or status == 501:
                logger.debug("HEAD 非対応 (%s): %s", status, redact_url(url))
                return None
            elif status >= 500:
                wait_before_retry = min(2 ** (attempt - 1), 30)
                last_error = RetryableDownloadError(
                    f"HEAD HTTP {status}: {redact_url(final)}"
                )
                logger.warning(
                    "HEAD 一時エラー %s (attempt %s/%s)。%.1f 秒待機する",
                    status,
                    attempt,
                    self._max_retries,
                    wait_before_retry,
                )
            elif status >= 400:
                raise PermanentDownloadError(
                    f"HEAD HTTP {status}: {redact_url(final)}"
                )
            else:
                validate_download_url(final)
                return _extract_media_headers(response)

            if wait_before_retry is not None and attempt < self._max_retries:
                time.sleep(wait_before_retry)
                continue
            break

        if last_error is not None:
            raise last_error
        return None

    def download_to_file(
        self,
        url: str,
        dest: Path,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        compute_sha256: bool = True,
        hash_max_bytes: int | None = None,
    ) -> dict[str, str]:
        """メディアをストリーミングで dest に保存する。

        応答ボディはメモリに載せない。リクエスト開始間隔だけロックで制御する。
        Content-Type / 最終 URL は書き込み前に検証する。
        条件付きヘッダで 304 のときは not_modified=1 を返す。
        リダイレクトは接続前に各 Location を検証する。
        """
        validate_download_url(url)
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            wait_before_retry: float | None = None
            self._begin_request()
            current = url
            try:
                req_headers = {
                    "Accept": "*/*",
                    "Referer": f"{ROOT}/",
                }
                if etag:
                    req_headers["If-None-Match"] = etag
                if last_modified:
                    req_headers["If-Modified-Since"] = last_modified

                for _redirect in range(_MAX_MEDIA_REDIRECTS + 1):
                    validate_download_url(current)
                    with self._client.stream(
                        "GET",
                        current,
                        headers=req_headers,
                        timeout=self._download_timeout,
                        follow_redirects=False,
                    ) as response:
                        status = response.status_code
                        if status in _REDIRECT_STATUSES:
                            location = response.headers.get("location")
                            if not location:
                                raise PermanentDownloadError(
                                    f"Locationのないリダイレクト: {redact_url(current)}"
                                )
                            response.read()
                            current = urljoin(str(response.url), location)
                            continue

                        safe_url = redact_url(
                            str(response.url) if response.url else current
                        )
                        if status == 304:
                            response.read()
                            return {
                                "not_modified": "1",
                                "content-type": "",
                                "content-length": "",
                                "etag": etag or "",
                                "last-modified": last_modified or "",
                                "sha256": "",
                                "written": "0",
                            }
                        if status == 401:
                            raise AuthenticationError(f"認証失敗 (401): {safe_url}")
                        if status == 403:
                            raise AuthenticationError(f"アクセス拒否 (403): {safe_url}")
                        if status == 404:
                            raise PermanentDownloadError(
                                f"リソースが見つからない (404): {safe_url}"
                            )
                        if status == 429 or status >= 500:
                            retry_after = _parse_retry_after(response)
                            wait_before_retry = (
                                retry_after
                                if retry_after is not None
                                else min(2 ** (attempt - 1), 30)
                            )
                            if status == 429:
                                self._set_blocked_until(wait_before_retry)
                            response.read()
                            last_error = RetryableDownloadError(
                                f"HTTP {status}: {safe_url}"
                            )
                            logger.warning(
                                "一時エラー %s (attempt %s/%s)。%.1f 秒待機する",
                                status,
                                attempt,
                                self._max_retries,
                                wait_before_retry,
                            )
                            break
                        if status >= 400:
                            response.read()
                            raise PermanentDownloadError(f"HTTP {status}: {safe_url}")

                        validate_download_url(str(response.url))
                        _assert_media_response(response, current)
                        headers = _extract_media_headers(response)
                        digest = hashlib.sha256() if compute_sha256 else None
                        written = 0
                        hashing = compute_sha256
                        first_chunk_checked = False
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with dest.open("wb") as fh:
                            for chunk in response.iter_bytes(chunk_size=256 * 1024):
                                if chunk:
                                    if not first_chunk_checked:
                                        first_chunk_checked = True
                                        content_type = (
                                            headers.get("content-type") or ""
                                        ).split(";", 1)[0].strip().lower()
                                        if (
                                            not content_type
                                            or content_type
                                            == "application/octet-stream"
                                        ) and looks_like_html_or_json(chunk):
                                            raise AuthenticationError(
                                                "メディアの代わりに HTML/JSON らしき"
                                                f" 応答が返された: {safe_url}"
                                            )
                                    fh.write(chunk)
                                    written += len(chunk)
                                    if hashing and digest is not None:
                                        if (
                                            hash_max_bytes is not None
                                            and written > hash_max_bytes
                                        ):
                                            hashing = False
                                            digest = None
                                        else:
                                            digest.update(chunk)
                            fh.flush()
                            os.fsync(fh.fileno())

                        if written == 0:
                            raise PermanentDownloadError(
                                f"空の応答を拒否した: {safe_url}"
                            )

                        content_length = headers.get("content-length") or ""
                        if content_length.isdigit():
                            expected = int(content_length)
                            if expected > 0 and written != expected:
                                raise RetryableDownloadError(
                                    f"サイズ不一致: expected={expected} actual={written}"
                                )
                        headers["written"] = str(written)
                        headers["sha256"] = (
                            digest.hexdigest() if digest is not None else ""
                        )
                        headers["not_modified"] = "0"
                        return headers
                else:
                    raise PermanentDownloadError("リダイレクト回数が上限を超えた")
            except (PermanentDownloadError, AuthenticationError, OSError):
                raise
            except (RetryableDownloadError, httpx.TransportError, TimeoutError) as exc:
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

    def _request_media_with_safe_redirects(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        max_redirects: int = _MAX_MEDIA_REDIRECTS,
    ) -> httpx.Response:
        """メディア向けリクエスト。各リダイレクト先を接続前に検証する。"""
        current = url
        for _ in range(max_redirects + 1):
            validate_download_url(current)
            response = self._client.request(
                method,
                current,
                headers=headers,
                follow_redirects=False,
                timeout=self._download_timeout,
            )
            if response.status_code not in _REDIRECT_STATUSES:
                return response
            location = response.headers.get("location")
            if not location:
                raise PermanentDownloadError(
                    f"Locationのないリダイレクト: {redact_url(current)}"
                )
            current = urljoin(str(response.url), location)
        raise PermanentDownloadError("リダイレクト回数が上限を超えた")

    def _begin_request(self) -> None:
        """リクエスト開始前の間隔制御（本体の読み取りはロック外）。"""
        with self._lock:
            self._throttle()
            self._mark_request()

    def _set_blocked_until(self, wait_seconds: float) -> None:
        deadline = time.monotonic() + max(0.0, wait_seconds)
        with self._lock:
            if deadline > self._blocked_until:
                self._blocked_until = deadline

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
        content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
        if content_type and "json" not in content_type:
            raise StructureError(
                f"JSON 以外の Content-Type を受け取った: {path} ({content_type})"
            )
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
                    safe_url = redact_url(str(url))

                    if status == 401:
                        raise AuthenticationError(f"認証失敗 (401): {safe_url}")
                    if status == 403 and treat_403_as_soft:
                        return response
                    if status == 403:
                        raise AuthenticationError(f"アクセス拒否 (403): {safe_url}")
                    if status == 404:
                        raise PermanentDownloadError(
                            f"リソースが見つからない (404): {safe_url}"
                        )
                    if status == 429 or status >= 500:
                        retry_after = _parse_retry_after(response)
                        wait_before_retry = (
                            retry_after
                            if retry_after is not None
                            else min(2 ** (attempt - 1), 30)
                        )
                        if status == 429:
                            deadline = time.monotonic() + wait_before_retry
                            if deadline > self._blocked_until:
                                self._blocked_until = deadline
                        logger.warning(
                            "一時エラー %s (attempt %s/%s)。%.1f 秒待機する: %s",
                            status,
                            attempt,
                            self._max_retries,
                            wait_before_retry,
                            safe_url,
                        )
                        last_error = RetryableDownloadError(f"HTTP {status}: {safe_url}")
                    elif status >= 400:
                        raise PermanentDownloadError(f"HTTP {status}: {safe_url}")
                    else:
                        return response

            if wait_before_retry is not None and attempt < self._max_retries:
                time.sleep(wait_before_retry)
                continue

        assert last_error is not None
        raise last_error

    def _raise_for_status(self, response: httpx.Response, url: str) -> None:
        status = response.status_code
        safe_url = redact_url(str(url))
        if status == 401:
            raise AuthenticationError(f"認証失敗 (401): {safe_url}")
        if status == 403:
            raise AuthenticationError(f"アクセス拒否 (403): {safe_url}")
        if status == 404:
            raise PermanentDownloadError(f"リソースが見つからない (404): {safe_url}")
        if status == 429 or status >= 500:
            raise RetryableDownloadError(f"HTTP {status}: {safe_url}")
        if status >= 400:
            raise PermanentDownloadError(f"HTTP {status}: {safe_url}")

    def _throttle(self) -> None:
        now = time.monotonic()
        if self._blocked_until > now:
            time.sleep(self._blocked_until - now)
            now = time.monotonic()
        elapsed = now - self._last_request_at
        wait = self._request_interval - elapsed
        if wait > 0:
            time.sleep(wait)

    def _mark_request(self) -> None:
        self._last_request_at = time.monotonic()

    def _update_csrf(self, html: str) -> None:
        token = extract_csrf_token(html)
        if token:
            self._csrf_token = token
            logger.debug("CSRF トークンを更新した")


def create_fantia_cookies(session_id: str) -> httpx.Cookies:
    """`.fantia.jp` + Secure 付きで _session_id を登録する。"""
    cookies = httpx.Cookies()
    cookies.jar.set_cookie(
        Cookie(
            version=0,
            name="_session_id",
            value=session_id,
            port=None,
            port_specified=False,
            domain=".fantia.jp",
            domain_specified=True,
            domain_initial_dot=True,
            path="/",
            path_specified=True,
            secure=True,
            expires=None,
            discard=True,
            comment=None,
            comment_url=None,
            rest={"HttpOnly": None},
            rfc2109=False,
        )
    )
    return cookies


def validate_media_url(url: str) -> None:
    """後方互換。validate_download_url に委譲する。"""
    validate_download_url(url)


def is_authenticated_me_response(data: dict[str, Any]) -> bool:
    """`/api/v1/me` 応答がログイン済みを示すか判定する。"""
    for key in ("current_user", "user", "me"):
        user = data.get(key)
        if isinstance(user, dict) and user.get("id") is not None:
            return True
    if data.get("id") is not None and any(
        data.get(k) for k in ("name", "email", "login_name", "display_name")
    ):
        return True
    return False


def extract_csrf_token(html: str) -> str | None:
    """HTML から csrf-token meta を属性順に依存せず抽出する。"""
    parser = _CsrfMetaParser()
    try:
        parser.feed(html)
    except Exception:  # noqa: BLE001
        return parser.token
    return parser.token


class _CsrfMetaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.token: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.token is not None or tag.lower() != "meta":
            return
        mapping = {k.lower(): (v or "") for k, v in attrs if k}
        if mapping.get("name", "").lower() != "csrf-token":
            return
        content = mapping.get("content", "").strip()
        if content:
            self.token = content


def _extract_media_headers(response: httpx.Response) -> dict[str, str]:
    return {
        "content-type": response.headers.get("content-type", ""),
        "content-length": response.headers.get("content-length", ""),
        "etag": response.headers.get("etag", ""),
        "last-modified": response.headers.get("last-modified", ""),
    }


def _assert_not_signin_response(response: httpx.Response) -> None:
    final_url = str(response.url).lower() if response.url else ""
    if any(marker in final_url for marker in _SIGNIN_MARKERS):
        raise AuthenticationError(
            f"ログイン画面へリダイレクトされた: {redact_url(str(response.url))}"
        )
    content_type = response.headers.get("content-type", "").lower()
    if "text/html" in content_type:
        text_head = response.text[:2000].lower()
        if 'name="password"' in text_head or "sessions/signin" in text_head:
            raise AuthenticationError("ログインフォームが返された（未認証の可能性）")


def _assert_media_response(response: httpx.Response, request_url: str) -> None:
    final_url = str(response.url) if response.url else request_url
    lowered = final_url.lower()
    if any(marker in lowered for marker in _SIGNIN_MARKERS):
        raise AuthenticationError(
            f"メディアの代わりにログイン画面へリダイレクトされた: {redact_url(final_url)}"
        )

    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type in _REJECTED_MEDIA_CONTENT_TYPES:
        raise AuthenticationError(
            f"メディアの代わりに {content_type} が返された: {redact_url(final_url)}"
        )


def _parse_retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if dt.tzinfo is None:
        return None
    delay = dt.timestamp() - time.time()
    return max(0.0, delay)
