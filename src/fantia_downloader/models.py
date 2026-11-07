"""データモデル。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class VisibilityKind(StrEnum):
    """visible_status の分類。"""

    VISIBLE = "visible"
    LOCKED = "locked"
    EXPIRED = "expired"
    UNKNOWN = "unknown"


# 権限不足・未購入などとして扱う既知ステータス
KNOWN_LOCKED_STATUSES = frozenset(
    {
        "uncatchable",
        "catchable",
        "invisible",
        "locked",
        "members_only",
        "plan_only",
    }
)

# 閲覧期限切れ。権限不足とは別に数える
KNOWN_EXPIRED_STATUSES = frozenset({"expired"})


@dataclass(frozen=True, slots=True)
class MediaFile:
    """ダウンロード対象の1ファイル。"""

    file_id: str
    url: str
    content_id: str
    content_category: str
    filename_hint: str = ""


@dataclass(frozen=True, slots=True)
class SkippedContent:
    """スキップした post_content。

    category / title / text は contents 側の復元に使う。
    metadata.json の skipped_contents には content_id / status / kind だけを書く。
    """

    content_id: str
    status: str
    kind: VisibilityKind
    category: str = ""
    title: str = ""
    text: str = ""


@dataclass(slots=True)
class PostContent:
    """投稿内の 1 コンテンツ。ファイルは media にぶら下がる。"""

    content_id: str
    category: str
    title: str
    visible_status: str
    kind: VisibilityKind
    text: str = ""
    media: list[MediaFile] = field(default_factory=list)


@dataclass(slots=True)
class PostInfo:
    """投稿メタデータと抽出済みメディア。"""

    post_id: str
    title: str
    posted_at: str
    fanclub_id: str
    fanclub_name: str
    media: list[MediaFile] = field(default_factory=list)
    skipped_contents: list[SkippedContent] = field(default_factory=list)
    contents: list[PostContent] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    likes_count: int | None = None

    @property
    def locked_count(self) -> int:
        return sum(1 for s in self.skipped_contents if s.kind == VisibilityKind.LOCKED)

    @property
    def expired_count(self) -> int:
        return sum(1 for s in self.skipped_contents if s.kind == VisibilityKind.EXPIRED)

    @property
    def unknown_visibility_count(self) -> int:
        return sum(1 for s in self.skipped_contents if s.kind == VisibilityKind.UNKNOWN)
