"""ファンクラブ投稿一覧の収集。"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator

from fantia_downloader.client import FantiaClient
from fantia_downloader.errors import StructureError

logger = logging.getLogger(__name__)

DEFAULT_MAX_PAGES = 500

_POST_HREF_RE = re.compile(r'class="link-block"[^>]*href="/posts/(\d+)"')
_POST_HREF_RE_ALT = re.compile(r'href="/posts/(\d+)"[^>]*class="link-block"')
# 一覧ページらしさの簡易判定（構造変化検出用）
_FANCLUB_MARKERS = (
    "fanclub",
    "post",
    "link-block",
)


def iter_fanclub_post_ids(
    client: FantiaClient,
    fanclub_id: str,
    *,
    limit: int | None = None,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> Iterator[str]:
    """ファンクラブの投稿 ID を新しい順に yield する。"""
    if max_pages < 1:
        raise ValueError("max_pages は 1 以上である")

    seen: set[str] = set()
    previous_page_ids: tuple[str, ...] | None = None
    page = 1
    yielded = 0

    while page <= max_pages:
        logger.info("ファンクラブ %s の投稿一覧 page=%s を取得する", fanclub_id, page)
        html = client.get_html(f"/fanclubs/{fanclub_id}/posts", params={"page": page})
        _assert_list_page_structure(html, fanclub_id, page)

        ids = _extract_post_ids(html)
        page_key = tuple(ids)

        if not ids:
            if page == 1:
                # 1 ページ目が空でも、マーカーがあれば投稿ゼロとして正常終了
                logger.info("投稿一覧が空である (fanclub=%s)", fanclub_id)
            else:
                logger.info("投稿一覧が空になったため終了する (page=%s)", page)
            return

        if previous_page_ids is not None and page_key == previous_page_ids:
            logger.info(
                "直前ページと同じ投稿集合が再出現したため終了する (page=%s)",
                page,
            )
            return

        previous_page_ids = page_key
        new_on_page = 0
        for post_id in ids:
            if post_id in seen:
                continue
            seen.add(post_id)
            new_on_page += 1
            yield post_id
            yielded += 1
            if limit is not None and yielded >= limit:
                return

        if new_on_page == 0:
            logger.info("新規投稿 ID が無いため終了する (page=%s)", page)
            return

        page += 1

    raise StructureError(
        f"ファンクラブ {fanclub_id} の投稿一覧が max_pages={max_pages} を超えた。"
        "ページネーション異常の可能性がある"
    )


def _assert_list_page_structure(html: str, fanclub_id: str, page: int) -> None:
    lowered = html.lower()
    if not any(marker in lowered for marker in _FANCLUB_MARKERS):
        raise StructureError(
            f"ファンクラブ {fanclub_id} page={page} の HTML に想定マーカーが無い。"
            "一覧ページの構造が変わった可能性がある"
        )


def _extract_post_ids(html: str) -> list[str]:
    ids = _POST_HREF_RE.findall(html)
    if not ids:
        ids = _POST_HREF_RE_ALT.findall(html)
    ordered: list[str] = []
    seen: set[str] = set()
    for post_id in ids:
        if post_id not in seen:
            seen.add(post_id)
            ordered.append(post_id)
    return ordered
