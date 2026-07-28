"""Fantia URL / ターゲットの解釈。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class TargetKind(StrEnum):
    FANCLUB = "fanclub"
    POST = "post"


@dataclass(frozen=True, slots=True)
class DownloadTarget:
    kind: TargetKind
    id: str
    source: str


_FANCLUB_RE = re.compile(
    r"(?:https?://)?(?:www\.)?fantia\.jp/fanclubs/(\d+)(?:/posts)?/?(?:[?#].*)?$",
    re.IGNORECASE,
)
_POST_RE = re.compile(
    r"(?:https?://)?(?:www\.)?fantia\.jp/posts/(\d+)/?(?:[?#].*)?$",
    re.IGNORECASE,
)
_ID_RE = re.compile(r"^\d+$")


def parse_target(text: str) -> DownloadTarget:
    """URL または ID 風文字列を DownloadTarget に変換する。

    対応例:
    - https://fantia.jp/fanclubs/12345
    - https://fantia.jp/fanclubs/12345/posts
    - https://fantia.jp/posts/67890
    - fantia.jp/posts/67890
    """
    raw = text.strip()
    if not raw:
        raise ValueError("ターゲットが空である")

    match = _FANCLUB_RE.fullmatch(raw)
    if match:
        return DownloadTarget(TargetKind.FANCLUB, match.group(1), raw)

    match = _POST_RE.fullmatch(raw)
    if match:
        return DownloadTarget(TargetKind.POST, match.group(1), raw)

    raise ValueError(
        f"未対応のターゲットである: {text!r}\n"
        "次の形式を使うこと:\n"
        "  https://fantia.jp/fanclubs/<id>\n"
        "  https://fantia.jp/fanclubs/<id>/posts\n"
        "  https://fantia.jp/posts/<id>\n"
        "  fanclub <id>\n"
        "  post <id>"
    )


def parse_cli_targets(tokens: list[str]) -> list[DownloadTarget]:
    """CLI 位置引数をターゲット列に変換する。

    - URL を1つ以上
    - 互換: fanclub <id> / post <id>
    """
    if not tokens:
        raise ValueError("ターゲットを指定すること")

    head = tokens[0].lower()
    if head in {"fanclub", "post"}:
        if len(tokens) != 2:
            raise ValueError(
                f"{head} サブコマンドには ID を1つ指定すること: {head} <id>"
            )
        target_id = tokens[1].strip()
        if not _ID_RE.fullmatch(target_id):
            raise ValueError(f"{head} の ID は数字である必要がある: {tokens[1]!r}")
        kind = TargetKind.FANCLUB if head == "fanclub" else TargetKind.POST
        return [DownloadTarget(kind, target_id, f"{head} {target_id}")]

    return [parse_target(token) for token in tokens]
