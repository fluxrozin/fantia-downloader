"""アプリケーション設定（TOML）。"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]

from fantia_downloader.auth import default_config_dir
from fantia_downloader.crawler import DEFAULT_MAX_PAGES

logger = logging.getLogger(__name__)

CONFIG_FILENAME = "config.toml"


@dataclass(slots=True)
class AppConfig:
    """ファイルから読み込む実行設定。"""

    cookies_file: Path | None = None
    output: Path | None = None
    database: Path | None = None
    concurrency: int | None = None
    interval: float | None = None
    max_pages: int | None = None
    include_thumb: bool | None = None
    save_metadata: bool | None = None
    hash_max_bytes: int | None = None
    sqlite_journal_mode: str | None = None
    source: str | None = None


def default_config_path() -> Path:
    """デフォルトの config.toml パスを返す。"""
    return default_config_dir() / CONFIG_FILENAME


def load_config(path: Path | None = None) -> AppConfig:
    """TOML 設定を読む。ファイルが無ければ空の AppConfig を返す。"""
    config_path = (path or default_config_path()).expanduser()
    if not config_path.is_file():
        return AppConfig()

    raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"設定ファイルの形式が不正である: {config_path}")

    base_dir = config_path.parent
    cfg = AppConfig(source=str(config_path))

    if "cookies_file" in raw:
        cfg.cookies_file = _resolve_path(
            _as_path_string(raw["cookies_file"], "cookies_file"), base_dir
        )

    if "output" in raw:
        cfg.output = _resolve_path(_as_path_string(raw["output"], "output"), base_dir)

    if "database" in raw:
        cfg.database = _resolve_path(
            _as_path_string(raw["database"], "database"), base_dir
        )

    if "concurrency" in raw:
        cfg.concurrency = _as_int(raw["concurrency"], "concurrency")
        if cfg.concurrency < 1:
            raise ValueError("concurrency は 1 以上である")

    if "interval" in raw:
        cfg.interval = _as_number(raw["interval"], "interval")
        if cfg.interval < 0:
            raise ValueError("interval は 0 以上である")

    if "max_pages" in raw:
        cfg.max_pages = _as_int(raw["max_pages"], "max_pages")
        if cfg.max_pages < 1:
            raise ValueError("max_pages は 1 以上である")

    if "include_thumb" in raw:
        cfg.include_thumb = _as_bool(raw["include_thumb"], "include_thumb")

    if "save_metadata" in raw:
        cfg.save_metadata = _as_bool(raw["save_metadata"], "save_metadata")

    if "hash_max_bytes" in raw:
        cfg.hash_max_bytes = _as_int(raw["hash_max_bytes"], "hash_max_bytes")
        if cfg.hash_max_bytes < 1:
            raise ValueError("hash_max_bytes は 1 以上である")

    if "sqlite_journal_mode" in raw:
        mode = _as_path_string(raw["sqlite_journal_mode"], "sqlite_journal_mode").lower()
        if mode not in {"wal", "delete"}:
            raise ValueError("sqlite_journal_mode は wal または delete である")
        cfg.sqlite_journal_mode = mode

    logger.info("設定ファイルを読み込んだ: %s", config_path)
    return cfg


def _as_bool(value: object, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    raise ValueError(f"{field_name} は真偽値であること（got {type(value).__name__}）")


def _as_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} は整数であること（got {type(value).__name__}）")
    return value


def _as_number(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} は数値であること（got {type(value).__name__}）")
    return float(value)


def _as_path_string(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} は文字列であること（got {type(value).__name__}）")
    return value


def example_config_text() -> str:
    """サンプル config.toml の本文を返す。"""
    return f"""\
# fantia-downloader 設定ファイル
# 秘密情報（_session_id 本体）は書かないこと。cookies ファイルのパスのみを指定する。

# cookies.txt へのパス（相対パスはこのファイルと同じディレクトリ基準）
cookies_file = "cookies.txt"

# ダウンロード先（NAS/UNC 可）
# Windows の UNC はスラッシュ推奨（二重引用符内の \\f は制御文字になる）:
#   output = "//192.168.1.10/evs/fantia-download"
# またはリテラル文字列（単引用符。バックスラッシュをそのまま書ける）:
#   output = '\\\\192.168.1.10\\evs\\fantia-download'
output = "downloads"

# SQLite 索引のパス（未設定なら output/fantia-archive.sqlite）
# NAS にメディアを置く場合はローカルパスを推奨:
# database = "C:/Users/name/AppData/Local/fantia-downloader/archive.sqlite"

# NAS 上に DB を置く場合は delete を推奨（WAL は SMB と相性が悪い）
# sqlite_journal_mode = "delete"

# メディア同時ダウンロード数
concurrency = 2

# リクエスト間隔（秒）
interval = 0.5

# ファンクラブ一覧の最大ページ数
max_pages = {DEFAULT_MAX_PAGES}

# 投稿サムネイルも保存する
include_thumb = false

# metadata.json を保存する
save_metadata = true

# このバイト数を超えるファイルはダウンロード時 sha256 を省略する（未設定なら全件）
# hash_max_bytes = 104857600
"""


def write_example_config(path: Path | None = None, *, force: bool = False) -> Path:
    """サンプル config.toml を書き出す。"""
    config_path = (path or default_config_path()).expanduser()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    if config_path.exists() and not force:
        raise FileExistsError(f"既に存在する: {config_path}")
    config_path.write_text(example_config_text(), encoding="utf-8")
    return config_path


def _resolve_path(value: str, base_dir: Path) -> Path:
    _reject_control_chars(value)
    if sys.platform == "win32" and value.startswith("//"):
        normalized = value.replace("/", "\\")
    else:
        normalized = value
    path = Path(normalized).expanduser()
    if not path.is_absolute():
        path = (base_dir / path).resolve()
    return path


def _reject_control_chars(value: str) -> None:
    """TOML の \\f 等で壊れたパスを早い段階で検出する。"""
    for index, ch in enumerate(value):
        if ord(ch) < 32:
            hint = ""
            if ch == "\x0c":
                hint = (
                    " （'\\f' がフォームフィードに解釈されている。"
                    "\\fantia のようなパスでは二重引用符を避け、"
                    "'//server/share/path' または "
                    "'\\\\\\\\server\\\\share\\\\path' のリテラル文字列を使うこと）"
                )
            raise ValueError(
                f"パスに制御文字が含まれる (index={index}, code=0x{ord(ch):02x}): "
                f"{value!r}{hint}"
            )
