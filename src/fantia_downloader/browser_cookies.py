"""ブラウザから fantia.jp の _session_id を取得する。"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from fantia_downloader.util import is_fantia_cookie_domain

logger = logging.getLogger(__name__)

# CLI 名 -> rookiepy 関数名
_BROWSER_FUNCS: dict[str, str] = {
    "chrome": "chrome",
    "chromium": "chromium",
    "edge": "edge",
    "brave": "brave",
    "firefox": "firefox",
    "opera": "opera",
    "opera_gx": "opera_gx",
    "opera-gx": "opera_gx",
    "vivaldi": "vivaldi",
    "librewolf": "librewolf",
    "arc": "arc",
}

_CHROMIUM_PROFILE_BROWSERS = frozenset(
    {
        "chrome",
        "chromium",
        "edge",
        "brave",
        "opera",
        "opera_gx",
        "vivaldi",
        "arc",
    }
)

_FANTIA_DOMAINS = ["fantia.jp"]


def supported_browsers() -> list[str]:
    """ヘルプ表示用のブラウザ名一覧を返す。"""
    return [
        "chrome",
        "chromium",
        "edge",
        "brave",
        "firefox",
        "opera",
        "opera-gx",
        "vivaldi",
        "librewolf",
        "arc",
    ]


def parse_browser_spec(spec: str) -> tuple[str, str | None]:
    """BROWSER[:PROFILE] を分解する。"""
    text = spec.strip()
    if not text:
        raise ValueError("ブラウザ指定が空である")
    if ":" in text:
        browser, profile = text.split(":", 1)
        browser = browser.strip().lower()
        profile = validate_profile_name(profile.strip())
        if not browser:
            raise ValueError(f"ブラウザ名が不正である: {spec!r}")
        return browser, profile
    return text.lower(), None


def validate_profile_name(profile: str) -> str:
    """プロファイル名のパストラバーサルを拒否する。"""
    text = profile.strip()
    if not text:
        raise ValueError("プロファイル名が空である")
    if text in {".", ".."}:
        raise ValueError(f"プロファイル名が不正である: {profile!r}")
    if "/" in text or "\\" in text or ".." in text:
        raise ValueError(
            f"プロファイル名にパス区切りや '..' は使えない: {profile!r}"
        )
    if Path(text).is_absolute():
        raise ValueError(f"プロファイル名に絶対パスは使えない: {profile!r}")
    return text


def load_session_id_from_browser(spec: str) -> str:
    """ログイン済みブラウザから fantia.jp の _session_id を返す。"""
    browser, profile = parse_browser_spec(spec)
    if browser not in _BROWSER_FUNCS:
        supported = ", ".join(supported_browsers())
        raise ValueError(
            f"未対応のブラウザである: {browser!r}。"
            f" 対応: {supported}"
        )
    if profile is not None and browser not in _CHROMIUM_PROFILE_BROWSERS:
        raise ValueError(
            f"プロファイル指定は Chromium 系のみ対応である"
            f"（指定: {browser}:{profile}）。"
            " firefox などはプロファイル無しで指定すること。"
        )

    try:
        import rookiepy
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "rookiepy がインストールされていない。"
            " `uv sync --extra browser` でブラウザ連携を入れること。"
            " または --cookies-file / firefox を使うこと。"
        ) from exc

    try:
        cookies = _extract_cookies_rookie(rookiepy, browser, profile)
    except ValueError:
        raise
    except Exception as exc:
        raise RuntimeError(_format_extract_error(browser, profile, exc)) from exc

    return _session_id_from_cookies(cookies, spec)


def _session_id_from_cookies(cookies: list[dict], spec: str) -> str:
    for cookie in cookies:
        if cookie.get("name") != "_session_id":
            continue
        value = (cookie.get("value") or "").strip()
        if not value:
            continue
        domain = cookie.get("domain") or ""
        if domain and not is_fantia_cookie_domain(str(domain)):
            continue
        logger.debug(
            "ブラウザ %s から _session_id を取得した (domain=%s)",
            spec,
            domain,
        )
        return value

    raise ValueError(
        f"ブラウザ {spec!r} に fantia.jp の _session_id が見つからない。"
        " Fantia にログイン済みか確認し、必要ならブラウザを終了して再試行すること。"
        " または --cookies-file で cookies.txt を渡すこと。"
    )


def _extract_cookies_rookie(
    rookiepy: object, browser: str, profile: str | None
) -> list[dict]:
    func_name = _BROWSER_FUNCS[browser]
    if profile is None:
        fn = getattr(rookiepy, func_name)
        return list(fn(_FANTIA_DOMAINS))

    if browser not in _CHROMIUM_PROFILE_BROWSERS:
        raise ValueError(
            f"プロファイル指定は Chromium 系のみ対応である"
            f"（指定: {browser}:{profile}）。"
            " firefox などはプロファイル無しで指定すること。"
        )

    user_data = _chromium_user_data_dir(browser)
    key_path = user_data / "Local State"
    db_path = _chromium_cookies_db(user_data, profile)
    if not key_path.is_file():
        raise ValueError(f"Local State が見つからない: {key_path}")
    if not db_path.is_file():
        raise ValueError(
            f"Cookie DB が見つからない: {db_path}。"
            f" プロファイル名を確認すること（例: Default, Profile 1）。"
        )

    chromium_based = getattr(rookiepy, "chromium_based")
    return list(chromium_based(str(key_path), str(db_path), _FANTIA_DOMAINS))


def _chromium_user_data_dir(browser: str) -> Path:
    """OS ごとの Chromium User Data ディレクトリを返す。"""
    home = Path.home()
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
        mapping = {
            "chrome": local / "Google" / "Chrome" / "User Data",
            "chromium": local / "Chromium" / "User Data",
            "edge": local / "Microsoft" / "Edge" / "User Data",
            "brave": local / "BraveSoftware" / "Brave-Browser" / "User Data",
            "opera": local / "Opera Software" / "Opera Stable",
            "opera_gx": local / "Opera Software" / "Opera GX Stable",
            "vivaldi": local / "Vivaldi" / "User Data",
            "arc": local / "Packages" / "TheBrowserCompany.Arc_ttt1ap7aakyb4"
            / "LocalCache"
            / "Local"
            / "Arc"
            / "User Data",
        }
    elif sys.platform == "darwin":
        support = home / "Library" / "Application Support"
        mapping = {
            "chrome": support / "Google" / "Chrome",
            "chromium": support / "Chromium",
            "edge": support / "Microsoft Edge",
            "brave": support / "BraveSoftware" / "Brave-Browser",
            "opera": support / "com.operasoftware.Opera",
            "opera_gx": support / "com.operasoftware.OperaGX",
            "vivaldi": support / "Vivaldi",
            "arc": support / "Arc" / "User Data",
        }
    else:
        config = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
        mapping = {
            "chrome": config / "google-chrome",
            "chromium": config / "chromium",
            "edge": config / "microsoft-edge",
            "brave": config / "BraveSoftware" / "Brave-Browser",
            "opera": config / "opera",
            "opera_gx": config / "opera-gx",
            "vivaldi": config / "vivaldi",
            "arc": config / "Arc" / "User Data",
        }

    path = mapping.get(browser)
    if path is None:
        raise ValueError(f"プロファイルパス未対応のブラウザである: {browser}")
    return path


def _chromium_cookies_db(user_data: Path, profile: str) -> Path:
    profile_dir = user_data / profile
    network = profile_dir / "Network" / "Cookies"
    if network.is_file():
        return network
    legacy = profile_dir / "Cookies"
    if legacy.is_file():
        return legacy
    return network


def _format_extract_error(browser: str, profile: str | None, exc: Exception) -> str:
    label = f"{browser}:{profile}" if profile else browser
    msg = str(exc).lower()
    appbound = any(
        n in msg
        for n in (
            "appbound",
            "app-bound",
            "app bound",
            "running as admin",
            "decrypt",
            "dpapi",
        )
    )
    base = (
        f"ブラウザ {label!r} から Cookie を取得できなかった ({exc})。"
        " Chrome / Edge 系では対象ブラウザを完全終了して再試行すること。"
    )
    if appbound:
        return (
            base
            + " App-Bound 暗号化のため Chrome / Edge からの直接取得はできない。"
            " firefox または --cookies-file を使うこと。"
        )
    return base + " それでも失敗する場合は firefox または --cookies-file を使うこと。"
