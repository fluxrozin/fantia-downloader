"""ブラウザから fantia.jp の _session_id を取得する。"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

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
_FANTIA_URL = "https://fantia.jp/"

# プロファイルコピー時に省略する重いディレクトリ
_COPY_SKIP_DIRS = frozenset(
    {
        "Cache",
        "Code Cache",
        "GPUCache",
        "GrShaderCache",
        "ShaderCache",
        "GraphiteDawnCache",
        "DawnGraphiteCache",
        "DawnWebGPUCache",
        "Service Worker",
        "Blob",
        "File System",
    }
)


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
        profile = profile.strip()
        if not browser:
            raise ValueError(f"ブラウザ名が不正である: {spec!r}")
        if not profile:
            raise ValueError(f"プロファイル名が空である: {spec!r}")
        return browser, profile
    return text.lower(), None


def load_session_id_from_browser(spec: str) -> str:
    """ログイン済みブラウザから fantia.jp の _session_id を返す。"""
    try:
        import rookiepy
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "rookiepy がインストールされていない。"
            " `uv sync` で依存関係を入れ直すこと。"
        ) from exc

    browser, profile = parse_browser_spec(spec)
    if browser not in _BROWSER_FUNCS:
        supported = ", ".join(supported_browsers())
        raise ValueError(
            f"未対応のブラウザである: {browser!r}。"
            f" 対応: {supported}"
        )

    try:
        cookies = _extract_cookies(rookiepy, browser, profile)
    except (ValueError, RuntimeError):
        raise
    except Exception as exc:
        raise RuntimeError(_format_extract_error(browser, profile, exc)) from exc

    return _session_id_from_cookies(cookies, spec)


def _session_id_from_cookies(cookies: list[dict], spec: str) -> str:
    for cookie in cookies:
        if cookie.get("name") != "_session_id":
            continue
        value = (cookie.get("value") or "").strip()
        if value:
            domain = cookie.get("domain") or ""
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


def _extract_cookies(rookiepy: object, browser: str, profile: str | None) -> list[dict]:
    try:
        return _extract_cookies_rookie(rookiepy, browser, profile)
    except ValueError:
        raise
    except Exception as exc:
        if (
            browser in _CHROMIUM_PROFILE_BROWSERS
            and _is_appbound_or_decrypt_error(exc)
        ):
            logger.info(
                "App-Bound 暗号化のためブラウザ CDP 経由で再試行する"
                "（%s を完全終了しておくこと）",
                browser,
            )
            return _extract_cookies_via_cdp(browser, profile or "Default")
        raise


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


def _is_appbound_or_decrypt_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    needles = (
        "appbound",
        "app-bound",
        "app bound",
        "running as admin",
        "decrypt",
        "dpapi",
    )
    return any(n in msg for n in needles)


def _extract_cookies_via_cdp(browser: str, profile: str) -> list[dict]:
    """プロファイルを一時ディレクトリへコピーし、CDP で Cookie を取得する。

    Chrome / Edge は標準 User Data への remote debugging を拒否するため、
    コピーした非標準ディレクトリでブラウザ自身に復号させる。
    """
    exe = _chromium_executable(browser)
    if exe is None:
        raise RuntimeError(
            f"{browser} の実行ファイルが見つからない。"
            " パスを確認するか --cookies-file を使うこと。"
        )

    user_data = _chromium_user_data_dir(browser)
    profile_dir = user_data / profile
    cookies_db = _chromium_cookies_db(user_data, profile)
    if not profile_dir.is_dir():
        raise RuntimeError(f"プロファイルディレクトリが見つからない: {profile_dir}")
    if not cookies_db.is_file():
        raise RuntimeError(f"Cookie DB が見つからない: {cookies_db}")

    tmp = Path(tempfile.mkdtemp(prefix=f"fantia-{browser}-"))
    proc: subprocess.Popen[bytes] | None = None
    try:
        try:
            _copy_chromium_profile(user_data, profile, tmp)
        except OSError as exc:
            raise RuntimeError(
                f"Cookie DB をコピーできなかった ({exc})。"
                f" {browser} をタスクマネージャ含め完全終了してから再試行すること。"
            ) from exc

        port = _pick_free_port()
        args = [
            str(exe),
            f"--user-data-dir={tmp}",
            f"--remote-debugging-port={port}",
            "--remote-allow-origins=*",
            f"--profile-directory={profile}",
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            _FANTIA_URL,
        ]
        logger.debug("CDP 起動: %s", " ".join(args))
        proc = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            _wait_for_cdp(port, timeout=40.0)
            # ページ読み込み待ち
            time.sleep(1.5)
            return _cdp_get_fantia_cookies(port)
        except Exception as exc:
            raise RuntimeError(
                f"CDP 経由の Cookie 取得に失敗した ({exc})。"
                f" {browser} を完全終了して再試行するか、"
                " firefox / --cookies-file を使うこと。"
            ) from exc
    finally:
        if proc is not None:
            _terminate_process(proc)
        shutil.rmtree(tmp, ignore_errors=True)


def _copy_chromium_profile(user_data: Path, profile: str, dest_root: Path) -> None:
    """CDP 用に Local State とプロファイルを一時領域へコピーする。"""
    local_state = user_data / "Local State"
    if not local_state.is_file():
        raise RuntimeError(f"Local State が見つからない: {local_state}")
    shutil.copy2(local_state, dest_root / "Local State")

    src_profile = user_data / profile
    dst_profile = dest_root / profile
    dst_profile.mkdir(parents=True, exist_ok=True)

    for item in src_profile.iterdir():
        if item.name in _COPY_SKIP_DIRS:
            continue
        target = dst_profile / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)


def _cdp_get_fantia_cookies(port: int) -> list[dict]:
    import websocket

    with urllib.request.urlopen(
        f"http://127.0.0.1:{port}/json/list", timeout=5
    ) as resp:
        targets = json.loads(resp.read().decode("utf-8"))

    page = next(
        (
            t
            for t in targets
            if t.get("type") == "page"
            and t.get("webSocketDebuggerUrl")
            and "fantia.jp" in (t.get("url") or "")
        ),
        None,
    )
    if page is None:
        page = next(
            (
                t
                for t in targets
                if t.get("type") == "page" and t.get("webSocketDebuggerUrl")
            ),
            None,
        )
    if page is None:
        raise RuntimeError("CDP の page ターゲットが見つからない")

    ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=20)
    try:
        _cdp_call(ws, "Network.enable")
        result = _cdp_call(ws, "Network.getCookies", {"urls": [_FANTIA_URL]})
        cookies = result.get("cookies")
        if cookies:
            return list(cookies)

        # フォールバック
        result = _cdp_call(ws, "Network.getAllCookies")
        cookies = result.get("cookies") or []
        filtered: list[dict] = []
        for cookie in cookies:
            domain = (cookie.get("domain") or "").lstrip(".").lower()
            if domain == "fantia.jp" or domain.endswith(".fantia.jp"):
                filtered.append(cookie)
        return filtered
    finally:
        ws.close()


def _cdp_call(
    ws: object, method: str, params: dict | None = None, timeout: float = 15.0
) -> dict:
    req_id = 1
    payload = {"id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    ws.send(json.dumps(payload))  # type: ignore[attr-defined]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        raw = ws.recv()  # type: ignore[attr-defined]
        msg = json.loads(raw)
        if msg.get("id") != req_id:
            continue
        if "error" in msg:
            raise RuntimeError(msg["error"])
        return dict(msg.get("result") or {})
    raise TimeoutError(f"CDP {method} がタイムアウトした")


def _wait_for_cdp(port: int, timeout: float) -> str:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    url = f"http://127.0.0.1:{port}/json/version"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            ws_url = data.get("webSocketDebuggerUrl")
            if ws_url:
                return str(ws_url)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            last_error = exc
            time.sleep(0.25)
    raise TimeoutError(
        f"デバッグポート {port} に接続できない"
        + (f" ({last_error})" if last_error else "")
    )


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _terminate_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _chromium_executable(browser: str) -> Path | None:
    """インストール済み Chromium 系ブラウザの実行ファイルを探す。"""
    home = Path.home()
    candidates: list[Path] = []

    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
        pf = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        pf86 = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        mapping: dict[str, list[Path]] = {
            "chrome": [
                pf / "Google" / "Chrome" / "Application" / "chrome.exe",
                pf86 / "Google" / "Chrome" / "Application" / "chrome.exe",
                local / "Google" / "Chrome" / "Application" / "chrome.exe",
            ],
            "chromium": [
                pf / "Chromium" / "Application" / "chrome.exe",
                local / "Chromium" / "Application" / "chrome.exe",
            ],
            "edge": [
                pf86 / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                pf / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            ],
            "brave": [
                pf / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
                local
                / "BraveSoftware"
                / "Brave-Browser"
                / "Application"
                / "brave.exe",
            ],
            "vivaldi": [
                local / "Vivaldi" / "Application" / "vivaldi.exe",
                pf / "Vivaldi" / "Application" / "vivaldi.exe",
            ],
            "opera": [
                local / "Programs" / "Opera" / "opera.exe",
                pf / "Opera" / "opera.exe",
            ],
            "opera_gx": [
                local / "Programs" / "Opera GX" / "opera.exe",
                pf / "Opera GX" / "opera.exe",
            ],
        }
        candidates = mapping.get(browser, [])
    elif sys.platform == "darwin":
        apps = Path("/Applications")
        mapping = {
            "chrome": [apps / "Google Chrome.app/Contents/MacOS/Google Chrome"],
            "chromium": [apps / "Chromium.app/Contents/MacOS/Chromium"],
            "edge": [apps / "Microsoft Edge.app/Contents/MacOS/Microsoft Edge"],
            "brave": [apps / "Brave Browser.app/Contents/MacOS/Brave Browser"],
            "vivaldi": [apps / "Vivaldi.app/Contents/MacOS/Vivaldi"],
            "opera": [apps / "Opera.app/Contents/MacOS/Opera"],
            "opera_gx": [apps / "Opera GX.app/Contents/MacOS/Opera"],
        }
        candidates = mapping.get(browser, [])
    else:
        names = {
            "chrome": ["google-chrome", "google-chrome-stable", "chrome"],
            "chromium": ["chromium", "chromium-browser"],
            "edge": ["microsoft-edge", "microsoft-edge-stable"],
            "brave": ["brave-browser", "brave"],
            "vivaldi": ["vivaldi"],
            "opera": ["opera"],
            "opera_gx": ["opera-gx"],
        }
        for name in names.get(browser, []):
            found = _which(name)
            if found:
                return found
        return None

    for path in candidates:
        if path.is_file():
            return path
    return None


def _which(name: str) -> Path | None:
    from shutil import which

    found = which(name)
    return Path(found) if found else None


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
    return (
        f"ブラウザ {label!r} から Cookie を取得できなかった ({exc})。"
        " Chrome / Edge 系では対象ブラウザを完全終了して再試行すること。"
        " それでも失敗する場合は firefox または --cookies-file を使うこと。"
    )
