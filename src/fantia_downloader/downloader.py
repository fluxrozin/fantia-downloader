"""メディアの保存処理と取得計画。"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Lock

import httpx

from fantia_downloader.client import FantiaClient
from fantia_downloader.errors import (
    AuthenticationError,
    PermanentDownloadError,
    RetryableDownloadError,
)
from fantia_downloader.extractor import extract_post_info
from fantia_downloader.models import MediaFile, PostInfo
from fantia_downloader.util import extension_from_url, sanitize_filename

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class DownloadStats:
    posts: int = 0
    media_planned: int = 0
    downloaded: int = 0
    skipped_existing: int = 0
    skipped_locked: int = 0
    unknown_visibility: int = 0
    failed: int = 0
    failed_permanent: int = 0


@dataclass(slots=True)
class DownloadPlan:
    """dry-run / 実行前サマリー用。"""

    posts: int = 0
    media_total: int = 0
    media_new: int = 0
    media_existing: int = 0
    locked_contents: int = 0
    unknown_visibility: int = 0
    post_failures: int = 0
    items: list[dict] = field(default_factory=list)

    def log_summary(self) -> None:
        logger.info(
            "取得計画: posts=%s media_total=%s media_new=%s media_existing=%s "
            "権限不足スキップ=%s unknown_visibility=%s post_failures=%s",
            self.posts,
            self.media_total,
            self.media_new,
            self.media_existing,
            self.locked_contents,
            self.unknown_visibility,
            self.post_failures,
        )


class PostDownloader:
    """投稿単位で画像を保存する。"""

    def __init__(
        self,
        client: FantiaClient,
        output_dir: Path,
        *,
        concurrency: int = 2,
        include_thumb: bool = False,
        save_metadata: bool = True,
        dry_run: bool = False,
        max_retries: int = 3,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency は 1 以上である")
        if max_retries < 1:
            raise ValueError("max_retries は 1 以上である")
        self._client = client
        self._output_dir = output_dir
        self._concurrency = concurrency
        self._include_thumb = include_thumb
        self._save_metadata = save_metadata
        self._dry_run = dry_run
        self._max_retries = max_retries
        self._lock = Lock()
        self.stats = DownloadStats()
        self.plan = DownloadPlan()

    def process_post(self, post_id: str) -> PostInfo | None:
        """1投稿を解析し、dry-run でなければ保存する。"""
        try:
            post = self._client.fetch_post(post_id)
        except AuthenticationError:
            raise
        except PermanentDownloadError as exc:
            logger.error("投稿 %s は恒久失敗: %s", post_id, exc)
            self.stats.failed_permanent += 1
            self.plan.post_failures += 1
            return None
        except RetryableDownloadError as exc:
            logger.error("投稿 %s は再試行後も失敗: %s", post_id, exc)
            self.stats.failed += 1
            self.plan.post_failures += 1
            return None

        info = extract_post_info(post, include_thumb=self._include_thumb)
        self.stats.posts += 1
        self.plan.posts += 1
        self.stats.skipped_locked += info.locked_count
        self.stats.unknown_visibility += info.unknown_visibility_count
        self.plan.locked_contents += info.locked_count
        self.plan.unknown_visibility += info.unknown_visibility_count

        post_dir = self._post_dir(info)
        planned_paths = self._plan_media(info, post_dir)
        self.stats.media_planned += len(info.media)
        self.plan.media_total += len(info.media)

        self.plan.items.append(
            {
                "post_id": info.post_id,
                "title": info.title,
                "media_count": len(info.media),
                "new_count": sum(1 for _, exists in planned_paths if not exists),
                "existing_count": sum(1 for _, exists in planned_paths if exists),
                "locked": info.locked_count,
                "unknown_visibility": info.unknown_visibility_count,
            }
        )

        if self._dry_run:
            logger.info(
                "[dry-run] 投稿 %s: media=%s new=%s existing=%s locked=%s unknown=%s",
                info.post_id,
                len(info.media),
                sum(1 for _, exists in planned_paths if not exists),
                sum(1 for _, exists in planned_paths if exists),
                info.locked_count,
                info.unknown_visibility_count,
            )
            return info

        post_dir.mkdir(parents=True, exist_ok=True)
        if self._save_metadata:
            self._write_metadata(post_dir, info, post)

        if not info.media:
            logger.info("投稿 %s にダウンロード可能なメディアが無い", post_id)
            return info

        new_count = sum(1 for _, exists in planned_paths if not exists)
        if new_count == 0:
            logger.info(
                "投稿 %s は取得対象 %s 件すべて既存のためスキップする",
                post_id,
                len(info.media),
            )
            return info

        self._download_media(info, planned_paths)
        return info

    def _plan_media(
        self,
        info: PostInfo,
        post_dir: Path,
    ) -> list[tuple[tuple[MediaFile, Path], bool]]:
        planned: list[tuple[tuple[MediaFile, Path], bool]] = []
        for media in info.media:
            dest = post_dir / self._media_filename(media)
            exists = dest.exists() and dest.stat().st_size > 0
            if exists:
                self.stats.skipped_existing += 1
                self.plan.media_existing += 1
            else:
                self.plan.media_new += 1
            planned.append(((media, dest), exists))
        return planned

    def _post_dir(self, info: PostInfo) -> Path:
        fanclub = sanitize_filename(f"{info.fanclub_id}_{info.fanclub_name}")
        post = sanitize_filename(f"{info.post_id}_{info.title}")
        return self._output_dir / fanclub / post

    def _write_metadata(
        self,
        post_dir: Path,
        info: PostInfo,
        raw_post: dict,
    ) -> None:
        payload = {
            "post_id": info.post_id,
            "title": info.title,
            "posted_at": info.posted_at,
            "fanclub_id": info.fanclub_id,
            "fanclub_name": info.fanclub_name,
            "skipped_contents": [
                {
                    "content_id": s.content_id,
                    "status": s.status,
                    "kind": s.kind.value,
                }
                for s in info.skipped_contents
            ],
            "media": [asdict(m) for m in info.media],
            "raw_keys": sorted(raw_post.keys()),
        }
        path = post_dir / "metadata.json"
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def _download_media(
        self,
        info: PostInfo,
        planned: list[tuple[tuple[MediaFile, Path], bool]],
    ) -> None:
        tasks = [(media, dest) for (media, dest), exists in planned if not exists]
        if not tasks:
            return

        workers = min(self._concurrency, len(tasks))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(self._download_one, media, dest): (media, dest)
                for media, dest in tasks
            }
            for future in as_completed(futures):
                media, dest = futures[future]
                try:
                    future.result()
                    with self._lock:
                        self.stats.downloaded += 1
                    logger.info("保存した: %s", dest)
                except PermanentDownloadError as exc:
                    with self._lock:
                        self.stats.failed_permanent += 1
                    logger.error(
                        "恒久失敗: post=%s file=%s (%s)",
                        info.post_id,
                        media.file_id,
                        exc,
                    )
                except RetryableDownloadError as exc:
                    with self._lock:
                        self.stats.failed += 1
                    logger.error(
                        "再試行後も失敗: post=%s file=%s (%s)",
                        info.post_id,
                        media.file_id,
                        exc,
                    )
                except Exception:
                    with self._lock:
                        self.stats.failed += 1
                    logger.exception(
                        "ダウンロード失敗: post=%s file=%s url=%s",
                        info.post_id,
                        media.file_id,
                        media.url,
                    )

    def _download_one(self, media: MediaFile, dest: Path) -> None:
        """1ファイルを保存する。一時失敗は指数バックオフで再試行する。"""
        last_error: Exception | None = None
        tmp = dest.with_suffix(dest.suffix + ".part")

        for attempt in range(1, self._max_retries + 1):
            try:
                headers = self._client.download_to_file(media.url, tmp)
                content_type = (headers.get("content-type") or "").lower()
                if content_type and not any(
                    token in content_type
                    for token in (
                        "image/",
                        "video/",
                        "audio/",
                        "octet-stream",
                        "binary",
                        "application/",
                    )
                ):
                    logger.warning(
                        "想定外の Content-Type=%s: %s",
                        content_type,
                        dest.name,
                    )
                tmp.replace(dest)
                return
            except (PermanentDownloadError, AuthenticationError):
                self._cleanup_part(tmp)
                raise
            except (RetryableDownloadError, httpx.TransportError, OSError, TimeoutError) as exc:
                last_error = (
                    exc
                    if isinstance(exc, RetryableDownloadError)
                    else RetryableDownloadError(str(exc))
                )
                self._cleanup_part(tmp)
                if attempt >= self._max_retries:
                    break
                wait = min(2 ** (attempt - 1), 30)
                logger.warning(
                    "ダウンロードを再試行する %s/%s: %s (%s)。%.1f 秒待機",
                    attempt,
                    self._max_retries,
                    dest.name,
                    exc,
                    wait,
                )
                time.sleep(wait)

        assert last_error is not None
        raise last_error

    @staticmethod
    def _cleanup_part(tmp: Path) -> None:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            logger.debug("一時ファイルを削除できなかった: %s", tmp)

    @staticmethod
    def _media_filename(media: MediaFile) -> str:
        ext = extension_from_url(media.url)
        name_part = ""
        if media.filename_hint:
            hint = Path(sanitize_filename(media.filename_hint))
            if hint.suffix:
                name_part = sanitize_filename(hint.stem)
                ext = hint.suffix.lower()
            else:
                name_part = sanitize_filename(hint.name)

        parts = [media.content_id]
        if media.file_id and media.file_id != media.content_id:
            parts.append(media.file_id)
        if name_part:
            parts.append(name_part)
        return "_".join(p for p in parts if p) + ext
