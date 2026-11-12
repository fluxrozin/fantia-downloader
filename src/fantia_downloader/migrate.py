"""旧ディレクトリレイアウトから安定IDレイアウトへの移行。"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from fantia_downloader.archive_db import (
    ArchiveDb,
    relative_to_output,
    stable_post_dir,
)
from fantia_downloader.errors import StructureError
from fantia_downloader.util import ensure_within_root, require_numeric_id
from fantia_downloader.viewer import rebuild_all_viewers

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

    rebuild_all_viewers(output_dir)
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

    media_rows = _media_rows(meta) if meta else []
    indexed_keys: set[tuple[str, str]] = set()
    indexed_names: set[str] = set()
    for item in media_rows:
        content_id = str(item.get("content_id") or "")
        file_id = str(item.get("file_id") or content_id)
        category = str(item.get("content_category") or "unknown")
        url = str(item.get("url") or "")
        filename = _guess_filename(
            dest_post_dir,
            content_id,
            file_id,
            str(item.get("local_filename") or ""),
        )
        if filename is None:
            # 別写真を指している古いパスは残さず、後段のファイル名走査に任せる。
            item.pop("local_filename", None)
            item.pop("relative_path", None)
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
        indexed_names.add(filename)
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
        if path.name in indexed_names:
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
        media_rows.append(
            {
                "content_id": content_id,
                "file_id": file_id,
                "content_category": "unknown",
                "url": "",
                "local_filename": path.name,
                "relative_path": rel,
            }
        )

    # metadata.json をコンテンツ単位へ再構築し、パスを新レイアウトに合わせる
    if meta is not None:
        meta["fanclub_id"] = fanclub_id
        meta["fanclub_name"] = fanclub_name
        meta["post_id"] = post_id
        meta["title"] = title
        meta["contents"] = _assemble_contents(media_rows, meta)
        meta.pop("media", None)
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


def _media_rows(meta: dict) -> list[dict]:
    """contents と旧 media 配列を、索引用のフラットなファイル行にする。"""
    rows: list[dict] = []
    seen: set[tuple[str, str]] = set()
    by_name: dict[tuple[str, str], int] = {}

    def add(row: dict) -> None:
        content_id = str(row.get("content_id") or "")
        file_id = str(row.get("file_id") or content_id)
        filename = str(row.get("local_filename") or "")
        if filename.lower() in {"thumbs.db", "ehthumbs.db"}:
            return
        name_key = (content_id, filename) if filename else None
        if name_key and name_key in by_name and not _distinct_photo(filename, file_id):
            index = by_name[name_key]
            current = rows[index]
            if (
                str(current.get("availability") or "") == "local_only"
                and str(row.get("availability") or "") != "local_only"
            ):
                copied = dict(row)
                copied["content_id"] = content_id
                copied["file_id"] = file_id
                rows[index] = copied
            return
        key = (content_id, file_id)
        if key in seen:
            return
        seen.add(key)
        copied = dict(row)
        copied["content_id"] = content_id
        copied["file_id"] = file_id
        if name_key:
            by_name[name_key] = len(rows)
        rows.append(copied)

    contents = meta.get("contents")
    if isinstance(contents, list):
        for content in contents:
            if not isinstance(content, dict):
                continue
            content_id = str(content.get("content_id") or "")
            category = str(content.get("category") or "")
            for item in content.get("files") or []:
                if not isinstance(item, dict):
                    continue
                row = dict(item)
                row["content_id"] = content_id
                row["content_category"] = category or row.get("content_category") or "unknown"
                add(row)
    for item in meta.get("media") or []:
        if isinstance(item, dict):
            add(item)
    return rows


def _assemble_contents(rows: list[dict], meta: dict) -> list[dict]:
    """ファイル行をコンテンツへまとめ、既存の本文を残す。"""
    prior: dict[str, dict] = {}
    order: list[str] = []
    contents = meta.get("contents")
    if isinstance(contents, list):
        for content in contents:
            if not isinstance(content, dict):
                continue
            content_id = str(content.get("content_id") or "")
            if not content_id or content_id in prior:
                continue
            prior[content_id] = content
            order.append(content_id)

    grouped: dict[str, list[dict]] = {}
    categories: dict[str, str] = {}
    for row in rows:
        content_id = str(row.get("content_id") or "")
        grouped.setdefault(content_id, []).append(row)
        if content_id not in order:
            order.append(content_id)
        categories.setdefault(
            content_id,
            str(row.get("content_category") or ""),
        )

    skipped: dict[str, dict] = {}
    for item in meta.get("skipped_contents") or []:
        if not isinstance(item, dict):
            continue
        content_id = str(item.get("content_id") or "")
        if content_id:
            skipped[content_id] = item

    assembled: list[dict] = []
    for content_id in order:
        entry = _content_entry(
            content_id,
            grouped.get(content_id, []),
            prior.get(content_id),
            skipped.get(content_id),
            categories.get(content_id, ""),
        )
        text = entry.get("text") or ""
        revisions = entry.get("revisions") or []
        if not entry["files"] and not str(text).strip() and not revisions:
            continue
        assembled.append(entry)
    return assembled


def _content_entry(
    content_id: str,
    rows: list[dict],
    prior: dict | None,
    skipped: dict | None,
    fallback_category: str,
) -> dict:
    category = ""
    title = ""
    visible_status = ""
    kind = ""
    if prior is not None:
        category = str(prior.get("category") or "")
        title = str(prior.get("title") or "")
        visible_status = str(prior.get("visible_status") or "")
        kind = str(prior.get("kind") or "")
    if not category:
        category = fallback_category or "unknown"
    if not kind:
        if skipped is not None:
            kind = str(skipped.get("kind") or "unknown")
            if not visible_status:
                status = str(skipped.get("status") or "")
                visible_status = "" if status == "(empty)" else status
        elif rows and all(
            str(row.get("availability") or "") == "local_only" for row in rows
        ):
            kind = "retained"
        else:
            kind = "visible"
    entry = {
        "content_id": content_id,
        "category": category,
        "title": title,
        "visible_status": visible_status,
        "kind": kind,
        "files": _dedupe_files(_file_from_row(row) for row in rows),
    }
    if prior is not None:
        text = prior.get("text")
        if isinstance(text, str) and text.strip():
            entry["text"] = text
            source = prior.get("text_source")
            entry["text_source"] = source if source in {"current", "retained"} else "retained"
        revisions = prior.get("revisions")
        if isinstance(revisions, list):
            kept = [item for item in revisions if isinstance(item, dict)]
            if kept:
                entry["revisions"] = kept
    return entry


def _file_from_row(row: dict) -> dict:
    item = {
        "file_id": str(row.get("file_id") or row.get("content_id") or ""),
        "url": str(row.get("url") or ""),
    }
    hint = row.get("filename_hint")
    if isinstance(hint, str) and hint:
        item["filename_hint"] = hint
    local_filename = str(row.get("local_filename") or "")
    relative_path = str(row.get("relative_path") or "")
    if local_filename:
        item["local_filename"] = local_filename
    if relative_path:
        item["relative_path"] = relative_path
    item["availability"] = str(row.get("availability") or "current")
    return item


def _dedupe_files(files: Iterable[dict]) -> list[dict]:
    by_id: dict[str, dict] = {}
    order: list[str] = []
    for item in files:
        if not isinstance(item, dict):
            continue
        file_id = str(item.get("file_id") or "")
        if file_id not in by_id:
            order.append(file_id)
            by_id[file_id] = item
            continue
        if item.get("relative_path") and not by_id[file_id].get("relative_path"):
            by_id[file_id] = item
    return [by_id[file_id] for file_id in order]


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


def _distinct_photo(filename: str, file_id: str) -> bool:
    """同じパスを共有していても、別の写真 ID なら別名の行として残す。"""
    parsed = _parse_media_filename(filename)
    if parsed is None or not file_id.isdigit():
        return False
    return file_id != parsed[1]


def _guess_filename(
    post_dir: Path,
    content_id: str,
    file_id: str,
    local_filename: str = "",
) -> str | None:
    """この file_id の実ファイル名を返す。

    ギャラリーは `{content_id}_{file_id}.ext` が並ぶ。コンテンツ ID だけの前方一致は
    隣の写真にも当たるので、ファイル名から読んだ ID が一致するものだけを返す。
    """
    hinted = Path(local_filename).name if local_filename else ""
    if hinted and _file_belongs(post_dir, hinted, content_id, file_id):
        return hinted

    exact_stem = (
        f"{content_id}_{file_id}" if file_id and file_id != content_id else content_id
    )
    exact_name: str | None = None
    prefixed_name: str | None = None
    for path in post_dir.iterdir():
        if not path.is_file() or not _file_belongs(post_dir, path.name, content_id, file_id):
            continue
        if path.stem == exact_stem:
            exact_name = path.name
            break
        if prefixed_name is None:
            prefixed_name = path.name
    return exact_name or prefixed_name


def _file_belongs(post_dir: Path, name: str, content_id: str, file_id: str) -> bool:
    if not name or Path(name).name != name:
        return False
    path = post_dir / name
    if not path.is_file():
        return False
    return _parse_media_filename(name) == (content_id, file_id)


def _parse_media_filename(name: str) -> tuple[str, str] | None:
    if name == "metadata.json" or name.lower() in {"thumbs.db", "ehthumbs.db"}:
        return None
    stem = Path(name).stem
    parts = stem.split("_")
    if not parts:
        return None
    content_id = parts[0]
    if len(parts) > 1 and parts[1].isdigit():
        return content_id, parts[1]
    return content_id, content_id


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
