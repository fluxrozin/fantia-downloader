"""セッション認証情報の解決と cookies ファイルへの保存。"""

from __future__ import annotations

import logging
import os
import secrets
import stat
import subprocess
import sys
from pathlib import Path

from fantia_downloader.browser_cookies import load_session_id_from_browser
from fantia_downloader.errors import AuthenticationError
from fantia_downloader.util import (
    is_fantia_cookie_domain,
    load_session_id_from_file,
    load_session_id_from_netscape_text,
    parse_session_id,
)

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


def cookies_output_path(config_cookies_file: Path | None = None) -> Path:
    """`--save-cookies` の保存先を返す。

    次回、ブラウザ指定なしで解決するファイルと同じ順にする。
    """
    env_cookies = os.environ.get(ENV_COOKIES_FILE, "").strip()
    if env_cookies:
        return Path(env_cookies).expanduser()
    if config_cookies_file is not None:
        return config_cookies_file.expanduser()
    return default_cookies_path()


def save_session_id(path: Path, session_id: str) -> bool:
    """`_session_id` を1行で保存する。

    既存ファイルなら上書きして True を返す。新規なら False。
    保存先は現在のユーザーだけが読み書きできる権限にする。
    """
    text = session_id.strip()
    if not text or any(ch in text for ch in "\r\n"):
        raise ValueError("保存する _session_id が不正である")

    if path.is_symlink():
        raise OSError(f"cookies の保存先がシンボリックリンクである: {path}")
    if path.exists() and not path.is_file():
        raise OSError(f"cookies の保存先がファイルではない: {path}")

    _warn_if_under_cwd(path)
    existed = path.is_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        fd = os.open(tmp, flags, stat.S_IRUSR | stat.S_IWUSR)
        try:
            os.write(fd, (text + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        _restrict_file_permissions(tmp)
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    _restrict_file_permissions(path)
    return existed


def _warn_if_under_cwd(path: Path) -> None:
    try:
        path.resolve().relative_to(Path.cwd().resolve())
    except ValueError:
        return
    logger.warning(
        "cookies の保存先がカレントディレクトリ配下である: %s。"
        "git や共有フォルダに置かないこと。",
        path,
    )


def _restrict_file_permissions(path: Path) -> None:
    """現在のユーザーだけが読み書きできる権限にする。"""
    if sys.platform == "win32":
        _restrict_windows_acl(path)
        return
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


def _restrict_windows_acl(path: Path) -> None:
    account = _current_windows_account()
    result = _run_hidden(
        [
            "icacls",
            str(path),
            "/inheritance:r",
            "/grant:r",
            f"{account}:(R,W)",
        ]
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise OSError(f"cookies のアクセス権を制限できなかった: {detail}")


def _current_windows_account() -> str:
    result = _run_hidden(["whoami"])
    account = (result.stdout or "").strip()
    if result.returncode != 0 or "\\" not in account:
        detail = (result.stderr or result.stdout or "").strip()
        raise OSError(f"現在のユーザーを取得できなかった: {detail}")
    return account


def _run_hidden(args: list[str]) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, object] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        check=False,
        **kwargs,
    )


def load_session_id_from_stdin() -> str:
    """標準入力から cookies / session を読む。"""
    text = sys.stdin.read()
    if not text.strip():
        raise ValueError("標準入力が空である")

    # Netscape 形式を先に試す（ヘッダ行をセッション値と誤認しない）
    try:
        return load_session_id_from_netscape_text(text, label="stdin")
    except ValueError:
        pass

    non_comment_lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    for line in non_comment_lines:
        if line.startswith("_session_id="):
            return parse_session_id(line)
        parts = line.split("\t")
        if len(parts) >= 7 and parts[5] == "_session_id" and is_fantia_cookie_domain(parts[0]):
            if parts[6]:
                return parts[6]

    # 非コメント行が1行だけで Cookie ヘッダ／プレーン値なら採用する
    if len(non_comment_lines) == 1:
        return parse_session_id(non_comment_lines[0])

    for line in non_comment_lines:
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
            raise AuthenticationError(str(exc)) from exc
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

    raise AuthenticationError(
        "認証情報が必要である。次のいずれかを用意すること:\n"
        f"  --cookies-from-browser BROWSER[:PROFILE]\n"
        f"  --cookies-file PATH\n"
        f"  環境変数 {ENV_COOKIES_FILE}\n"
        f"  設定ファイルの cookies_file（{default_config_dir() / 'config.toml'}）\n"
        f"  デフォルトファイル {default_path}\n"
        f"  環境変数 {ENV_SESSION_ID}"
    )
