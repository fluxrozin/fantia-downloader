"""データモデル。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class VisibilityKind(StrEnum):
    """visible_status の分類。"""

    VISIBLE = "visible"
    LOCKED = "locked"
    UNKNOWN = "unknown"


# 権限不足・未購入などとして扱う既知ステータス
KNOWN_LOCKED_STATUSES = frozenset(
    {
        "uncatchable",
        "invisible",
        "locked",
        "members_only",
        "plan_only",
    }
)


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
    """スキップした post_content。"""

    content_id: str
    status: str
    kind: VisibilityKind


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

    @property
    def locked_count(self) -> int:
        return sum(1 for s in self.skipped_contents if s.kind == VisibilityKind.LOCKED)

    @property
    def unknown_visibility_count(self) -> int:
        return sum(1 for s in self.skipped_contents if s.kind == VisibilityKind.UNKNOWN)
