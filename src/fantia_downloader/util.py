"""共通ユーティリティ。"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlparse

_INVALID_FS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE = re.compile(r"\s+")


def sanitize_filename(name: str, max_length: int = 120) -> str:
    """ファイルシステムで安全な名前に変換する。"""
    cleaned = _INVALID_FS_CHARS.sub("_", name.strip())
    cleaned = _WHITESPACE.sub(" ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "untitled"
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")
    return cleaned


def extension_from_url(url: str, default: str = ".jpg") -> str:
    """URL から拡張子を推定する。"""
    path = unquote(urlparse(url).path)
    suffix = Path(path).suffix.lower()
    if suffix and len(suffix) <= 8:
        return suffix
    return default


def parse_session_id(value: str) -> str:
    """Cookie 文字列または単体値から _session_id を取り出す。"""
    text = value.strip()
    if not text:
        raise ValueError("_session_id が空である")

    if "_session_id=" in text:
        for part in text.split(";"):
            part = part.strip()
            if part.startswith("_session_id="):
                session_id = part.removeprefix("_session_id=").strip()
                if session_id:
                    return session_id
        raise ValueError("Cookie 文字列から _session_id を抽出できなかった")

    return text


def load_session_id_from_file(path: Path) -> str:
    """cookies.txt / 単純テキストから _session_id を読む。

    対応形式:
    - Netscape cookies.txt
    - `_session_id=...` を含む1行以上のテキスト
    - `_session_id` 値のみの1行
    """
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"{path} が空である")

    # Netscape 形式を優先して試す
    try:
        return load_session_id_from_netscape(path)
    except ValueError:
        pass

    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("_session_id="):
            return parse_session_id(line)
        if "=" not in line and "\t" not in line:
            return parse_session_id(line)

    raise ValueError(f"{path} から _session_id を抽出できなかった")


def load_session_id_from_netscape(path: Path) -> str:
    """Netscape cookies.txt から fantia.jp の _session_id を読む。"""
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _flag, _path, _secure, _expires, name, value = parts[:7]
        if name == "_session_id" and "fantia.jp" in domain:
            if value:
                return value
    raise ValueError(f"{path} に fantia.jp の _session_id が見つからなかった")
