"""ユニットテスト。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fantia_downloader.auth import (
    ENV_COOKIES_FILE,
    ENV_SESSION_ID,
    default_cookies_path,
    resolve_session_id,
)
from fantia_downloader.config import load_config, write_example_config
from fantia_downloader.crawler import _assert_list_page_structure, _extract_post_ids
from fantia_downloader.errors import StructureError
from fantia_downloader.extractor import classify_visibility, extract_post_info
from fantia_downloader.models import VisibilityKind
from fantia_downloader.urls import TargetKind, parse_cli_targets, parse_target
from fantia_downloader.util import (
    extension_from_url,
    load_session_id_from_file,
    load_session_id_from_netscape,
    parse_session_id,
    sanitize_filename,
)


def test_sanitize_filename() -> None:
    assert sanitize_filename("a/b:c*d?.jpg") == "a_b_c_d_.jpg"
    assert sanitize_filename("   ") == "untitled"


def test_extension_from_url() -> None:
    assert extension_from_url("https://example.com/a/b.PNG?x=1") == ".png"
    assert extension_from_url("https://example.com/noext") == ".jpg"


def test_parse_session_id() -> None:
    assert parse_session_id("abc123") == "abc123"
    assert parse_session_id("_session_id=secret; other=1") == "secret"


def test_load_session_id_from_netscape(tmp_path: Path) -> None:
    path = tmp_path / "cookies.txt"
    path.write_text(
        "# Netscape HTTP Cookie File\n"
        ".fantia.jp\tTRUE\t/\tTRUE\t0\t_session_id\tcookie-value\n",
        encoding="utf-8",
    )
    assert load_session_id_from_netscape(path) == "cookie-value"
    assert load_session_id_from_file(path) == "cookie-value"


def test_load_session_id_from_plain_file(tmp_path: Path) -> None:
    path = tmp_path / "session.txt"
    path.write_text("plain-session-id\n", encoding="utf-8")
    assert load_session_id_from_file(path) == "plain-session-id"


def test_extract_post_ids_from_html() -> None:
    html = """
    <a class="link-block" href="/posts/111" title="a"></a>
    <a class="link-block" href="/posts/222" title="b"></a>
    <a class="link-block" href="/posts/111" title="dup"></a>
    """
    assert _extract_post_ids(html) == ["111", "222"]


def test_list_page_structure_ok() -> None:
    _assert_list_page_structure(
        '<div class="fanclub"><a class="link-block" href="/posts/1"></a></div>',
        "1",
        1,
    )


def test_list_page_structure_error() -> None:
    try:
        _assert_list_page_structure("<html><body>hello</body></html>", "1", 1)
        raise AssertionError("StructureError が発生すべきである")
    except StructureError:
        pass


def test_classify_visibility() -> None:
    assert classify_visibility("visible") == VisibilityKind.VISIBLE
    assert classify_visibility("uncatchable") == VisibilityKind.LOCKED
    assert classify_visibility("weird_new_status") == VisibilityKind.UNKNOWN


def test_extract_post_info_photos_and_blog() -> None:
    blog = {
        "ops": [
            {"insert": "hello"},
            {
                "insert": {
                    "fantiaImage": {
                        "id": 99,
                        "original_url": "/uploads/blog/99.jpg",
                    }
                }
            },
        ]
    }
    post = {
        "id": 1,
        "title": "sample",
        "posted_at": "Mon, 01 Jan 2024 00:00:00 +0900",
        "fanclub": {"id": 10, "name": "club"},
        "post_contents": [
            {
                "id": 100,
                "category": "photo_gallery",
                "visible_status": "visible",
                "post_content_photos": [
                    {"id": 1, "url": {"original": "https://cdn.example/1.jpg"}},
                ],
            },
            {
                "id": 200,
                "category": "blog",
                "visible_status": "visible",
                "comment": json.dumps(blog),
            },
            {
                "id": 300,
                "category": "photo_gallery",
                "visible_status": "uncatchable",
            },
            {
                "id": 400,
                "category": "photo_gallery",
                "visible_status": "brand_new_status",
            },
        ],
    }
    info = extract_post_info(post)
    assert info.post_id == "1"
    assert info.fanclub_id == "10"
    assert len(info.media) == 2
    assert info.media[0].url.endswith("/1.jpg")
    assert info.media[1].url.endswith("/99.jpg")
    assert info.locked_count == 1
    assert info.unknown_visibility_count == 1
    assert info.skipped_contents[0].kind == VisibilityKind.LOCKED
    assert info.skipped_contents[1].kind == VisibilityKind.UNKNOWN


def test_extract_post_info_video_file() -> None:
    post = {
        "id": 2,
        "title": "movie",
        "posted_at": "Mon, 01 Jan 2024 00:00:00 +0900",
        "fanclub": {"id": 10, "name": "club"},
        "post_contents": [
            {
                "id": 500,
                "category": "file",
                "visible_status": "visible",
                "filename": "clip.mp4",
                "download_uri": "/posts/2/download/500",
            },
            {
                "id": 501,
                "category": "photo_gallery",
                "visible_status": "visible",
                "download_uri": "/posts/2/download/501",
                "post_content_photos": [],
            },
        ],
    }
    info = extract_post_info(post)
    assert len(info.media) == 1
    assert info.media[0].content_id == "500"
    assert info.media[0].url.endswith("/posts/2/download/500")
    assert info.media[0].filename_hint == "clip.mp4"


def test_media_filename_avoids_duplicate_ids() -> None:
    from fantia_downloader.downloader import PostDownloader
    from fantia_downloader.models import MediaFile

    file_media = MediaFile(
        file_id="500",
        url="https://example.com/x",
        content_id="500",
        content_category="file",
        filename_hint="LongVideo_0.mov",
    )
    assert PostDownloader._media_filename(file_media) == "500_LongVideo_0.mov"

    photo = MediaFile(
        file_id="99",
        url="https://example.com/a.jpg",
        content_id="100",
        content_category="photo_gallery",
    )
    assert PostDownloader._media_filename(photo) == "100_99.jpg"


def test_cli_help() -> None:
    from fantia_downloader.cli import build_parser

    parser = build_parser()
    args = parser.parse_args(
        [
            "https://fantia.jp/fanclubs/123",
            "--cookies-file",
            "cookies.txt",
            "-l",
            "5",
            "--dry-run",
        ]
    )
    assert args.targets == ["https://fantia.jp/fanclubs/123"]
    assert args.cookies_file.name == "cookies.txt"
    assert args.limit == 5
    assert args.dry_run is True
    assert args.concurrency is None

    args2 = parser.parse_args(
        ["post", "999", "--cookies-file", "cookies.txt"]
    )
    assert args2.targets == ["post", "999"]


def test_parse_target_urls() -> None:
    fc = parse_target("https://fantia.jp/fanclubs/12345")
    assert fc.kind == TargetKind.FANCLUB
    assert fc.id == "12345"

    fc2 = parse_target("https://www.fantia.jp/fanclubs/99/posts")
    assert fc2.kind == TargetKind.FANCLUB
    assert fc2.id == "99"

    post = parse_target("fantia.jp/posts/67890?foo=1")
    assert post.kind == TargetKind.POST
    assert post.id == "67890"


def test_parse_cli_targets_legacy_and_multi() -> None:
    legacy = parse_cli_targets(["fanclub", "42"])
    assert len(legacy) == 1
    assert legacy[0].kind == TargetKind.FANCLUB
    assert legacy[0].id == "42"

    multi = parse_cli_targets(
        [
            "https://fantia.jp/fanclubs/1",
            "https://fantia.jp/posts/2",
        ]
    )
    assert [t.kind for t in multi] == [TargetKind.FANCLUB, TargetKind.POST]
    assert [t.id for t in multi] == ["1", "2"]


def test_parse_target_rejects_unknown() -> None:
    try:
        parse_target("https://fantia.jp/mypage")
        raise AssertionError("ValueError が発生すべきである")
    except ValueError as exc:
        assert "未対応" in str(exc)


def test_default_cookies_path_contains_app_name() -> None:
    path = default_cookies_path()
    assert path.name == "cookies.txt"
    assert "fantia-downloader" in str(path)


def test_resolve_session_id_from_cookies_file(tmp_path: Path) -> None:
    path = tmp_path / "c.txt"
    path.write_text("file-session\n", encoding="utf-8")
    session_id, source = resolve_session_id(cookies_file=path)
    assert session_id == "file-session"
    assert "--cookies-file" in source


def test_resolve_session_id_from_env_cookies_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "env-cookies.txt"
    path.write_text("env-file-session\n", encoding="utf-8")
    monkeypatch.setenv(ENV_COOKIES_FILE, str(path))
    monkeypatch.delenv(ENV_SESSION_ID, raising=False)
    session_id, source = resolve_session_id()
    assert session_id == "env-file-session"
    assert ENV_COOKIES_FILE in source


def test_resolve_session_id_from_default_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("default-session\n", encoding="utf-8")
    monkeypatch.delenv(ENV_COOKIES_FILE, raising=False)
    monkeypatch.delenv(ENV_SESSION_ID, raising=False)
    monkeypatch.setattr(
        "fantia_downloader.auth.default_cookies_path",
        lambda: cookies,
    )
    session_id, source = resolve_session_id()
    assert session_id == "default-session"
    assert "default" in source


def test_resolve_session_id_from_env_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing-cookies.txt"
    monkeypatch.delenv(ENV_COOKIES_FILE, raising=False)
    monkeypatch.setenv(ENV_SESSION_ID, "env-session-value")
    monkeypatch.setattr(
        "fantia_downloader.auth.default_cookies_path",
        lambda: missing,
    )
    session_id, source = resolve_session_id()
    assert session_id == "env-session-value"
    assert source == ENV_SESSION_ID


def test_resolve_session_id_priority_cookies_file_over_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "cli.txt"
    path.write_text("cli-wins\n", encoding="utf-8")
    monkeypatch.setenv(ENV_COOKIES_FILE, str(tmp_path / "other.txt"))
    monkeypatch.setenv(ENV_SESSION_ID, "should-not-use")
    session_id, _source = resolve_session_id(cookies_file=path)
    assert session_id == "cli-wins"


def test_resolve_session_id_missing_raises(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    missing = tmp_path / "nope.txt"
    monkeypatch.delenv(ENV_COOKIES_FILE, raising=False)
    monkeypatch.delenv(ENV_SESSION_ID, raising=False)
    monkeypatch.setattr(
        "fantia_downloader.auth.default_cookies_path",
        lambda: missing,
    )
    try:
        resolve_session_id()
        raise AssertionError("SystemExit が発生すべきである")
    except SystemExit as exc:
        msg = str(exc)
        assert "認証情報" in msg
        assert "--cookies-from-browser" in msg


def test_parse_browser_spec() -> None:
    from fantia_downloader.browser_cookies import parse_browser_spec

    assert parse_browser_spec("chrome") == ("chrome", None)
    assert parse_browser_spec("Chrome:Profile 1") == ("chrome", "Profile 1")
    assert parse_browser_spec("  edge:Default  ") == ("edge", "Default")
    with pytest.raises(ValueError):
        parse_browser_spec("")
    with pytest.raises(ValueError):
        parse_browser_spec("chrome:")


def test_load_session_id_from_browser_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fantia_downloader.browser_cookies import load_session_id_from_browser

    class FakeRookie:
        @staticmethod
        def firefox(domains=None):
            assert domains == ["fantia.jp"]
            return [
                {"name": "other", "value": "x", "domain": "fantia.jp"},
                {"name": "_session_id", "value": "browser-secret", "domain": ".fantia.jp"},
            ]

    monkeypatch.setitem(__import__("sys").modules, "rookiepy", FakeRookie)
    assert load_session_id_from_browser("firefox") == "browser-secret"


def test_load_session_id_from_browser_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fantia_downloader.browser_cookies import load_session_id_from_browser

    class FakeRookie:
        @staticmethod
        def chrome(domains=None):
            return [{"name": "other", "value": "x", "domain": "fantia.jp"}]

    monkeypatch.setitem(__import__("sys").modules, "rookiepy", FakeRookie)
    with pytest.raises(ValueError, match="_session_id"):
        load_session_id_from_browser("chrome")


def test_load_session_id_from_browser_firefox_profile_rejected() -> None:
    from fantia_downloader.browser_cookies import load_session_id_from_browser

    with pytest.raises(ValueError, match="Chromium"):
        load_session_id_from_browser("firefox:default-release")


def test_load_session_id_from_browser_cdp_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fantia_downloader import browser_cookies as bc

    class FakeRookie:
        @staticmethod
        def edge(domains=None):
            raise RuntimeError(
                "Chrome cookies from version v130 can be decrypted only when "
                "running as admin due to appbound encryption!"
            )

    monkeypatch.setitem(__import__("sys").modules, "rookiepy", FakeRookie)
    monkeypatch.setattr(
        bc,
        "_extract_cookies_via_cdp",
        lambda browser, profile: [
            {
                "name": "_session_id",
                "value": "cdp-secret",
                "domain": "fantia.jp",
            }
        ],
    )
    assert bc.load_session_id_from_browser("edge") == "cdp-secret"


def test_resolve_session_id_from_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "fantia_downloader.auth.load_session_id_from_browser",
        lambda spec: "from-browser",
    )
    session_id, source = resolve_session_id(cookies_from_browser="firefox")
    assert session_id == "from-browser"
    assert "--cookies-from-browser" in source


def test_cli_cookies_from_browser_and_file_conflict() -> None:
    from fantia_downloader.cli import main

    with pytest.raises(SystemExit) as exc:
        main(
            [
                "https://fantia.jp/posts/1",
                "--cookies-file",
                "cookies.txt",
                "--cookies-from-browser",
                "chrome",
            ]
        )
    assert exc.value.code == 2


def test_cli_parses_cookies_from_browser() -> None:
    from fantia_downloader.cli import build_parser

    parser = build_parser()
    args = parser.parse_args(
        [
            "https://fantia.jp/fanclubs/1",
            "--cookies-from-browser",
            "chrome:Profile 1",
        ]
    )
    assert args.cookies_from_browser == "chrome:Profile 1"


def test_load_config_and_relative_paths(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        'cookies_file = "cookies.txt"\n'
        'output = "out"\n'
        "concurrency = 4\n"
        "interval = 1.5\n"
        "include_thumb = true\n"
        "save_metadata = false\n",
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    assert cfg.cookies_file == (tmp_path / "cookies.txt").resolve()
    assert cfg.output == (tmp_path / "out").resolve()
    assert cfg.concurrency == 4
    assert cfg.interval == 1.5
    assert cfg.include_thumb is True
    assert cfg.save_metadata is False


def test_load_config_rejects_toml_formfeed_escape(tmp_path: Path) -> None:
    # "...\\\fantia" in TOML: \\ then \f → form feed (common UNC typo)
    bad = tmp_path / "bad.toml"
    bad.write_bytes(
        b'output = "\\\\\\\\192.168.1.10\\\\evs\\\\\\fantia-download"\n'
    )
    try:
        load_config(bad)
        raise AssertionError("ValueError が発生すべきである")
    except ValueError as exc:
        assert "制御文字" in str(exc)


def test_load_config_unc_with_forward_slashes(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        'output = "//192.168.1.10/evs/fantia-download"\n',
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    assert cfg.output is not None
    assert "192.168.1.10" in str(cfg.output)
    assert "fantia-download" in str(cfg.output)


def test_load_config_unc_literal_string(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    # single-quoted TOML literal: backslashes are kept as-is
    config_path.write_text(
        "output = '\\\\192.168.1.10\\evs\\fantia-download'\n",
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    assert cfg.output is not None
    assert "fantia-download" in str(cfg.output)
    assert "\x0c" not in str(cfg.output)


def test_write_example_config(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    written = write_example_config(path)
    assert written == path
    assert path.is_file()
    cfg = load_config(path)
    assert cfg.cookies_file is not None
    assert cfg.output is not None


def test_resolve_session_id_from_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("from-config\n", encoding="utf-8")
    monkeypatch.delenv(ENV_COOKIES_FILE, raising=False)
    monkeypatch.delenv(ENV_SESSION_ID, raising=False)
    monkeypatch.setattr(
        "fantia_downloader.auth.default_cookies_path",
        lambda: tmp_path / "missing.txt",
    )
    session_id, source = resolve_session_id(config_cookies_file=cookies)
    assert session_id == "from-config"
    assert "config" in source


def test_cli_init_config(tmp_path: Path) -> None:
    from fantia_downloader.cli import main

    path = tmp_path / "config.toml"
    assert main(["--init-config", "--config", str(path)]) == 0
    assert path.is_file()
    assert main(["--init-config", "--config", str(path)]) == 1
