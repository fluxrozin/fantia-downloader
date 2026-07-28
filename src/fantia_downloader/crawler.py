"""ファンクラブ投稿一覧の収集。"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from html.parser import HTMLParser

from fantia_downloader.client import FantiaClient
from fantia_downloader.errors import StructureError

logger = logging.getLogger(__name__)

DEFAULT_MAX_PAGES = 500

# 一覧ページらしさの判定（ログイン／エラーページ誤認を減らす）
_FANCLUB_MARKERS = (
    'class="post"',
    "class='post'",
    "link-block",
    "/fanclubs/",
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
    if limit is not None and limit < 1:
        raise ValueError("limit は 1 以上である")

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
    """投稿カード内の link-block に限定して投稿 ID を抽出する。"""
    parser = _PostListParser()
    try:
        parser.feed(html)
    except Exception:  # noqa: BLE001 - 壊れた HTML でも取得済み ID を返す
        pass
    return parser.post_ids


class _PostListParser(HTMLParser):
    """div.post 配下の a.link-block[href^=/posts/] のみ収集する。"""

    def __init__(self) -> None:
        super().__init__()
        self.post_ids: list[str] = []
        self._seen: set[str] = set()
        self._post_depth = 0
        self._div_opened_post: list[bool] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        mapping = {k.lower(): (v or "") for k, v in attrs if k}
        classes = set(mapping.get("class", "").split())
        if tag.lower() == "div":
            opened = "post" in classes
            if opened:
                self._post_depth += 1
            self._div_opened_post.append(opened)
        if self._post_depth <= 0:
            return
        if tag.lower() != "a" or "link-block" not in classes:
            return
        href = mapping.get("href", "")
        match = re.match(r"^/posts/(\d+)(?:[?#]|$)", href)
        if not match:
            return
        post_id = match.group(1)
        if post_id not in self._seen:
            self._seen.add(post_id)
            self.post_ids.append(post_id)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() != "div" or not self._div_opened_post:
            return
        if self._div_opened_post.pop():
            self._post_depth = max(0, self._post_depth - 1)
