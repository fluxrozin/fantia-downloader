"""投稿詳細から画像・動画 URL を抽出する。"""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import urljoin

from fantia_downloader.util import require_numeric_id
from fantia_downloader.models import (
    KNOWN_EXPIRED_STATUSES,
    KNOWN_LOCKED_STATUSES,
    MediaFile,
    PostContent,
    PostInfo,
    SkippedContent,
    VisibilityKind,
)

logger = logging.getLogger(__name__)

ROOT = "https://fantia.jp"


def classify_visibility(status: str) -> VisibilityKind:
    """visible_status を visible / locked / unknown に分類する。

    空文字・欠落は権限確認不能のため UNKNOWN とする。
    """
    normalized = status.strip().lower()
    if normalized == "visible":
        return VisibilityKind.VISIBLE
    if normalized in KNOWN_EXPIRED_STATUSES:
        return VisibilityKind.EXPIRED
    if normalized in KNOWN_LOCKED_STATUSES:
        return VisibilityKind.LOCKED
    return VisibilityKind.UNKNOWN


def extract_post_info(post: dict[str, Any], *, include_thumb: bool = False) -> PostInfo:
    """API 応答の post オブジェクトから PostInfo を構築する。"""
    fanclub = post.get("fanclub") or {}
    post_id = require_numeric_id(post["id"], "post.id")
    fanclub_id = require_numeric_id(fanclub.get("id"), "fanclub.id")
    info = PostInfo(
        post_id=post_id,
        title=str(post.get("title") or ""),
        posted_at=str(post.get("posted_at") or ""),
        fanclub_id=fanclub_id,
        fanclub_name=str(fanclub.get("name") or ""),
        tags=_post_tags(post),
        likes_count=_likes_count(post),
    )

    contents = list(post.get("post_contents") or [])
    if include_thumb:
        thumb = _thumb_content(post)
        if thumb is not None:
            contents.insert(0, thumb)

    # 投稿リード本文は画面の先頭に置く
    lead_blog = _lead_blog_content(post)
    if lead_blog is not None:
        contents.insert(0, lead_blog)

    for content in contents:
        if not isinstance(content, dict):
            continue
        content_id = str(content.get("id") or "")
        category = str(content.get("category") or "")
        status = str(content.get("visible_status") or "")
        kind = classify_visibility(status)

        text, blog_files = _content_body(content, content_id, category)
        if kind != VisibilityKind.VISIBLE:
            info.skipped_contents.append(
                SkippedContent(
                    content_id=content_id,
                    status=status or "(empty)",
                    kind=kind,
                    category=category,
                    title=str(content.get("title") or ""),
                    text=text,
                )
            )
            if kind == VisibilityKind.LOCKED:
                logger.info(
                    "投稿 %s の content %s は権限不足の可能性 (visible_status=%s)",
                    info.post_id,
                    content_id,
                    status,
                )
            elif kind == VisibilityKind.EXPIRED:
                logger.info(
                    "投稿 %s の content %s は期限切れ (visible_status=%s)",
                    info.post_id,
                    content_id,
                    status,
                )
            else:
                logger.warning(
                    "投稿 %s の content %s は未知の visible_status=%s "
                    "（仕様変更の可能性）",
                    info.post_id,
                    content_id,
                    status,
                )
            continue

        files = _extract_content_media(content, content_id, category)
        if category == "blog":
            files.extend(blog_files)
        info.contents.append(
            PostContent(
                content_id=content_id,
                category=category,
                title=str(content.get("title") or ""),
                visible_status=status,
                kind=kind,
                text=text,
                media=files,
            )
        )
        info.media.extend(files)

    return info


def _post_tags(post: dict[str, Any]) -> list[str]:
    """投稿タグの名前だけを、出現順・重複なしで返す。"""
    raw = post.get("tags")
    if not isinstance(raw, list):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
        elif isinstance(item, str):
            name = item.strip()
        else:
            continue
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def _likes_count(post: dict[str, Any]) -> int | None:
    """いいね数。欠落や整数以外は None。"""
    value = post.get("likes_count")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _thumb_content(post: dict[str, Any]) -> dict[str, Any] | None:
    thumb = post.get("thumb")
    if not isinstance(thumb, dict):
        return None
    url = thumb.get("original")
    if not url:
        return None
    return {
        "id": "thumb",
        "title": "thumb",
        "category": "thumb",
        "download_uri": url,
        "visible_status": "visible",
    }


