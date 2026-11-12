"""メディアの保存処理と取得計画。"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock

from fantia_downloader.archive_db import (
    STATUS_OK,
    ArchiveDb,
    local_file_matches_record,
    relative_to_output,
    stable_post_dir,
    utc_now_iso,
)
from fantia_downloader.client import FantiaClient
from fantia_downloader.errors import (
    AuthenticationError,
    PermanentDownloadError,
    RetryableDownloadError,
    StructureError,
)
from fantia_downloader.extractor import extract_post_info
from fantia_downloader.models import MediaFile, PostContent, PostInfo, SkippedContent, VisibilityKind
from fantia_downloader.util import (
    extension_from_url,
    is_fatal_io_error,
    redact_url,
    sanitize_filename,
    sanitize_media_id,
    shorten_filename,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class DownloadStats:
    posts: int = 0
    media_planned: int = 0
    downloaded: int = 0
    skipped_existing: int = 0
    skipped_locked: int = 0
    skipped_expired: int = 0
    unknown_visibility: int = 0
    failed: int = 0
    failed_permanent: int = 0
    verified_ok: int = 0
    verified_mismatch: int = 0


@dataclass(slots=True)
class DownloadPlan:
    """dry-run / 実行前サマリー用。"""

    posts: int = 0
    media_total: int = 0
    media_new: int = 0
    media_existing: int = 0
    locked_contents: int = 0
    expired_contents: int = 0
    unknown_visibility: int = 0
    post_failures: int = 0
    items: list[dict] = field(default_factory=list)

    def log_summary(self) -> None:
        logger.info(
            "取得計画: posts=%s media_total=%s media_new=%s media_existing=%s "
            "権限不足スキップ=%s 期限切れスキップ=%s unknown_visibility=%s "
            "post_failures=%s",
            self.posts,
            self.media_total,
            self.media_new,
            self.media_existing,
            self.locked_contents,
            self.expired_contents,
            self.unknown_visibility,
            self.post_failures,
        )


class PostDownloader:
    """投稿単位で画像を保存する。"""

    def __init__(
        self,
        client: FantiaClient,
        output_dir: Path,
        archive_db: ArchiveDb,
        *,
        concurrency: int = 2,
        include_thumb: bool = False,
        save_metadata: bool = True,
        dry_run: bool = False,
        hash_max_bytes: int | None = None,
        check_remote_meta: bool = False,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency は 1 以上である")
        self._client = client
        self._output_dir = output_dir
        self._db = archive_db
        self._concurrency = concurrency
        self._include_thumb = include_thumb
        self._save_metadata = save_metadata
        self._dry_run = dry_run
        self._hash_max_bytes = hash_max_bytes
        self._check_remote_meta = check_remote_meta
        self._lock = Lock()
        self.stats = DownloadStats()
        self.plan = DownloadPlan()
        self.viewer_fanclub_ids: set[str] = set()

    def process_post(
        self,
        post_id: str,
        *,
        expected_fanclub_id: str | None = None,
    ) -> PostInfo | None:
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
        if (
            expected_fanclub_id is not None
            and info.fanclub_id
            and info.fanclub_id != expected_fanclub_id
        ):
            raise StructureError(
                f"投稿 {post_id} の fanclub_id={info.fanclub_id} が"
                f" 指定ファンクラブ {expected_fanclub_id} と一致しない"
            )
        self.stats.posts += 1
        self.plan.posts += 1
        self.stats.skipped_locked += info.locked_count
        self.stats.skipped_expired += info.expired_count
        self.stats.unknown_visibility += info.unknown_visibility_count
        self.plan.locked_contents += info.locked_count
        self.plan.expired_contents += info.expired_count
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
                "expired": info.expired_count,
                "unknown_visibility": info.unknown_visibility_count,
            }
        )

        if self._dry_run:
            logger.info(
                "[dry-run] 投稿 %s: media=%s new=%s existing=%s "
                "locked=%s expired=%s unknown=%s",
                info.post_id,
                len(info.media),
                sum(1 for _, exists in planned_paths if not exists),
                sum(1 for _, exists in planned_paths if exists),
                info.locked_count,
                info.expired_count,
                info.unknown_visibility_count,
            )
            return info

        if info.fanclub_id:
            self.viewer_fanclub_ids.add(info.fanclub_id)
            self._db.upsert_fanclub(
                info.fanclub_id, info.fanclub_name or info.fanclub_id
            )
            self._db.upsert_post(
                post_id=info.post_id,
                fanclub_id=info.fanclub_id,
                title=info.title,
                posted_at=info.posted_at,
            )

        post_dir.mkdir(parents=True, exist_ok=True)
        if self._save_metadata:
            self._write_metadata(post_dir, info, post, planned_paths)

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

    def write_viewers(self) -> None:
        """保存したファンクラブの index.html を作り直す。dry-run では何もしない。"""
        if self._dry_run or not self.viewer_fanclub_ids:
            return
        from fantia_downloader.viewer import rebuild_viewers_for_ids

        rebuild_viewers_for_ids(self._output_dir, self.viewer_fanclub_ids)

    def verify_media(
        self,
        *,
        fanclub_id: str | None = None,
        post_id: str | None = None,
        limit: int | None = None,
    ) -> None:
        """DB 上 ok のファイルを読み直し、hash/size を検証する。"""
        for record in self._db.iter_ok_media(
            fanclub_id=fanclub_id,
            post_id=post_id,
            limit=limit,
        ):
            path = self._output_dir / record.relative_path
            if not path.is_file():
                self.stats.verified_mismatch += 1
                self._db.mark_media_missing(
                    record.post_id, record.content_id, record.file_id
                )
                logger.warning("verify: ファイル欠損 %s", record.relative_path)
                continue

            size = path.stat().st_size
            if record.content_length is not None and size != record.content_length:
                self.stats.verified_mismatch += 1
                self._db.mark_media_corrupt(
                    record.post_id,
                    record.content_id,
                    record.file_id,
                    f"size mismatch db={record.content_length} local={size}",
                )
                logger.warning(
                    "verify: サイズ不一致 %s (db=%s local=%s)",
                    record.relative_path,
                    record.content_length,
                    size,
                )
                continue

            if not record.sha256:
                digest = hashlib.sha256()
                with path.open("rb") as fh:
                    while True:
                        chunk = fh.read(256 * 1024)
                        if not chunk:
                            break
                        digest.update(chunk)
                actual = digest.hexdigest()
                self._db.mark_verified(
                    record.post_id,
                    record.content_id,
                    record.file_id,
                    sha256=actual,
                )
                self.stats.verified_ok += 1
                continue

            digest = hashlib.sha256()
            with path.open("rb") as fh:
                while True:
                    chunk = fh.read(256 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
            actual = digest.hexdigest()
            if actual != record.sha256:
                self.stats.verified_mismatch += 1
                self._db.mark_media_corrupt(
                    record.post_id,
                    record.content_id,
                    record.file_id,
                    "sha256 mismatch",
                )
                logger.warning("verify: sha256 不一致 %s", record.relative_path)
                continue

            self._db.mark_verified(
                record.post_id,
                record.content_id,
                record.file_id,
                sha256=actual,
            )
            self.stats.verified_ok += 1

    def _plan_media(
        self,
        info: PostInfo,
        post_dir: Path,
    ) -> list[tuple[tuple[MediaFile, Path], bool]]:
        planned: list[tuple[tuple[MediaFile, Path], bool]] = []
        seen_paths: dict[Path, MediaFile] = {}
        seen_keys: set[tuple[str, str]] = set()
        for media in info.media:
            key = (media.content_id, media.file_id)
            if key in seen_keys:
                raise StructureError(
                    f"メディアキー衝突: content_id={media.content_id} "
                    f"file_id={media.file_id}"
                )
            seen_keys.add(key)

            dest = post_dir / self._media_filename(media)
            if dest in seen_paths:
                raise StructureError(
                    f"出力パス衝突: {dest} "
                    f"({seen_paths[dest].file_id}, {media.file_id})"
                )
            seen_paths[dest] = media

            skip = self._should_skip(
                info.post_id,
                media,
                dest,
                mutate_state=not self._dry_run,
            )
            if skip:
                self.stats.skipped_existing += 1
                self.plan.media_existing += 1
            else:
                self.plan.media_new += 1
            planned.append(((media, dest), skip))
        return planned

    def _should_skip(
        self,
        post_id: str,
        media: MediaFile,
        dest: Path,
        *,
        mutate_state: bool = True,
    ) -> bool:
        record = self._db.get_media(post_id, media.content_id, media.file_id)
        if record is None:
            return False

        if not local_file_matches_record(self._output_dir, record):
            if mutate_state and record.status == STATUS_OK:
                self._db.mark_media_missing(
                    post_id, media.content_id, media.file_id
                )
            return False

        current_source = redact_url(media.url)
        if (
            record.source_url
            and current_source
            and record.source_url != current_source
        ):
            logger.info(
                "メディアURLが変化したため再取得する: %s",
                dest.name,
            )
            return False

        if self._check_remote_meta and (
            record.etag
            or record.last_modified
            or record.content_length is not None
        ):
            try:
                remote = self._client.probe_media_headers(media.url)
            except (AuthenticationError, RetryableDownloadError):
                raise
            if remote is not None and _remote_meta_changed(record, remote):
                logger.info(
                    "リモートメタが変化したため再取得する: %s",
                    dest.name,
                )
                return False

        if mutate_state:
            self._db.touch_checked(post_id, media.content_id, media.file_id)
        return True

    def _post_dir(self, info: PostInfo) -> Path:
        if not info.fanclub_id:
            raise StructureError(f"投稿 {info.post_id} に fanclub_id が無い")
        return stable_post_dir(self._output_dir, info.fanclub_id, info.post_id)

    def _write_metadata(
        self,
        post_dir: Path,
        info: PostInfo,
        raw_post: dict,
        planned: list[tuple[tuple[MediaFile, Path], bool]],
    ) -> None:
        """metadata.json を書く。

        contents はコンテンツ単位で、ファイルは files にぶら下げる。
        今回 visible なファイルは availability=current、DB 上 ok かつ実ファイルが
        ある過去取得分は local_only として同じコンテンツへ残す。
        本文は今回の応答を current とし、権限喪失などで応答に本文が無いときは
        直前の metadata.json から retained として引き継ぐ。
        投稿タイトルと、コンテンツのタイトル・本文が変わったときは、変更前を
        title_history と contents[].revisions に古い順で残す。同じ値の再取得では
        増やさない。空の変更前は履歴にしない。
        skipped_contents は、今回 visible でなく、contents にファイルも本文も
        残らなかったコンテンツだけの権限ログである。
        """
        prior_meta = _load_prior_meta(post_dir)
        priors = prior_meta.contents
        recorded_at = utc_now_iso()
        planned_by_key = {
            (media.content_id, media.file_id): (media, dest)
            for (media, dest), _exists in planned
        }
        local_groups, local_categories = self._local_only_groups(
            info.post_id,
            set(planned_by_key),
            {dest.name for (_media, dest), _exists in planned},
        )

        entries: dict[str, dict] = {}
        order: list[str] = []
        emitted_files: set[tuple[str, str]] = set()

        def add_entry(entry: dict) -> None:
            content_id = entry["content_id"]
            if content_id in entries:
                return
            entries[content_id] = entry
            order.append(content_id)

        for content in _visible_contents(info):
            files: list[dict] = []
            for media in content.media:
                key = (media.content_id, media.file_id)
                found = planned_by_key.get(key)
                if found is None:
                    continue
                planned_media, dest = found
                files.append(_current_file_payload(self._output_dir, planned_media, dest))
                emitted_files.add(key)
            files.extend(local_groups.pop(content.content_id, []))
            entry = _content_payload(
                content_id=content.content_id,
                category=content.category,
                title=content.title,
                visible_status=content.visible_status,
                kind=content.kind.value,
                files=files,
            )
            _attach_text(entry, content.text, "current")
            _attach_revisions(
                entry,
                _next_revisions(priors.get(content.content_id), content.title, content.text, recorded_at),
            )
            add_entry(entry)

        for (media, dest), _exists in planned:
            key = (media.content_id, media.file_id)
            if key in emitted_files:
                continue
            payload = _current_file_payload(self._output_dir, media, dest)
            entry = entries.get(media.content_id)
            if entry is None:
                entry = _content_payload(
                    content_id=media.content_id,
                    category=media.content_category,
                    title="",
                    visible_status="visible",
                    kind=VisibilityKind.VISIBLE.value,
                    files=[],
                )
                add_entry(entry)
            entry["files"].append(payload)
            emitted_files.add(key)

        for skipped in info.skipped_contents:
            if skipped.content_id in entries:
                continue
            files = local_groups.pop(skipped.content_id, [])
            prior = priors.get(skipped.content_id)
            current_text = skipped.text
            retained_text = prior.text if prior is not None else ""
            if not files and not current_text.strip() and not retained_text.strip():
                continue
            entry = _content_payload(
                content_id=skipped.content_id,
                category=skipped.category
                or (prior.category if prior is not None else "")
                or local_categories.get(skipped.content_id, "")
                or "unknown",
                title=skipped.title or (prior.title if prior is not None else ""),
                visible_status="" if skipped.status == "(empty)" else skipped.status,
                kind=skipped.kind.value,
                files=files,
            )
            chosen_text = current_text if current_text.strip() else retained_text
            if current_text.strip():
                _attach_text(entry, current_text, "current")
            else:
                _attach_text(entry, retained_text, "retained")
            _attach_revisions(
                entry,
                _next_revisions(prior, entry["title"], chosen_text, recorded_at),
            )
            add_entry(entry)

        orphan_ids = sorted(
            set(local_groups) | {cid for cid, prior in priors.items() if prior.text.strip()}
        )
        for content_id in orphan_ids:
            if content_id in entries:
                continue
            files = local_groups.pop(content_id, [])
            prior = priors.get(content_id)
            text = prior.text if prior is not None else ""
            if not files and not text.strip():
                continue
            entry = _content_payload(
                content_id=content_id,
                category=(prior.category if prior is not None and prior.category else "")
                or local_categories.get(content_id, "")
                or "unknown",
                title=prior.title if prior is not None else "",
                visible_status="",
                kind="retained",
                files=files,
            )
            _attach_text(entry, text, "retained")
            _attach_revisions(
                entry,
                _next_revisions(prior, entry["title"], text, recorded_at),
            )
            add_entry(entry)

        payload = {
            "post_id": info.post_id,
            "title": info.title,
        }
        title_history = _next_title_history(prior_meta, info.title, recorded_at)
        if title_history:
            payload["title_history"] = title_history
        payload.update({
            "posted_at": info.posted_at,
            "fanclub_id": info.fanclub_id,
            "fanclub_name": info.fanclub_name,
            "skipped_contents": [
                _skipped_record(skipped)
                for skipped in info.skipped_contents
                if skipped.content_id not in entries
            ],
            "contents": [entries[content_id] for content_id in order],
            "tags": list(info.tags),
            "likes_count": info.likes_count,
            "raw_keys": sorted(raw_post.keys()),
        })
        path = post_dir / "metadata.json"
        tmp = path.with_suffix(".json.part")
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)

    def _local_only_groups(
        self,
        post_id: str,
        current_keys: set[tuple[str, str]],
        current_names: set[str],
    ) -> tuple[dict[str, list[dict]], dict[str, str]]:
        groups: dict[str, list[dict]] = {}
        categories: dict[str, str] = {}
        for record in self._db.iter_ok_media(post_id=post_id):
            key = (record.content_id, record.file_id)
            if key in current_keys:
                continue
            if Path(record.relative_path).name in current_names:
                continue
            if Path(record.relative_path).name.lower() in {"thumbs.db", "ehthumbs.db"}:
                continue
            if not local_file_matches_record(self._output_dir, record):
                continue
            groups.setdefault(record.content_id, []).append(
                {
                    "file_id": record.file_id,
                    "url": record.source_url or "",
                    "local_filename": Path(record.relative_path).name,
                    "relative_path": record.relative_path,
                    "availability": "local_only",
                }
            )
            categories.setdefault(record.content_id, record.category)
        for files in groups.values():
            files.sort(key=lambda item: item["file_id"])
        return groups, categories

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
                pool.submit(self._download_one, info, media, dest): (media, dest)
                for media, dest in tasks
            }
            for future in as_completed(futures):
                media, dest = futures[future]
                try:
                    future.result()
                    with self._lock:
                        self.stats.downloaded += 1
                    logger.info("保存した: %s", dest)
                except AuthenticationError:
                    for pending in futures:
                        pending.cancel()
                    raise
                except PermanentDownloadError as exc:
                    with self._lock:
                        self.stats.failed_permanent += 1
                    self._db.mark_media_failed(
                        post_id=info.post_id,
                        content_id=media.content_id,
                        file_id=media.file_id,
                        category=media.content_category,
                        relative_path=relative_to_output(self._output_dir, dest),
                        source_url=media.url,
                        error=str(exc),
                    )
                    logger.error(
                        "恒久失敗: post=%s file=%s (%s)",
                        info.post_id,
                        media.file_id,
                        exc,
                    )
                except RetryableDownloadError as exc:
                    with self._lock:
                        self.stats.failed += 1
                    self._db.mark_media_failed(
                        post_id=info.post_id,
                        content_id=media.content_id,
                        file_id=media.file_id,
                        category=media.content_category,
                        relative_path=relative_to_output(self._output_dir, dest),
                        source_url=media.url,
                        error=str(exc),
                    )
                    logger.error(
                        "再試行後も失敗: post=%s file=%s (%s)",
                        info.post_id,
                        media.file_id,
                        exc,
                    )
                except OSError as exc:
                    if is_fatal_io_error(exc):
                        for pending in futures:
                            pending.cancel()
                        raise
                    with self._lock:
                        self.stats.failed += 1
                    self._db.mark_media_failed(
                        post_id=info.post_id,
                        content_id=media.content_id,
                        file_id=media.file_id,
                        category=media.content_category,
                        relative_path=relative_to_output(self._output_dir, dest),
                        source_url=media.url,
                        error=str(exc),
                    )
                    logger.error(
                        "I/O 失敗: post=%s file=%s (%s)",
                        info.post_id,
                        media.file_id,
                        exc,
                    )
                except Exception:
                    for pending in futures:
                        pending.cancel()
                    raise

    def _download_one(self, info: PostInfo, media: MediaFile, dest: Path) -> None:
        """1ファイルを保存する。HTTP 再試行は FantiaClient に集約する。"""
        tmp = dest.with_suffix(dest.suffix + ".part")
        record = self._db.get_media(info.post_id, media.content_id, media.file_id)
        local_valid = (
            record is not None
            and record.status == STATUS_OK
            and local_file_matches_record(self._output_dir, record)
        )
        etag = record.etag if local_valid else None
        last_modified = record.last_modified if local_valid else None
        try:
            headers = self._client.download_to_file(
                media.url,
                tmp,
                etag=etag,
                last_modified=last_modified,
                compute_sha256=True,
                hash_max_bytes=self._hash_max_bytes,
            )
            if headers.get("not_modified") == "1":
                self._cleanup_part(tmp)
                if not local_valid or not dest.is_file():
                    raise RetryableDownloadError(
                        "ローカルファイルが無効なのに304が返された"
                    )
                self._db.touch_checked(
                    info.post_id, media.content_id, media.file_id
                )
                return

            tmp.replace(dest)
            length_raw = headers.get("content-length") or headers.get("written") or ""
            content_length = int(length_raw) if length_raw.isdigit() else None
            sha256 = headers.get("sha256") or None
            if not sha256:
                sha256 = None
            self._db.upsert_media_ok(
                post_id=info.post_id,
                content_id=media.content_id,
                file_id=media.file_id,
                category=media.content_category,
                relative_path=relative_to_output(self._output_dir, dest),
                source_url=media.url,
                content_length=content_length,
                etag=headers.get("etag") or None,
                last_modified=headers.get("last-modified") or None,
                sha256=sha256,
            )
        except Exception:
            self._cleanup_part(tmp)
            raise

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

        content_id = sanitize_media_id(
            media.content_id or "unknown",
            field_name="content_id",
        )
        file_id = (
            sanitize_media_id(media.file_id, field_name="file_id")
            if media.file_id
            else ""
        )

        parts = [content_id]
        if file_id and file_id != content_id:
            parts.append(file_id)
        if name_part:
            parts.append(name_part)
        filename = "_".join(p for p in parts if p) + ext
        filename = shorten_filename(
            filename,
            content_id=content_id,
            file_id=file_id,
            ext=ext,
        )
        if Path(filename).name != filename:
            raise StructureError(f"不正なファイル名になった: {filename!r}")
        return filename


def _remote_meta_changed(record: object, remote: dict[str, str]) -> bool:
    from fantia_downloader.archive_db import MediaRecord

    assert isinstance(record, MediaRecord)
    remote_etag = (remote.get("etag") or "").strip()
    remote_lm = (remote.get("last-modified") or "").strip()
    remote_cl = (remote.get("content-length") or "").strip()

    if record.etag and remote_etag and record.etag != remote_etag:
        return True
    if record.last_modified and remote_lm and record.last_modified != remote_lm:
        return True
    if record.content_length is not None and remote_cl.isdigit():
        if record.content_length != int(remote_cl):
            return True
    return False


def warn_if_legacy_layout(output_dir: Path) -> None:
    """旧 `{id}_{name}` レイアウトを検知したら migrate を案内する。"""
    if not output_dir.is_dir():
        return
    for child in output_dir.iterdir():
        if not child.is_dir():
            continue
        name = child.name
        if name.startswith("fanclub_"):
            continue
        if name.startswith(".") or name == "fantia-archive.sqlite":
            continue
        # fanclub_id_name 形式の簡易検知
        if "_" in name and name.split("_", 1)[0].isdigit():
            logger.warning(
                "旧レイアウトのディレクトリを検出した: %s。"
                " `fantia-downloader migrate -o %s` を実行すること。",
                name,
                output_dir,
            )
            return


@dataclass(frozen=True, slots=True)
class _PriorContent:
    text: str = ""
    title: str = ""
    category: str = ""
    revisions: tuple[dict, ...] = ()


@dataclass(frozen=True, slots=True)
class _PriorMeta:
    title: str = ""
    title_history: tuple[dict, ...] = ()
    contents: dict[str, _PriorContent] = field(default_factory=dict)


def _load_prior_meta(post_dir: Path) -> _PriorMeta:
    """直前の metadata.json から本文、タイトル、履歴を読む。"""
    path = post_dir / "metadata.json"
    if not path.is_file():
        return _PriorMeta()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("既存 metadata.json を読めなかった: %s", path)
        return _PriorMeta()
    if not isinstance(data, dict):
        return _PriorMeta()
    found: dict[str, _PriorContent] = {}
    for content in data.get("contents") or []:
        if not isinstance(content, dict):
            continue
        content_id = str(content.get("content_id") or "")
        if not content_id:
            continue
        text = content.get("text")
        title = content.get("title")
        category = content.get("category")
        found[content_id] = _PriorContent(
            text=text if isinstance(text, str) else "",
            title=title if isinstance(title, str) else "",
            category=category if isinstance(category, str) else "",
            revisions=_clean_revisions(content.get("revisions")),
        )
    title = data.get("title")
    return _PriorMeta(
        title=title if isinstance(title, str) else "",
        title_history=_clean_title_history(data.get("title_history")),
        contents=found,
    )


def _norm_title(value: str) -> str:
    title = value.strip()
    if title == "post-body":
        return ""
    return title


def _clean_title_history(raw: object) -> tuple[dict, ...]:
    if not isinstance(raw, list):
        return ()
    cleaned: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        if not isinstance(title, str) or not _norm_title(title):
            continue
        entry = {"title": _norm_title(title)}
        recorded_at = item.get("recorded_at")
        if isinstance(recorded_at, str) and recorded_at.strip():
            entry["recorded_at"] = recorded_at.strip()
        cleaned.append(entry)
    return tuple(cleaned)


def _clean_revisions(raw: object) -> tuple[dict, ...]:
    if not isinstance(raw, list):
        return ()
    cleaned: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        entry: dict = {}
        title = item.get("title")
        text = item.get("text")
        if isinstance(title, str) and _norm_title(title):
            entry["title"] = _norm_title(title)
        if isinstance(text, str) and text.strip():
            entry["text"] = text
        if "title" not in entry and "text" not in entry:
            continue
        recorded_at = item.get("recorded_at")
        if isinstance(recorded_at, str) and recorded_at.strip():
            entry["recorded_at"] = recorded_at.strip()
        cleaned.append(entry)
    return tuple(cleaned)


def _revision_matches(revision: dict, title: str, text: str) -> bool:
    rev_title = _norm_title(str(revision.get("title") or ""))
    rev_text = str(revision.get("text") or "").strip()
    return rev_title == _norm_title(title) and rev_text == text.strip()


def _next_title_history(prior: _PriorMeta, new_title: str, recorded_at: str) -> list[dict]:
    """変わった投稿タイトルを古い順で返す。最新と同じ末尾は外す。"""
    history = [dict(item) for item in prior.title_history]
    old = _norm_title(prior.title)
    new = _norm_title(new_title)
    if old and old != new and (not history or history[-1].get("title") != old):
        history.append({"title": old, "recorded_at": recorded_at})
    if history and history[-1].get("title") == new:
        history.pop()
    return history


def _next_revisions(
    prior: _PriorContent | None,
    new_title: str,
    new_text: str,
    recorded_at: str,
) -> list[dict]:
    """変わったタイトルと本文を古い順で返す。最新と同じ末尾は外す。"""
    revisions = [dict(item) for item in (prior.revisions if prior is not None else ())]
    if prior is not None:
        old_title = _norm_title(prior.title)
        old_text = prior.text if prior.text.strip() else ""
        title_changed = old_title != _norm_title(new_title)
        text_changed = old_text.strip() != new_text.strip()
        if (title_changed or text_changed) and (title_changed or old_text):
            if not revisions or not _revision_matches(revisions[-1], old_title, old_text):
                entry: dict = {"recorded_at": recorded_at}
                if old_title:
                    entry["title"] = old_title
                if old_text:
                    entry["text"] = old_text
                revisions.append(entry)
    while revisions and _revision_matches(revisions[-1], new_title, new_text):
        revisions.pop()
    return revisions


def _visible_contents(info: PostInfo) -> list[PostContent]:
    if info.contents:
        return info.contents
    grouped: dict[str, PostContent] = {}
    order: list[str] = []
    for media in info.media:
        content = grouped.get(media.content_id)
        if content is None:
            content = PostContent(
                content_id=media.content_id,
                category=media.content_category,
                title="",
                visible_status="visible",
                kind=VisibilityKind.VISIBLE,
            )
            grouped[media.content_id] = content
            order.append(media.content_id)
        content.media.append(media)
    return [grouped[content_id] for content_id in order]


def _skipped_record(skipped: SkippedContent) -> dict:
    record = {
        "content_id": skipped.content_id,
        "status": skipped.status,
        "kind": skipped.kind.value,
    }
    title = skipped.title.strip()
    if title and title != "post-body":
        record["title"] = title
    return record


def _content_payload(
    *,
    content_id: str,
    category: str,
    title: str,
    visible_status: str,
    kind: str,
    files: list[dict],
) -> dict:
    return {
        "content_id": content_id,
        "category": category,
        "title": title,
        "visible_status": visible_status,
        "kind": kind,
        "files": files,
    }


def _attach_text(entry: dict, text: str, source: str) -> None:
    if not text.strip():
        return
    entry["text"] = text
    entry["text_source"] = source


def _attach_revisions(entry: dict, revisions: list[dict]) -> None:
    if revisions:
        entry["revisions"] = revisions


def _current_file_payload(output_dir: Path, media: MediaFile, dest: Path) -> dict:
    item = {
        "file_id": media.file_id,
        "url": redact_url(media.url),
    }
    if media.filename_hint:
        item["filename_hint"] = media.filename_hint
    item["local_filename"] = dest.name
    item["relative_path"] = relative_to_output(output_dir, dest)
    item["availability"] = "current"
    return item
