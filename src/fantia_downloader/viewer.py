"""ファンクラブごとのオフライン HTML ビューワーを生成する。

`file://` では fetch と ES Modules が使えない。一覧は index.html に埋め込み、
投稿本文は通常の script として `viewer/post_{id}.js` を後から読む。
検索用の本文は一覧へ全文で入れる。タイトルと本文の写しは texts.json にまとめる。
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Iterable, TextIO

logger = logging.getLogger(__name__)

_VIEWER_VERSION = 11
_IGNORED_LOCAL_NAMES = frozenset({"thumbs.db", "ehthumbs.db"})
_THUMB_EDGE = 480
_THUMB_QUALITY = 75
_TEMPLATE_PATH = Path(__file__).with_name("viewer_page.html")
_VENDOR_DIR = Path(__file__).with_name("vendor")
_POST_DIR_RE = re.compile(r"^post_(\d+)$")
_FANCLUB_DIR_RE = re.compile(r"^fanclub_(\d+)$")
_IMAGE_MARKER_RE = re.compile(r"\[image:[^\]]*\]")
_WHITESPACE_RE = re.compile(r"\s+")
_TEXT_KINDS = frozenset({"locked", "expired", "unknown", "retained"})

_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"})
_NATIVE_VIDEO_EXTS = frozenset({".mp4", ".m4v", ".webm"})
_TRY_VIDEO_EXTS = frozenset({".mov"})
_EXTERNAL_VIDEO_EXTS = frozenset({".mkv", ".avi", ".wmv", ".mpeg", ".mpg"})

_pillow_warned = False
_ffmpeg_warned = False


def classify_media(filename: str) -> str:
    """拡張子からビューワー上の扱いを返す。"""
    ext = Path(filename).suffix.lower()
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _NATIVE_VIDEO_EXTS:
        return "video"
    if ext in _TRY_VIDEO_EXTS:
        return "video_try"
    if ext in _EXTERNAL_VIDEO_EXTS:
        return "video_external"
    return "file"


def rebuild_viewers_for_ids(output_dir: Path, fanclub_ids: Iterable[str]) -> None:
    """指定したファンクラブの index.html を、ディスク上の metadata から作り直す。"""
    ids = sorted({fanclub_id for fanclub_id in fanclub_ids if fanclub_id.isdigit()})
    for fanclub_id in ids:
        fanclub_dir = output_dir / f"fanclub_{fanclub_id}"
        if not fanclub_dir.is_dir():
            logger.info("ビューワー対象のディレクトリが無い: %s", fanclub_dir)
            continue
        try:
            count = rebuild_fanclub_viewer(fanclub_dir)
        except OSError as exc:
            logger.error("ビューワーの更新に失敗した: %s (%s)", fanclub_dir, exc)
            continue
        logger.info(
            "ビューワーを更新した: %s (%s 投稿)",
            fanclub_dir / "index.html",
            count,
        )


def rebuild_all_viewers(output_dir: Path) -> None:
    """安定レイアウトの fanclub_{id}/ すべてを作り直す。"""
    if not output_dir.is_dir():
        return
    ids: list[str] = []
    for child in output_dir.iterdir():
        match = _FANCLUB_DIR_RE.fullmatch(child.name)
        if match and child.is_dir():
            ids.append(match.group(1))
    rebuild_viewers_for_ids(output_dir, ids)


def rebuild_fanclub_viewer(
    fanclub_dir: Path,
    *,
    progress_stream: TextIO | None = None,
) -> int:
    """1ファンクラブ分の index.html、texts.json、投稿スクリプト、サムネイルを書く。"""
    match = _FANCLUB_DIR_RE.fullmatch(fanclub_dir.name)
    if match is None:
        raise ValueError(f"ファンクラブディレクトリではない: {fanclub_dir.name}")
    fanclub_id = match.group(1)
    built: list[dict] = []
    text_posts: list[dict] = []
    keep_ids: set[str] = set()
    readable: list[tuple[Path, Path, dict]] = []
    for post_dir in _post_dirs(fanclub_dir):
        meta_path = post_dir / "metadata.json"
        meta = _load_meta(meta_path)
        if meta is None:
            continue
        readable.append((post_dir, meta_path, meta))
    progress = _ViewerProgress(
        fanclub_dir.name,
        len(readable),
        progress_stream if progress_stream is not None else sys.stderr,
    )
    with progress:
        for post_dir, meta_path, meta in readable:
            post_id = _post_id(post_dir)
            progress.advance(post_id)
            reused = _reuse_post(post_dir, meta_path, meta)
            if reused is None:
                entry, payload, thumb_names = _build_post(post_dir, meta_path, meta)
                _write_post_script(fanclub_dir, post_id, payload)
            else:
                entry, thumb_names = reused
            keep_ids.add(post_id)
            _prune_thumbs(fanclub_dir / "viewer" / "thumbs" / post_id, thumb_names)
            built.append(entry)
            text_posts.append(_text_post(post_id, meta))

    built.sort(key=_catalog_sort_key, reverse=True)
    text_posts.sort(key=_catalog_sort_key, reverse=True)
    fanclub_name = next(
        (str(item["fanclub_name"]) for item in built if item.get("fanclub_name")),
        f"ファンクラブ {fanclub_id}",
    )
    catalog = {
        "fanclub_id": fanclub_id,
        "fanclub_name": fanclub_name,
        "posts": [
            {
                "id": item["id"],
                "title": item["title"],
                "posted_at": item["posted_at"],
                "cover": item["cover"],
                "video_cover": item["video_cover"],
                "images": item["images"],
                "videos": item["videos"],
                "text": item["text"],
                "tags": item["tags"],
                "likes_count": item["likes_count"],
                "complete": item["complete"],
            }
            for item in built
        ],
    }
    _prune_viewer_files(fanclub_dir, keep_ids)
    _install_vendor(fanclub_dir)
    page = _render_page(catalog)
    _atomic_text(fanclub_dir / "index.html", page)
    _atomic_text(fanclub_dir / "texts.json", _render_texts(fanclub_id, fanclub_name, text_posts))
    return len(built)


class _ClearProgressFilter(logging.Filter):
    """ログを出す直前に、同じ行へ描いた進捗を消す。"""

    def __init__(self, progress: "_ViewerProgress") -> None:
        super().__init__()
        self._progress = progress

    def filter(self, record: logging.LogRecord) -> bool:
        self._progress.clear()
        return True


class _ViewerProgress:
    """投稿単位の進捗。端末では同じ行を上書きし、それ以外は間引いてログする。"""

    _BAR_WIDTH = 20

    def __init__(self, label: str, total: int, stream: TextIO) -> None:
        self.label = label
        self.total = total
        self.done = 0
        self._stream = stream
        self._tty = bool(total) and bool(stream.isatty())
        self._width = 0
        self._filter = _ClearProgressFilter(self)

    def __enter__(self) -> "_ViewerProgress":
        if self.total:
            logger.addFilter(self._filter)
        return self

    def __exit__(self, *exc: object) -> None:
        if self.total:
            logger.removeFilter(self._filter)
        self.clear()

    def advance(self, post_id: str) -> None:
        if self.total <= 0:
            return
        self.done += 1
        if self._tty:
            self._draw(post_id)
            return
        step = max(1, self.total // 20)
        if self.done == 1 or self.done == self.total or self.done % step == 0:
            logger.info("%s", self._line(post_id))

    def clear(self) -> None:
        if not self._tty or self._width == 0:
            return
        self._stream.write("\r" + (" " * self._width) + "\r")
        self._stream.flush()
        self._width = 0

    def _draw(self, post_id: str) -> None:
        line = self._line(post_id)
        pad = max(0, self._width - len(line))
        self._stream.write("\r" + line + (" " * pad))
        self._stream.flush()
        self._width = len(line)

    def _line(self, post_id: str) -> str:
        filled = (self._BAR_WIDTH * self.done) // self.total
        bar = "#" * filled + "-" * (self._BAR_WIDTH - filled)
        percent = (100 * self.done) // self.total
        return (
            f"ビューワー {self.label}  [{bar}]  {self.done}/{self.total}  "
            f"{percent}%  post_{post_id}"
        )


def _catalog_sort_key(item: dict) -> tuple:
    """新しい投稿を先にする。同じ時刻は投稿 ID の大きい順。日付不明は末尾。"""
    moment = _posted_at_utc(str(item.get("posted_at") or ""))
    post_id = str(item.get("id") or "")
    number = int(post_id) if post_id.isdigit() else -1
    if moment is None:
        return (0, 0.0, number)
    return (1, moment.timestamp(), number)


def _posted_at_utc(value: str) -> datetime | None:
    text = value.strip()
    if not text:
        return None
    parsed: datetime | None = None
    if "T" in text or text[:1].isdigit():
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            parsed = None
    if parsed is None:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _post_id(post_dir: Path) -> str:
    match = _POST_DIR_RE.fullmatch(post_dir.name)
    if match is None:
        raise ValueError(f"投稿ディレクトリではない: {post_dir.name}")
    return match.group(1)


def _post_dirs(fanclub_dir: Path) -> list[Path]:
    found: list[Path] = []
    for child in fanclub_dir.iterdir():
        if not child.is_dir() or _POST_DIR_RE.fullmatch(child.name) is None:
            continue
        if (child / "metadata.json").is_file():
            found.append(child)
    return found


def _load_meta(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("metadata.json を読めなかった: %s (%s)", path, exc)
        return None
    if not isinstance(data, dict):
        logger.warning("metadata.json がオブジェクトではない: %s", path)
        return None
    return data


def _build_post(
    post_dir: Path,
    meta_path: Path,
    meta: dict,
) -> tuple[dict, dict, set[str]]:
    post_id = _post_id(post_dir)
    contents_out: list[dict] = []
    images = 0
    videos = 0
    cover: str | None = None
    video_cover = False
    thumb_names: set[str] = set()
    content_flags: list[bool] = []
    for content in meta.get("contents") or []:
        if not isinstance(content, dict):
            continue
        content_id = str(content.get("content_id") or "")
        title = str(content.get("title") or "")
        if content_id == "post-body" or title == "post-body":
            title = ""
        files_out: list[dict] = []
        for raw in _unique_files(content.get("files") or []):
            filename = _safe_filename(str(raw.get("local_filename") or ""))
            if filename is None or filename.lower() in _IGNORED_LOCAL_NAMES:
                continue
            kind = classify_media(filename)
            href = f"post_{post_id}/{filename}"
            thumb: str | None = None
            pixels: tuple[int, int] | None = None
            if kind == "image":
                images += 1
                thumb_name, thumb_rel = _ensure_thumb(
                    post_dir / filename,
                    meta_path,
                    post_dir.parent,
                    post_id,
                    filename,
                )
                if thumb_name is not None:
                    thumb_names.add(thumb_name)
                    thumb = thumb_rel
                    if cover is None:
                        cover = thumb_rel
                        video_cover = False
                pixels = _image_pixels(post_dir / filename)
            elif kind in {"video", "video_try", "video_external"}:
                videos += 1
                thumb_name, thumb_rel = _ensure_video_thumb(
                    post_dir / filename,
                    meta_path,
                    post_dir.parent,
                    post_id,
                    filename,
                )
                if thumb_name is not None:
                    thumb_names.add(thumb_name)
                    thumb = thumb_rel
                    if cover is None:
                        cover = thumb_rel
                        video_cover = True
            file_id = str(raw.get("file_id") or "")
            entry: dict = {
                "file_id": file_id,
                "name": filename,
                "href": href,
                "thumb": thumb,
                "kind": kind,
            }
            size = _file_size(post_dir / filename)
            if size is not None:
                entry["bytes"] = size
            if pixels is not None:
                entry["width"], entry["height"] = pixels
            files_out.append(entry)
        text = str(content.get("text") or "")
        revisions = _clean_revisions(content.get("revisions"))
        if not text.strip() and not files_out and not revisions:
            continue
        content_flags.append(
            _content_is_complete(post_dir, files_out)
        )
        content_entry: dict = {
            "content_id": content_id,
            "category": str(content.get("category") or ""),
            "title": title,
            "files": files_out,
        }
        if text.strip():
            content_entry["text"] = text
        if revisions:
            content_entry["revisions"] = revisions
        contents_out.append(content_entry)

    contents_out.sort(key=lambda item: item["content_id"] != "post-body")
    post_complete = _post_is_complete(meta, content_flags)
    payload = {
        "id": post_id,
        "title": str(meta.get("title") or ""),
        "posted_at": str(meta.get("posted_at") or ""),
        "skipped": _skipped_payload(meta),
        "complete": post_complete,
        "contents": contents_out,
    }
    title_history = _clean_title_history(meta.get("title_history"))
    if title_history:
        payload["title_history"] = title_history
    catalog_entry = {
        "id": post_id,
        "title": payload["title"],
        "posted_at": payload["posted_at"],
        "cover": cover,
        "video_cover": video_cover,
        "images": images,
        "videos": videos,
        "text": _search_blob(meta),
        "fanclub_name": str(meta.get("fanclub_name") or ""),
        "complete": post_complete,
        **_catalog_stats(meta),
    }
    return catalog_entry, payload, thumb_names


def _reuse_post(
    post_dir: Path,
    meta_path: Path,
    meta: dict,
) -> tuple[dict, set[str]] | None:
    """変わっていない投稿スクリプトから一覧項目を組み立てる。

    画像の開き直しを省く。ファイルが増えた、新しい、サムネイルが欠けたときは None。
    """
    post_id = _post_id(post_dir)
    script = post_dir.parent / "viewer" / f"post_{post_id}.js"
    if not _script_is_current(script, meta_path):
        return None
    payload = _read_post_payload(script, post_id)
    if payload is None:
        return None
    files_by_name = _payload_files(payload)
    if set(files_by_name) != _media_names(meta):
        return None
    try:
        script_mtime = script.stat().st_mtime
    except OSError:
        return None
    thumb_names: set[str] = set()
    fanclub_dir = post_dir.parent
    for name, item in files_by_name.items():
        source = post_dir / name
        try:
            if not source.is_file() or source.stat().st_mtime > script_mtime:
                return None
        except OSError:
            return None
        thumb = item.get("thumb")
        if not thumb:
            continue
        thumb_path = fanclub_dir / str(thumb)
        if not thumb_path.is_file():
            return None
        thumb_names.add(thumb_path.name)
    cover, video_cover = _cover_choice(meta, files_by_name)
    images = 0
    videos = 0
    for item in files_by_name.values():
        kind = str(item.get("kind") or "")
        if kind == "image":
            images += 1
        elif kind in {"video", "video_try", "video_external"}:
            videos += 1
    entry = {
        "id": post_id,
        "title": str(payload.get("title") or ""),
        "posted_at": str(payload.get("posted_at") or ""),
        "cover": cover,
        "video_cover": video_cover,
        "images": images,
        "videos": videos,
        "text": _search_blob(meta),
        "fanclub_name": str(meta.get("fanclub_name") or ""),
        "complete": bool(payload.get("complete")),
        **_catalog_stats(meta),
    }
    return entry, thumb_names


def _read_post_payload(path: Path, post_id: str) -> dict | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    needle = f"window.__POSTS[{_js_json(post_id)}]="
    pos = text.find(needle)
    if pos < 0:
        return None
    raw = text[pos + len(needle):].lstrip()
    try:
        data, _end = json.JSONDecoder().raw_decode(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or str(data.get("id") or "") != post_id:
        return None
    return data


def _payload_files(payload: dict) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for content in payload.get("contents") or []:
        if not isinstance(content, dict):
            continue
        for item in content.get("files") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            if name:
                found[name] = item
    return found


def _media_names(meta: dict) -> set[str]:
    names: set[str] = set()
    for content in meta.get("contents") or []:
        if not isinstance(content, dict):
            continue
        for raw in _unique_files(content.get("files") or []):
            filename = _safe_filename(str(raw.get("local_filename") or ""))
            if filename is None or filename.lower() in _IGNORED_LOCAL_NAMES:
                continue
            names.add(filename)
    return names


def _cover_choice(meta: dict, files_by_name: dict[str, dict]) -> tuple[str | None, bool]:
    """metadata の並びで最初のサムネイルと、それが動画かを返す。"""
    for content in meta.get("contents") or []:
        if not isinstance(content, dict):
            continue
        for raw in _unique_files(content.get("files") or []):
            filename = _safe_filename(str(raw.get("local_filename") or ""))
            if filename is None or filename.lower() in _IGNORED_LOCAL_NAMES:
                continue
            item = files_by_name.get(filename)
            if item is None:
                continue
            thumb = item.get("thumb")
            if thumb:
                return str(thumb), str(item.get("kind") or "") != "image"
    return None, False


def _represented_content_ids(meta: dict) -> set[str]:
    found: set[str] = set()
    for content in meta.get("contents") or []:
        if isinstance(content, dict) and content.get("content_id"):
            found.add(str(content["content_id"]))
    return found


def _skipped_payload(meta: dict) -> dict:
    """contents に既にある ID は件数に足さない。古い metadata の二重記録を隠す。"""
    present = _represented_content_ids(meta)
    counts = {"locked": 0, "expired": 0, "unknown": 0}
    items: list[dict] = []
    for item in meta.get("skipped_contents") or []:
        if not isinstance(item, dict):
            continue
        content_id = str(item.get("content_id") or "")
        if content_id and content_id in present:
            continue
        kind = str(item.get("kind") or "")
        if kind in counts:
            counts[kind] += 1
        if content_id and content_id != "post-body":
            entry = {"content_id": content_id, "kind": kind}
            title = str(item.get("title") or "").strip()
            if title and title != "post-body":
                entry["title"] = title
            items.append(entry)
    return {**counts, "items": items}


def _content_is_complete(post_dir: Path, files_out: list[dict]) -> bool:
    """載っているファイルがすべてディスクにある。"""
    for item in files_out:
        if not (post_dir / str(item["name"])).is_file():
            return False
    return True


def _post_is_complete(meta: dict, content_flags: list[bool]) -> bool:
    """手元の中身が揃い、一度も取れていないコンテンツが無い。"""
    skipped = _skipped_payload(meta)
    if skipped["locked"] or skipped["expired"] or skipped["unknown"]:
        return False
    if not content_flags:
        return False
    return all(content_flags)


def _catalog_stats(meta: dict) -> dict:
    """一覧に出すタグ名とお気に入り数。古い metadata にはキーが無い。"""
    return {
        "tags": _tag_names(meta.get("tags")),
        "likes_count": _likes_count(meta.get("likes_count")),
    }


def _tag_names(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def _likes_count(raw: object) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return None
    return raw


def _search_text(texts: list[str]) -> str:
    """検索用に、画像マーカーを除いて空白を畳んだ全文を返す。"""
    merged = _IMAGE_MARKER_RE.sub(" ", "\n".join(texts))
    return _WHITESPACE_RE.sub(" ", merged).strip()


def _search_blob(meta: dict) -> str:
    """最新の本文に、変更前のタイトルと本文を足した検索用文字列。"""
    texts: list[str] = []
    for content in meta.get("contents") or []:
        if not isinstance(content, dict):
            continue
        text = str(content.get("text") or "")
        if text.strip():
            texts.append(text)
        for revision in _clean_revisions(content.get("revisions")):
            title = str(revision.get("title") or "")
            if title:
                texts.append(title)
            old = str(revision.get("text") or "")
            if old.strip():
                texts.append(old)
    for item in _clean_title_history(meta.get("title_history")):
        texts.append(str(item["title"]))
    return _search_text(texts)


def _clean_title_history(raw: object) -> list[dict]:
    if not isinstance(raw, list):
        return []
    cleaned: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title or title == "post-body":
            continue
        entry = {"title": title}
        recorded_at = item.get("recorded_at")
        if isinstance(recorded_at, str) and recorded_at.strip():
            entry["recorded_at"] = recorded_at.strip()
        cleaned.append(entry)
    return cleaned


def _clean_revisions(raw: object) -> list[dict]:
    if not isinstance(raw, list):
        return []
    cleaned: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        entry: dict = {}
        title = str(item.get("title") or "").strip()
        text = item.get("text")
        if title and title != "post-body":
            entry["title"] = title
        if isinstance(text, str) and text.strip():
            entry["text"] = text
        if "title" not in entry and "text" not in entry:
            continue
        recorded_at = item.get("recorded_at")
        if isinstance(recorded_at, str) and recorded_at.strip():
            entry["recorded_at"] = recorded_at.strip()
        cleaned.append(entry)
    return cleaned


def _text_post(post_id: str, meta: dict) -> dict:
    """texts.json の投稿1件。空のタイトルと空白だけの本文は省く。

    期限切れ・権限不足・不明・引き継ぎは、本文が無くてもコンテンツとして残す。
    skipped_contents のうち contents に無い ID も同じ並びに足す。
    """
    contents: list[dict] = []
    for content in meta.get("contents") or []:
        if not isinstance(content, dict):
            continue
        item = _text_content(content)
        if item is not None:
            contents.append(item)
    present = {item["content_id"] for item in contents if item["content_id"]}
    for skipped in meta.get("skipped_contents") or []:
        if not isinstance(skipped, dict):
            continue
        content_id = str(skipped.get("content_id") or "")
        if content_id and content_id in present:
            continue
        item = _text_content(skipped)
        if item is None:
            continue
        contents.append(item)
        if content_id:
            present.add(content_id)
    contents.sort(key=lambda item: item["content_id"] != "post-body")
    post = {
        "id": post_id,
        "title": str(meta.get("title") or ""),
        "posted_at": str(meta.get("posted_at") or ""),
        "contents": contents,
    }
    title_history = _clean_title_history(meta.get("title_history"))
    if title_history:
        post["title_history"] = title_history
    return post


def _text_content(content: dict) -> dict | None:
    """タイトル・本文・期限切れなどの印があるコンテンツだけを返す。"""
    title = str(content.get("title") or "").strip()
    if title == "post-body":
        title = ""
    text = str(content.get("text") or "")
    kind = str(content.get("kind") or "")
    revisions = _clean_revisions(content.get("revisions"))
    marked = kind in _TEXT_KINDS
    if not title and not text.strip() and not marked and not revisions:
        return None
    item: dict = {"content_id": str(content.get("content_id") or "")}
    if title:
        item["title"] = title
    if text.strip():
        item["text"] = text
    if marked:
        item["kind"] = kind
    if revisions:
        item["revisions"] = revisions
    return item


def _render_texts(fanclub_id: str, fanclub_name: str, posts: list[dict]) -> str:
    rendered: list[dict] = []
    for item in posts:
        post = {
            "id": item["id"],
            "title": item["title"],
            "posted_at": item["posted_at"],
            "contents": item["contents"],
        }
        if item.get("title_history"):
            post["title_history"] = item["title_history"]
        rendered.append(post)
    payload = {
        "fanclub_id": fanclub_id,
        "fanclub_name": fanclub_name,
        "posts": rendered,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _unique_files(files: list) -> list[dict]:
    """同じローカルファイルは1件にする。current を local_only より優先する。"""
    chosen: list[dict] = []
    index: dict[str, int] = {}
    for raw in files:
        if not isinstance(raw, dict):
            continue
        filename = _safe_filename(str(raw.get("local_filename") or ""))
        if filename is None:
            chosen.append(raw)
            continue
        slot = index.get(filename)
        if slot is None:
            index[filename] = len(chosen)
            chosen.append(raw)
            continue
        current = chosen[slot]
        if (
            str(current.get("availability") or "") == "local_only"
            and str(raw.get("availability") or "") != "local_only"
        ):
            chosen[slot] = raw
    return chosen


def _safe_filename(name: str) -> str | None:
    if not name or name in {".", ".."}:
        return None
    if name != Path(name).name or "/" in name or "\\" in name:
        return None
    return name


def _image_pixels(path: Path) -> tuple[int, int] | None:
    """表示向きを反映した幅と高さを返す。"""
    if not path.is_file():
        return None
    image_mod = _pillow()
    if image_mod is None:
        return None
    image_cls, image_ops = image_mod
    try:
        with image_cls.open(path) as im:
            im = image_ops.exif_transpose(im) or im
            width, height = im.size
    except Exception as exc:  # noqa: BLE001
        logger.warning("画像サイズを読めなかった: %s (%s)", path, exc)
        return None
    if width <= 0 or height <= 0:
        return None
    return int(width), int(height)


def _file_size(path: Path) -> int | None:
    try:
        if path.is_file():
            return path.stat().st_size
    except OSError:
        return None
    return None


def _ensure_thumb(
    source: Path,
    meta_path: Path,
    fanclub_dir: Path,
    post_id: str,
    filename: str,
) -> tuple[str | None, str | None]:
    if not source.is_file():
        return None, None
    thumb_name = f"{Path(filename).stem}.jpg"
    dest = fanclub_dir / "viewer" / "thumbs" / post_id / thumb_name
    rel = f"viewer/thumbs/{post_id}/{thumb_name}"
    if _thumb_is_current(source, meta_path, dest):
        return thumb_name, rel
    if _write_thumb(source, dest):
        return thumb_name, rel
    return None, None


def _thumb_is_current(source: Path, meta_path: Path, dest: Path) -> bool:
    if not dest.is_file():
        return False
    try:
        dest_mtime = dest.stat().st_mtime
        newest = max(source.stat().st_mtime, meta_path.stat().st_mtime)
    except OSError:
        return False
    return dest_mtime >= newest


def _ensure_video_thumb(
    source: Path,
    meta_path: Path,
    fanclub_dir: Path,
    post_id: str,
    filename: str,
) -> tuple[str | None, str | None]:
    if not source.is_file():
        return None, None
    thumb_name = f"{Path(filename).stem}.jpg"
    dest = fanclub_dir / "viewer" / "thumbs" / post_id / thumb_name
    rel = f"viewer/thumbs/{post_id}/{thumb_name}"
    if _thumb_is_current(source, meta_path, dest):
        return thumb_name, rel
    if _write_video_thumb(source, dest):
        return thumb_name, rel
    return None, None


def _write_video_thumb(source: Path, dest: Path) -> bool:
    global _ffmpeg_warned
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        if not _ffmpeg_warned:
            logger.warning("ffmpeg が無いため動画サムネイルを省略する")
            _ffmpeg_warned = True
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    # 拡張子が .jpg でないと ffmpeg が JPEG と判定できない。
    tmp = dest.with_name(dest.stem + ".part.jpg")
    scale = (
        f"scale={_THUMB_EDGE}:{_THUMB_EDGE}:force_original_aspect_ratio=decrease,"
        "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    )
    last_error = ""
    for seek in ("1", "0"):
        tmp.unlink(missing_ok=True)
        command = [
            ffmpeg,
            "-y",
            "-ss",
            seek,
            "-i",
            str(source),
            "-frames:v",
            "1",
            "-vf",
            scale,
            "-q:v",
            "4",
            str(tmp),
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("動画サムネイルを作れなかった: %s (%s)", source, exc)
            tmp.unlink(missing_ok=True)
            return False
        if result.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(dest)
            return True
        last_error = _ffmpeg_tail(result)
    logger.warning("動画サムネイルを作れなかった: %s (%s)", source, last_error or "出力が空")
    tmp.unlink(missing_ok=True)
    return False


def _ffmpeg_tail(result: subprocess.CompletedProcess[bytes]) -> str:
    raw = result.stderr or b""
    text = raw.decode("utf-8", errors="replace").strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return f"exit {result.returncode}"
    return lines[-1][:300]


def _write_thumb(source: Path, dest: Path) -> bool:
    image_mod = _pillow()
    if image_mod is None:
        return False
    image_cls, image_ops = image_mod
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    try:
        with image_cls.open(source) as im:
            im = image_ops.exif_transpose(im) or im
            rgb = _to_rgb(image_cls, im)
            rgb.thumbnail((_THUMB_EDGE, _THUMB_EDGE), image_cls.Resampling.LANCZOS)
            rgb.save(tmp, "JPEG", quality=_THUMB_QUALITY, optimize=True)
        tmp.replace(dest)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("サムネイルを作れなかった: %s (%s)", source, exc)
        tmp.unlink(missing_ok=True)
        return False


def _pillow():
    global _pillow_warned
    try:
        from PIL import Image, ImageOps
    except ImportError:
        if not _pillow_warned:
            logger.warning("Pillow が無いためサムネイルを省略する")
            _pillow_warned = True
        return None
    return Image, ImageOps


def _to_rgb(image_cls, im):
    if getattr(im, "is_animated", False):
        im.seek(0)
    if im.mode == "RGB":
        return im
    if im.mode in {"RGBA", "LA"} or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        canvas = image_cls.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        return canvas
    return im.convert("RGB")


def _write_post_script(fanclub_dir: Path, post_id: str, payload: dict) -> None:
    dest = fanclub_dir / "viewer" / f"post_{post_id}.js"
    script = (
        f"/* viewer-{_VIEWER_VERSION} */\n"
        "window.__POSTS=window.__POSTS||{};\n"
        f"window.__POSTS[{_js_json(post_id)}]={_js_json(payload)};\n"
    )
    _atomic_text(dest, script)


def _script_is_current(path: Path, meta_path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        if path.stat().st_mtime < meta_path.stat().st_mtime:
            return False
        head = path.open(encoding="utf-8").read(24)
    except OSError:
        return False
    return head.startswith(f"/* viewer-{_VIEWER_VERSION} */")


def _prune_thumbs(thumb_dir: Path, keep: set[str]) -> None:
    if not thumb_dir.is_dir():
        return
    for child in thumb_dir.iterdir():
        if child.is_file() and child.name not in keep:
            child.unlink()


def _prune_viewer_files(fanclub_dir: Path, keep_ids: set[str]) -> None:
    viewer_dir = fanclub_dir / "viewer"
    if not viewer_dir.is_dir():
        return
    for path in viewer_dir.glob("post_*.js"):
        match = re.fullmatch(r"post_(\d+)\.js", path.name)
        if match and match.group(1) not in keep_ids:
            path.unlink()
    thumbs_root = viewer_dir / "thumbs"
    if not thumbs_root.is_dir():
        return
    for child in list(thumbs_root.iterdir()):
        if child.is_dir() and child.name not in keep_ids:
            shutil.rmtree(child)


def _install_vendor(fanclub_dir: Path) -> None:
    """拡大表示と動画再生のライブラリを fanclub の viewer/vendor へ置く。"""
    if not _VENDOR_DIR.is_dir():
        raise FileNotFoundError(f"ビューワー同梱ライブラリが無い: {_VENDOR_DIR}")
    dest = fanclub_dir / "viewer" / "vendor"
    dest.mkdir(parents=True, exist_ok=True)
    for path in _VENDOR_DIR.iterdir():
        if path.is_file():
            shutil.copyfile(path, dest / path.name)


def _plyr_sprite() -> str:
    text = (_VENDOR_DIR / "plyr.svg").read_text(encoding="utf-8")
    start = text.find("<svg")
    if start < 0:
        raise RuntimeError("plyr.svg に svg 要素が無い")
    return text[start:]


def _render_page(catalog: dict) -> str:
    template = _TEMPLATE_PATH.read_text(encoding="utf-8")
    title = catalog["fanclub_name"] or f"ファンクラブ {catalog['fanclub_id']}"
    page = template.replace("__PAGE_TITLE__", _html_text(title), 1)
    page = page.replace("__CATALOG_JSON__", _js_json(catalog), 1)
    page = page.replace("__PLYR_SPRITE__", _plyr_sprite(), 1)
    if "__CATALOG_JSON__" in page or "__PAGE_TITLE__" in page or "__PLYR_SPRITE__" in page:
        raise RuntimeError("ビューワーテンプレートの置換が残っている")
    if not page.endswith("\n"):
        page += "\n"
    return page


def _js_json(data: object) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return (
        text.replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
        .replace("<", "\\u003c")
    )


def _html_text(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(path)