def _lead_blog_content(post: dict[str, Any]) -> dict[str, Any] | None:
    """投稿本体の blog_comment を blog content として扱う。"""
    raw = post.get("blog_comment")
    if isinstance(raw, str) and raw.strip():
        return {
            "id": "post-body",
            "title": "",
            "category": "blog",
            "comment": raw,
            "visible_status": "visible",
        }
    return None


def _extract_content_media(
    content: dict[str, Any],
    content_id: str,
    category: str,
) -> list[MediaFile]:
    files: list[MediaFile] = []
    filename_hint = str(content.get("filename") or "")

    photos = content.get("post_content_photos")
    if isinstance(photos, list):
        for photo in photos:
            if not isinstance(photo, dict):
                continue
            url_obj = photo.get("url") or {}
            if not isinstance(url_obj, dict):
                continue
            url = url_obj.get("original")
            if not url:
                continue
            files.append(
                MediaFile(
                    file_id=str(photo.get("id") or len(files)),
                    url=_absolute_url(str(url)),
                    content_id=content_id,
                    content_category=category or "photo_gallery",
                    filename_hint=filename_hint,
                )
            )

    download_uri = content.get("download_uri")
    if isinstance(download_uri, str) and download_uri:
        abs_url = _absolute_url(download_uri)
        if _should_take_download_uri(category, abs_url, filename_hint):
            files.append(
                MediaFile(
                    file_id=content_id or "download",
                    url=abs_url,
                    content_id=content_id,
                    content_category=category or "file",
                    filename_hint=filename_hint,
                )
            )

    return files


def _content_body(
    content: dict[str, Any],
    content_id: str,
    category: str,
) -> tuple[str, list[MediaFile]]:
    """本文と、ブログ本文に埋まった画像を返す。

    blog の comment は Quill Delta として畳む。それ以外の comment はそのまま残す。
    """
    if category == "blog":
        return _extract_blog(content, content_id)
    return _plain_comment(content), []


def _plain_comment(content: dict[str, Any]) -> str:
    comment = content.get("comment")
    if not isinstance(comment, str) or not comment.strip():
        return ""
    return comment


def _extract_blog(
    content: dict[str, Any],
    content_id: str,
) -> tuple[str, list[MediaFile]]:
    comment = content.get("comment")
    if not isinstance(comment, str) or not comment.strip():
        return "", []

    try:
        payload = json.loads(comment)
    except json.JSONDecodeError:
        logger.debug("blog content %s の comment を JSON として読めなかった", content_id)
        return comment, []
    if not isinstance(payload, dict):
        return comment, []

    parts: list[str] = []
    files: list[MediaFile] = []
    for op in payload.get("ops") or []:
        if not isinstance(op, dict):
            continue
        insert = op.get("insert")
        if isinstance(insert, str):
            parts.append(insert)
            continue
        if not isinstance(insert, dict):
            continue
        image = insert.get("fantiaImage")
        if not isinstance(image, dict):
            continue
        original = image.get("original_url")
        if not original:
            continue
        file_id = str(image.get("id") or len(files))
        if parts and not parts[-1].endswith("\n"):
            parts.append("\n")
        parts.append(f"[image:{file_id}]\n")
        files.append(
            MediaFile(
                file_id=file_id,
                url=_absolute_url(str(original)),
                content_id=content_id,
                content_category="blog",
            )
        )
    return "".join(parts).strip(), files


def _absolute_url(url: str) -> str:
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return urljoin(ROOT, url)


_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")
_VIDEO_EXTS = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".wmv", ".mpeg", ".mpg")


def _should_take_download_uri(category: str, url: str, filename_hint: str) -> bool:
    """download_uri を保存対象にするか判定する。

    - thumb: 常に取る
    - file: 画像・動画・その他添付を取る（拡張子不明の download パスも含む）
    - photo_gallery: ZIP のことが多いため除外
    - その他: 画像・動画らしいものだけ
    """
    if category == "thumb":
        return True
    if category == "photo_gallery":
        return False
    if category == "file":
        return True
    return _looks_like_image(url, filename_hint) or _looks_like_video(url, filename_hint)


def _looks_like_image(url: str, filename_hint: str) -> bool:
    return _has_extension(url, filename_hint, _IMAGE_EXTS)


def _looks_like_video(url: str, filename_hint: str) -> bool:
    return _has_extension(url, filename_hint, _VIDEO_EXTS)


def _has_extension(url: str, filename_hint: str, exts: tuple[str, ...]) -> bool:
    candidates = [
        filename_hint.lower(),
        url.lower().split("?", 1)[0],
    ]
    return any(any(c.endswith(ext) for ext in exts) for c in candidates if c)
