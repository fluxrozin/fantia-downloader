"""旧ディレクトリレイアウトから安定IDレイアウトへの移行。"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from fantia_downloader.archive_db import (
    ArchiveDb,
    relative_to_output,
    stable_post_dir,
)
from fantia_downloader.errors import StructureError
from fantia_downloader.util import ensure_within_root, require_numeric_id

logger = logging.getLogger(__name__)

_LEGACY_FANCLUB_RE = re.compile(r"^(\d+)_(.+)$")
_LEGACY_POST_RE = re.compile(r"^(\d+)_(.+)$")
_STABLE_FANCLUB_RE = re.compile(r"^fanclub_(\d+)$")
_STABLE_POST_RE = re.compile(r"^post_(\d+)$")


@dataclass(slots=True)
class MigrateStats:
    posts_moved: int = 0
    files_moved: int = 0
    media_indexed: int = 0
    skipped: int = 0
    errors: int = 0


def migrate_output_tree(
    output_dir: Path,
    *,
    db_path: Path | None = None,
    journal_mode: str = "wal",
    dry_run: bool = False,
    compute_hash: bool = False,
) -> MigrateStats:
    """旧 `{fanclub_id}_{name}/{post_id}_{title}/` を安定IDへ移し DB に登録する。"""
    stats = MigrateStats()

    if dry_run:
        if not output_dir.is_dir():
            logger.info("[dry-run] 出力ディレクトリが存在しない: %s", output_dir)
            return stats
        _scan_and_plan(output_dir, stats)
        return stats

    output_dir.mkdir(parents=True, exist_ok=True)
    ensure_within_root(output_dir, output_dir)

    with ArchiveDb(
        output_dir,
        db_path=db_path,
        journal_mode=journal_mode,
    ) as db:
        for fanclub_dir in sorted(output_dir.iterdir()):
            if not fanclub_dir.is_dir():
                continue
            parsed_fc = _parse_fanclub_dir(fanclub_dir.name)
            if parsed_fc is None:
                continue
            fanclub_id, fanclub_name = parsed_fc
            db.upsert_fanclub(fanclub_id, fanclub_name)

            for post_dir in sorted(fanclub_dir.iterdir()):
                if not post_dir.is_dir():
                    continue
                parsed_post = _parse_post_dir(post_dir.name)
                if parsed_post is None:
                    continue
                post_id, title = parsed_post
                try:
                    _migrate_post(
                        output_dir,
                        db,
                        fanclub_id=fanclub_id,
                        fanclub_name=fanclub_name,
                        post_id=post_id,
                        title=title,
                        src_post_dir=post_dir,
                        stats=stats,
                        compute_hash=compute_hash,
                    )
                except StructureError as exc:
                    stats.errors += 1
                    logger.error("migrate 失敗: %s (%s)", post_dir, exc)
                except Exception as exc:  # noqa: BLE001
                    stats.errors += 1
                    logger.exception(
                        "migrate 失敗: %s (%s)", post_dir, exc
                    )

            # 空になった旧ファンクラブDIRを削除
            if fanclub_dir.name != f"fanclub_{fanclub_id}":
                try:
                    if not any(fanclub_dir.iterdir()):
                        fanclub_dir.rmdir()
                except OSError:
                    pass

    return stats


def _scan_and_plan(output_dir: Path, stats: MigrateStats) -> None:
    for fanclub_dir in sorted(output_dir.iterdir()):
        if not fanclub_dir.is_dir():
            continue
        parsed_fc = _parse_fanclub_dir(fanclub_dir.name)
        if parsed_fc is None:
            continue
        fanclub_id, _name = parsed_fc
        for post_dir in sorted(fanclub_dir.iterdir()):
            if not post_dir.is_dir():
                continue
            parsed_post = _parse_post_dir(post_dir.name)
            if parsed_post is None:
                continue
            post_id, _title = parsed_post
            dest = stable_post_dir(output_dir, fanclub_id, post_id)
            if post_dir.resolve() == dest.resolve():
                stats.skipped += 1
                logger.info("[dry-run] 既に安定パス: %s", post_dir)
                continue
            file_count = sum(1 for p in post_dir.iterdir() if p.is_file())
            stats.posts_moved += 1
            stats.files_moved += file_count
            logger.info(
                "[dry-run] %s -> %s (%s files)",
                post_dir.relative_to(output_dir),
                dest.relative_to(output_dir),
                file_count,
            )


def _migrate_post(
    output_dir: Path,
    db: ArchiveDb,
    *,
    fanclub_id: str,
    fanclub_name: str,
    post_id: str,
    title: str,
    src_post_dir: Path,
    stats: MigrateStats,
    compute_hash: bool,
) -> None:
    ensure_within_root(output_dir, src_post_dir)

    meta = _load_metadata(src_post_dir)
    if meta:
        fanclub_id = require_numeric_id(
            meta.get("fanclub_id") or fanclub_id,
            "metadata.fanclub_id",
        )
        metadata_post_id = require_numeric_id(
            meta.get("post_id") or post_id,
            "metadata.post_id",
        )
        if metadata_post_id != post_id:
            raise StructureError(
                f"metadata post_id={metadata_post_id} と"
                f" directory post_id={post_id} が一致しない"
            )
        fanclub_name = str(meta.get("fanclub_name") or fanclub_name)
        title = str(meta.get("title") or title)
        posted_at = str(meta.get("posted_at") or "")
    else:
        posted_at = ""

    dest_post_dir = stable_post_dir(output_dir, fanclub_id, post_id)
    ensure_within_root(output_dir, dest_post_dir)
    ensure_within_root(output_dir, dest_post_dir.parent)

    moved = False
    if src_post_dir.resolve() != dest_post_dir.resolve():
        dest_post_dir.parent.mkdir(parents=True, exist_ok=True)
        ensure_within_root(output_dir, dest_post_dir.parent)
        if dest_post_dir.exists():
            # 既存安定パスへファイルをマージ
            for item in src_post_dir.iterdir():
                target = dest_post_dir / item.name
                ensure_within_root(output_dir, target)
                if target.exists():
                    stats.skipped += 1
                    continue
                item.rename(target)
                if item.is_file() or target.is_file():
                    stats.files_moved += 1
            try:
                if not any(src_post_dir.iterdir()):
                    src_post_dir.rmdir()
            except OSError:
                pass
        else:
            src_post_dir.rename(dest_post_dir)
            moved = True
            stats.posts_moved += 1
            stats.files_moved += sum(
                1 for p in dest_post_dir.iterdir() if p.is_file()
            )
    else:
        stats.skipped += 1

    db.upsert_fanclub(fanclub_id, fanclub_name)
    db.upsert_post(
        post_id=post_id,
        fanclub_id=fanclub_id,
        title=title,
        posted_at=posted_at,
    )

    media_list = list(meta.get("media") or []) if meta else []
    indexed_keys: set[tuple[str, str]] = set()
    if media_list:
        for item in media_list:
            if not isinstance(item, dict):
                continue
            content_id = str(item.get("content_id") or "")
            file_id = str(item.get("file_id") or content_id)
            category = str(item.get("content_category") or "unknown")
            url = str(item.get("url") or "")
            # ファイル名を推定
            filename = _guess_filename(dest_post_dir, content_id, file_id, url)
            if filename is None:
                continue
            path = dest_post_dir / filename
            ensure_within_root(output_dir, path)
            if not path.is_file() or path.stat().st_size <= 0:
                continue
            sha256 = _hash_file(path) if compute_hash else None
            db.upsert_media_ok(
                post_id=post_id,
                content_id=content_id,
                file_id=file_id,
                category=category,
                relative_path=relative_to_output(output_dir, path),
                source_url=url or None,
                content_length=path.stat().st_size,
                etag=None,
                last_modified=None,
                sha256=sha256,
            )
            indexed_keys.add((content_id, file_id))
            stats.media_indexed += 1
            item["local_filename"] = filename
            item["relative_path"] = relative_to_output(output_dir, path)
            item["url"] = url.split("?", 1)[0] if url else url

    # metadata が無い／不足する場合はファイル名から索引
    for path in dest_post_dir.iterdir():
        if not path.is_file() or path.name in {"metadata.json"}:
            continue
        if path.suffix == ".part":
            continue
        parsed = _parse_media_filename(path.name)
        if parsed is None:
            continue
        content_id, file_id = parsed
        if (content_id, file_id) in indexed_keys:
            continue
        sha256 = _hash_file(path) if compute_hash else None
        rel = relative_to_output(output_dir, path)
        db.upsert_media_ok(
            post_id=post_id,
            content_id=content_id,
            file_id=file_id,
            category="unknown",
            relative_path=rel,
            source_url=None,
            content_length=path.stat().st_size,
            etag=None,
            last_modified=None,
            sha256=sha256,
        )
        stats.media_indexed += 1
        if meta is not None:
            media_list.append(
                {
                    "content_id": content_id,
                    "file_id": file_id,
                    "content_category": "unknown",
                    "url": "",
                    "local_filename": path.name,
                    "relative_path": rel,
                }
            )

    # metadata.json の relative_path を新レイアウトに合わせて再構築する
    if meta is not None:
        meta["fanclub_id"] = fanclub_id
        meta["fanclub_name"] = fanclub_name
        meta["post_id"] = post_id
        meta["title"] = title
        meta["media"] = media_list
        _write_metadata(dest_post_dir, meta)

    if moved:
        logger.info(
            "migrate: %s -> %s",
            src_post_dir.name,
            dest_post_dir.relative_to(output_dir),
        )


def _write_metadata(post_dir: Path, payload: dict) -> None:
    path = post_dir / "metadata.json"
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _parse_fanclub_dir(name: str) -> tuple[str, str] | None:
    m = _STABLE_FANCLUB_RE.match(name)
    if m:
        return m.group(1), m.group(1)
    m = _LEGACY_FANCLUB_RE.match(name)
    if m:
        return m.group(1), m.group(2)
    return None


def _parse_post_dir(name: str) -> tuple[str, str] | None:
    m = _STABLE_POST_RE.match(name)
    if m:
        return m.group(1), m.group(1)
    m = _LEGACY_POST_RE.match(name)
    if m:
        return m.group(1), m.group(2)
    return None


def _load_metadata(post_dir: Path) -> dict | None:
    path = post_dir / "metadata.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _guess_filename(
    post_dir: Path,
    content_id: str,
    file_id: str,
    url: str,
) -> str | None:
    candidates: list[str] = []
    if content_id and file_id and content_id != file_id:
        candidates.append(f"{content_id}_{file_id}")
    if content_id:
        candidates.append(content_id)
    for path in post_dir.iterdir():
        if not path.is_file():
            continue
        stem = path.stem
        for prefix in candidates:
            if stem == prefix or stem.startswith(prefix + "_"):
                return path.name
    return None


def _parse_media_filename(name: str) -> tuple[str, str] | None:
    if name == "metadata.json":
        return None
    stem = Path(name).stem
    parts = stem.split("_")
    if not parts:
        return None
    content_id = parts[0]
    file_id = parts[1] if len(parts) > 1 else content_id
    return content_id, file_id


def _hash_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(256 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()
