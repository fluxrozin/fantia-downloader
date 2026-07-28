"""共通ユーティリティ。"""

from __future__ import annotations

import errno
import hashlib
import ipaddress
import re
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

from fantia_downloader.errors import PermanentDownloadError, StructureError

_FATAL_IO_ERRNOS = {
    errno.ENOSPC,
    errno.EDQUOT,
    errno.EROFS,
    errno.EACCES,
}
_FATAL_WINERRORS = {
    5,  # Access denied
    19,  # Write protected
    112,  # Disk full
}
_INVALID_FS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE = re.compile(r"\s+")
_SAFE_ID_RE = re.compile(r"^(?:[0-9]+|thumb|post-body|unknown|download)$", re.IGNORECASE)
_NUMERIC_ID_RE = re.compile(r"^[0-9]+$")
_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
MAX_FILENAME_COMPONENT = 240


def sanitize_filename(name: str, max_length: int = 120) -> str:
    """ファイルシステムで安全な名前に変換する。"""
    cleaned = unicodedata.normalize("NFC", name.strip())
    cleaned = _INVALID_FS_CHARS.sub("_", cleaned)
    cleaned = _WHITESPACE.sub(" ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "untitled"
    stem = Path(cleaned).stem.upper()
    if stem in _WINDOWS_RESERVED or cleaned.upper() in _WINDOWS_RESERVED:
        cleaned = f"_{cleaned}"
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")
    return cleaned


def sanitize_media_id(value: str, *, field_name: str = "id") -> str:
    """API 由来の ID をファイル名用に検証・正規化する。"""
    text = value.strip()
    if not text:
        raise ValueError(f"{field_name} が空である")
    if _SAFE_ID_RE.fullmatch(text):
        lowered = text.lower()
        if lowered in {"thumb", "post-body", "unknown", "download"}:
            return lowered
        return text
    cleaned = sanitize_filename(text, max_length=80)
    if not cleaned or cleaned in {".", ".."} or Path(cleaned).name != cleaned:
        raise ValueError(f"不正な {field_name} である: {value!r}")
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(f"不正な {field_name} である: {value!r}")
    return cleaned


def require_numeric_id(value: object, field_name: str) -> str:
    """ファンクラブ／投稿 ID を数字のみに限定する。"""
    text = str(value).strip()
    if not _NUMERIC_ID_RE.fullmatch(text):
        raise StructureError(f"{field_name} が数字ではない: {value!r}")
    return text


def is_fantia_cookie_domain(domain: str) -> bool:
    """Netscape / ブラウザ Cookie の domain が fantia.jp 系か判定する。"""
    normalized = domain.lstrip(".").lower()
    return normalized == "fantia.jp" or normalized.endswith(".fantia.jp")


def extension_from_url(url: str, default: str = ".jpg") -> str:
    """URL から拡張子を推定する。"""
    path = unquote(urlsplit(url).path)
    suffix = Path(path).suffix.lower()
    if suffix and len(suffix) <= 8:
        return suffix
    return default


def redact_url(url: str) -> str:
    """ログ／メタデータ用にクエリを除いた URL を返す。"""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def shorten_filename(filename: str, *, content_id: str, file_id: str, ext: str) -> str:
    """結合後のファイル名が長すぎる場合に短縮する。"""
    if len(filename) <= MAX_FILENAME_COMPONENT:
        return filename
    digest = hashlib.sha256(filename.encode("utf-8")).hexdigest()[:10]
    parts = [content_id]
    if file_id and file_id != content_id:
        parts.append(file_id)
    parts.append(digest)
    return "_".join(parts) + ext


def is_disallowed_host(hostname: str) -> bool:
    """loopback / private / link-local ホストを拒否する。"""
    host = hostname.lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"}:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def is_fantia_media_host(hostname: str) -> bool:
    """メディア取得を許可するホストか判定する。"""
    host = hostname.lower().rstrip(".")
    return host == "fantia.jp" or host.endswith(".fantia.jp")


def validate_download_url(url: str) -> None:
    """ダウンロード／最終リダイレクト URL を検証する。"""
    parsed = urlsplit(url)
    if parsed.scheme != "https":
        raise PermanentDownloadError(f"HTTPS以外のURLを拒否した: {redact_url(url)}")
    host = (parsed.hostname or "").lower()
    if not host:
        raise PermanentDownloadError("ホスト名のないURLを拒否した")
    if is_disallowed_host(host):
        raise PermanentDownloadError(f"内部向けホストを拒否した: {host}")
    if not is_fantia_media_host(host):
        raise PermanentDownloadError(f"許可外ホストを拒否した: {host}")


def ensure_within_root(root: Path, target: Path) -> Path:
    """target が root 配下であることを検証し、解決済みパスを返す。"""
    root_resolved = root.resolve()
    cursor: Path | None = target
    seen: set[Path] = set()
    while cursor is not None and cursor not in seen:
        seen.add(cursor)
        if cursor.is_symlink():
            raise StructureError(f"シンボリックリンクを拒否した: {cursor}")
        if cursor.resolve() == root_resolved:
            break
        parent = cursor.parent
        if parent == cursor:
            break
        cursor = parent

    target_resolved = target.resolve(strict=False)
    try:
        target_resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise StructureError(
            f"出力ルート外のパスを拒否した: {target_resolved}"
        ) from exc
    return target_resolved


def is_fatal_io_error(exc: OSError) -> bool:
    """ディスクフル等、バッチ全体を止めるべき I/O 障害か判定する。"""
    if exc.errno in _FATAL_IO_ERRNOS:
        return True
    winerror = getattr(exc, "winerror", None)
    return winerror in _FATAL_WINERRORS


def looks_like_html_or_json(chunk: bytes) -> bool:
    """Content-Type 欠落時の偽 HTML/JSON 応答を粗く検出する。"""
    head = chunk.lstrip()[:256].lower()
    return (
        head.startswith(b"<!doctype html")
        or head.startswith(b"<html")
        or head.startswith(b"{")
        or head.startswith(b"[")
    )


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
    """cookies.txt / 単純テキストから _session_id を読む。"""
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"{path} が空である")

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
    return load_session_id_from_netscape_text(
        path.read_text(encoding="utf-8"), label=str(path)
    )


def load_session_id_from_netscape_text(text: str, *, label: str = "cookies") -> str:
    """Netscape cookies.txt 本文から fantia.jp の _session_id を読む。"""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _flag, _path, _secure, _expires, name, value = parts[:7]
        if name == "_session_id" and is_fantia_cookie_domain(domain):
            if value:
                return value
    raise ValueError(f"{label} に fantia.jp の _session_id が見つからなかった")
