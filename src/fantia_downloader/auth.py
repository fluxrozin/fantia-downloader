"""セッション認証情報の解決。"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from fantia_downloader.browser_cookies import load_session_id_from_browser
from fantia_downloader.util import load_session_id_from_file, parse_session_id

logger = logging.getLogger(__name__)

APP_DIR_NAME = "fantia-downloader"
COOKIES_FILENAME = "cookies.txt"
ENV_COOKIES_FILE = "FANTIA_COOKIES_FILE"
ENV_SESSION_ID = "FANTIA_SESSION_ID"


def default_config_dir() -> Path:
    """OS ごとの設定ディレクトリを返す。"""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        if base:
            return Path(base) / APP_DIR_NAME
        return Path.home() / "AppData" / "Roaming" / APP_DIR_NAME

    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / APP_DIR_NAME
    return Path.home() / ".config" / APP_DIR_NAME


def default_cookies_path() -> Path:
    """デフォルトの cookies.txt パスを返す。"""
    return default_config_dir() / COOKIES_FILENAME


def load_session_id_from_stdin() -> str:
    """標準入力から cookies / session を読む。"""
    text = sys.stdin.read()
    if not text.strip():
        raise ValueError("標準入力が空である")
    # 一時的にファイル相当のパースを行うため、プレーン値／Cookie ヘッダを試す
    try:
        return parse_session_id(text.strip().splitlines()[0])
    except ValueError:
        pass

    # Netscape 風の複数行も許容する
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7 and parts[5] == "_session_id" and "fantia.jp" in parts[0]:
            if parts[6]:
                return parts[6]
        if line.startswith("_session_id="):
            return parse_session_id(line)
        if "=" not in line and "\t" not in line:
            return parse_session_id(line)
    raise ValueError("標準入力から _session_id を抽出できなかった")


def resolve_session_id(
    *,
    cookies_file: Path | None = None,
    cookies_from_browser: str | None = None,
    cookie: str | None = None,
    config_cookies_file: Path | None = None,
) -> tuple[str, str]:
    """セッション ID と採用したソース名を返す。

    優先順位:
    1. --cookies-from-browser / --cookies-file（`-` は標準入力）
       ※ 同時指定は CLI 側で拒否する
    2. 環境変数 FANTIA_COOKIES_FILE
    3. 設定ファイルの cookies_file
    4. デフォルトパス（APPDATA / XDG）の cookies.txt
    5. 環境変数 FANTIA_SESSION_ID
    6. -c/--cookie（非推奨）
    """
    if cookies_from_browser is not None:
        try:
            session_id = load_session_id_from_browser(cookies_from_browser)
        except (ValueError, RuntimeError) as exc:
            raise SystemExit(str(exc)) from exc
        return session_id, f"--cookies-from-browser ({cookies_from_browser})"

    if cookies_file is not None:
        if str(cookies_file) == "-":
            session_id = load_session_id_from_stdin()
            return session_id, "stdin"
        path = cookies_file.expanduser()
        session_id = load_session_id_from_file(path)
        return session_id, f"--cookies-file ({path})"

    env_cookies = os.environ.get(ENV_COOKIES_FILE, "").strip()
    if env_cookies:
        path = Path(env_cookies).expanduser()
        session_id = load_session_id_from_file(path)
        return session_id, f"{ENV_COOKIES_FILE} ({path})"

    if config_cookies_file is not None:
        path = config_cookies_file.expanduser()
        session_id = load_session_id_from_file(path)
        return session_id, f"config ({path})"

    default_path = default_cookies_path()
    if default_path.is_file():
        session_id = load_session_id_from_file(default_path)
        return session_id, f"default ({default_path})"

    env_session = os.environ.get(ENV_SESSION_ID, "").strip()
    if env_session:
        session_id = parse_session_id(env_session)
        return session_id, ENV_SESSION_ID

    if cookie:
        logger.warning(
            "-c/--cookie は非推奨である。--cookies-file または "
            "デフォルトパス %s の使用を推奨する。",
            default_path,
        )
        session_id = parse_session_id(cookie)
        return session_id, "-c/--cookie (deprecated)"

    raise SystemExit(
        "認証情報が必要である。次のいずれかを用意すること:\n"
        f"  --cookies-from-browser BROWSER[:PROFILE]\n"
        f"  --cookies-file PATH\n"
        f"  環境変数 {ENV_COOKIES_FILE}\n"
        f"  設定ファイルの cookies_file（{default_config_dir() / 'config.toml'}）\n"
        f"  デフォルトファイル {default_path}\n"
        f"  環境変数 {ENV_SESSION_ID}"
    )
