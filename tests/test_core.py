"""ユニットテスト。"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from fantia_downloader.auth import (
    ENV_COOKIES_FILE,
    ENV_SESSION_ID,
    cookies_output_path,
    default_cookies_path,
    load_session_id_from_stdin,
    resolve_session_id,
    save_session_id,
)
from fantia_downloader.client import (
    FantiaClient,
    create_fantia_cookies,
    extract_csrf_token,
    is_authenticated_me_response,
    validate_media_url,
)
from fantia_downloader.config import load_config, write_example_config
from fantia_downloader.crawler import _assert_list_page_structure, _extract_post_ids
from fantia_downloader.errors import (
    AuthenticationError,
    PermanentDownloadError,
    StructureError,
)
from fantia_downloader.extractor import classify_visibility, extract_post_info
from fantia_downloader.models import VisibilityKind
from fantia_downloader.urls import TargetKind, parse_cli_targets, parse_target
from fantia_downloader.util import (
    extension_from_url,
    load_session_id_from_file,
    load_session_id_from_netscape,
    parse_session_id,
    redact_url,
    sanitize_filename,
    sanitize_media_id,
)


def test_sanitize_filename() -> None:
    assert sanitize_filename("a/b:c*d?.jpg") == "a_b_c_d_.jpg"
    assert sanitize_filename("   ") == "untitled"
    assert sanitize_filename("CON") == "_CON"
    assert sanitize_filename("nul.txt").startswith("_")


def test_sanitize_media_id_rejects_traversal() -> None:
    with pytest.raises(ValueError):
        sanitize_media_id("../../outside", field_name="content_id")
    assert sanitize_media_id("123") == "123"
    assert sanitize_media_id("thumb") == "thumb"


def test_extension_from_url() -> None:
    assert extension_from_url("https://example.com/a/b.PNG?x=1") == ".png"
    assert extension_from_url("https://example.com/noext") == ".jpg"


def test_redact_url() -> None:
    assert (
        redact_url("https://cdn.example/a.jpg?token=secret&x=1")
        == "https://cdn.example/a.jpg"
    )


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


def test_stdin_netscape_header_is_not_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = (
        "# Netscape HTTP Cookie File\n"
        ".fantia.jp\tTRUE\t/\tTRUE\t0\t_session_id\tstdin-secret\n"
    )
    monkeypatch.setattr(
        "fantia_downloader.auth.sys.stdin",
        type("S", (), {"read": staticmethod(lambda: text)})(),
    )
    assert load_session_id_from_stdin() == "stdin-secret"


def test_extract_post_ids_from_html() -> None:
    html = """
    <div class="post">
      <a class="link-block" href="/posts/111" title="a"></a>
    </div>
    <div class="post">
      <a class="link-block" href="/posts/222" title="b"></a>
    </div>
    <div class="post">
      <a class="link-block" href="/posts/111" title="dup"></a>
    </div>
    """
    assert _extract_post_ids(html) == ["111", "222"]


def test_extract_post_ids_ignores_recommended_outside_post() -> None:
    html = """
    <div class="recommended">
      <a class="link-block" href="/posts/999"></a>
    </div>
    <div class="post">
      <div class="inner">
        <a class="link-block" href="/posts/111"></a>
      </div>
    </div>
    """
    assert _extract_post_ids(html) == ["111"]


def test_list_page_structure_ok() -> None:
    _assert_list_page_structure(
        '<div class="post"><a class="link-block" href="/posts/1"></a></div>',
        "1",
        1,
    )


def test_list_page_structure_error() -> None:
    with pytest.raises(StructureError):
        _assert_list_page_structure("<html><body>hello</body></html>", "1", 1)


def test_classify_visibility() -> None:
    assert classify_visibility("visible") == VisibilityKind.VISIBLE
    assert classify_visibility("uncatchable") == VisibilityKind.LOCKED
    assert classify_visibility("catchable") == VisibilityKind.LOCKED
    assert classify_visibility("Catchable") == VisibilityKind.LOCKED
    assert classify_visibility("expired") == VisibilityKind.EXPIRED
    assert classify_visibility("Expired") == VisibilityKind.EXPIRED
    assert classify_visibility("weird_new_status") == VisibilityKind.UNKNOWN
    assert classify_visibility("") == VisibilityKind.UNKNOWN
    assert classify_visibility("   ") == VisibilityKind.UNKNOWN


def test_extract_catchable_is_locked_not_unknown(caplog: pytest.LogCaptureFixture) -> None:
    post = {
        "id": 9,
        "title": "tier",
        "posted_at": "",
        "fanclub": {"id": 1, "name": "c"},
        "post_contents": [
            {
                "id": 90,
                "title": "上位プラン",
                "category": "photo_gallery",
                "visible_status": "catchable",
                "post_content_photos": [
                    {"id": 1, "url": {"original": "https://cdn.example/paid.jpg"}},
                ],
            }
        ],
    }
    with caplog.at_level(logging.INFO):
        info = extract_post_info(post)
    assert info.media == []
    assert info.contents == []
    assert info.locked_count == 1
    assert info.unknown_visibility_count == 0
    assert info.skipped_contents[0].kind == VisibilityKind.LOCKED
    assert info.skipped_contents[0].status == "catchable"
    assert any("権限不足" in rec.message for rec in caplog.records)
    assert not any(rec.levelno >= logging.WARNING for rec in caplog.records)


def test_extract_expired_content_is_not_unknown(caplog: pytest.LogCaptureFixture) -> None:
    post = {
        "id": 8,
        "title": "old",
        "posted_at": "",
        "fanclub": {"id": 1, "name": "c"},
        "post_contents": [
            {
                "id": 80,
                "title": "夏の写真",
                "category": "photo_gallery",
                "visible_status": "expired",
                "post_content_photos": [
                    {"id": 1, "url": {"original": "https://cdn.example/expired.jpg"}},
                ],
            }
        ],
    }
    with caplog.at_level(logging.INFO):
        info = extract_post_info(post)
    assert info.media == []
    assert info.contents == []
    assert info.expired_count == 1
    assert info.unknown_visibility_count == 0
    assert info.skipped_contents[0].kind == VisibilityKind.EXPIRED
    assert info.skipped_contents[0].status == "expired"
    assert info.skipped_contents[0].title == "夏の写真"
    assert any("期限切れ" in rec.message for rec in caplog.records)
    assert not any(rec.levelno >= logging.WARNING for rec in caplog.records)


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
            {
                "id": 500,
                "category": "photo_gallery",
                "visible_status": "",
            },
        ],
    }
    info = extract_post_info(post)
    assert info.post_id == "1"
    assert info.fanclub_id == "10"
    assert len(info.media) == 2
    assert info.media[0].url.endswith("/1.jpg")
    assert info.media[1].url.endswith("/99.jpg")
    assert [c.content_id for c in info.contents] == ["100", "200"]
    assert info.contents[1].text == "hello\n[image:99]"
    assert info.contents[1].media[0].file_id == "99"
    assert info.locked_count == 1
    assert info.unknown_visibility_count == 2
    assert info.skipped_contents[0].kind == VisibilityKind.LOCKED
    assert info.skipped_contents[1].kind == VisibilityKind.UNKNOWN
    assert info.skipped_contents[2].kind == VisibilityKind.UNKNOWN


def test_extract_post_info_tags_and_likes() -> None:
    post = {
        "id": 5,
        "title": "tagged",
        "posted_at": "",
        "fanclub": {"id": 1, "name": "c"},
        "likes_count": 12,
        "tags": [
            {"name": "夏", "uri": "/fanclubs/1/posts?tag=%E5%A4%8F"},
            {"name": "  "},
            "単体",
            {"name": "夏"},
            {"uri": "/x"},
            None,
        ],
        "post_contents": [],
    }
    info = extract_post_info(post)
    assert info.tags == ["夏", "単体"]
    assert info.likes_count == 12

    missing = extract_post_info(
        {
            "id": 6,
            "title": "",
            "posted_at": "",
            "fanclub": {"id": 1, "name": "c"},
            "likes_count": True,
            "tags": "夏",
            "post_contents": [],
        }
    )
    assert missing.tags == []
    assert missing.likes_count is None

    zero = extract_post_info(
        {
            "id": 7,
            "title": "",
            "posted_at": "",
            "fanclub": {"id": 1, "name": "c"},
            "likes_count": 0,
            "tags": [],
            "post_contents": [],
        }
    )
    assert zero.tags == []
    assert zero.likes_count == 0


def test_extract_post_info_blog_comment_lead() -> None:
    blog = {
        "ops": [
            {
                "insert": {
                    "fantiaImage": {
                        "id": 7,
                        "original_url": "/uploads/lead/7.jpg",
                    }
                }
            }
        ]
    }
    post = {
        "id": 3,
        "title": "lead",
        "posted_at": "",
        "fanclub": {"id": 1, "name": "c"},
        "blog_comment": json.dumps(blog),
        "post_contents": [],
    }
    info = extract_post_info(post)
    assert len(info.media) == 1
    assert info.media[0].content_id == "post-body"
    assert info.media[0].url.endswith("/7.jpg")
    assert info.contents[0].content_id == "post-body"
    assert info.contents[0].title == ""
    assert info.contents[0].text == "[image:7]"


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
    assert [c.content_id for c in info.contents] == ["500", "501"]
    assert info.contents[1].media == []
    assert info.contents[1].text == ""


def test_extract_plain_comment_and_locked_blog_text() -> None:
    blog = {
        "ops": [
            {"insert": "secret"},
            {
                "insert": {
                    "fantiaImage": {
                        "id": 1,
                        "original_url": "/uploads/locked/1.jpg",
                    }
                }
            },
        ]
    }
    post = {
        "id": 4,
        "title": "note",
        "posted_at": "",
        "fanclub": {"id": 1, "name": "c"},
        "post_contents": [
            {
                "id": 9,
                "title": "本文",
                "category": "text",
                "visible_status": "visible",
                "comment": "  こんにちは\n",
            },
            {
                "id": 10,
                "title": "有料",
                "category": "blog",
                "visible_status": "uncatchable",
                "comment": json.dumps(blog),
            },
        ],
    }
    info = extract_post_info(post)
    assert info.contents[0].title == "本文"
    assert info.contents[0].text == "  こんにちは\n"
    assert info.contents[0].media == []
    assert info.media == []
    assert info.skipped_contents[0].text == "secret\n[image:1]"
    assert info.skipped_contents[0].category == "blog"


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


def test_media_filename_rejects_path_traversal() -> None:
    from fantia_downloader.downloader import PostDownloader
    from fantia_downloader.models import MediaFile

    media = MediaFile(
        file_id="1",
        url="https://fantia.jp/a.jpg",
        content_id="../../outside",
        content_category="photo_gallery",
    )
    with pytest.raises(ValueError):
        PostDownloader._media_filename(media)


def test_plan_media_detects_collision(tmp_path: Path) -> None:
    from fantia_downloader.archive_db import ArchiveDb
    from fantia_downloader.downloader import PostDownloader
    from fantia_downloader.models import MediaFile, PostInfo

    info = PostInfo(
        post_id="1",
        title="t",
        posted_at="",
        fanclub_id="1",
        fanclub_name="c",
        media=[
            MediaFile("1", "https://fantia.jp/a.jpg", "10", "photo_gallery"),
            MediaFile("1", "https://fantia.jp/b.jpg", "10", "photo_gallery"),
        ],
    )
    with ArchiveDb(tmp_path) as db:
        downloader = PostDownloader(
            client=None,  # type: ignore[arg-type]
            output_dir=tmp_path,
            archive_db=db,
            dry_run=True,
            check_remote_meta=False,
        )
        with pytest.raises(StructureError, match="メディアキー衝突"):
            downloader._plan_media(info, tmp_path / "p")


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


def test_cli_rejects_non_positive_ints() -> None:
    from fantia_downloader.cli import build_parser

    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(
            ["https://fantia.jp/posts/1", "--concurrency", "0"]
        )
    with pytest.raises(SystemExit):
        parser.parse_args(["https://fantia.jp/posts/1", "--limit", "0"])
    with pytest.raises(SystemExit):
        parser.parse_args(["https://fantia.jp/posts/1", "--interval", "-1"])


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
    with pytest.raises(ValueError, match="未対応"):
        parse_target("https://fantia.jp/mypage")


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
    with pytest.raises(AuthenticationError) as exc:
        resolve_session_id()
    msg = str(exc.value)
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
    with pytest.raises(ValueError, match="パス"):
        parse_browser_spec("chrome:../../other")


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


def test_load_session_id_from_browser_appbound_no_cdp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fantia_downloader.browser_cookies import load_session_id_from_browser

    class FakeRookie:
        @staticmethod
        def edge(domains=None):
            raise RuntimeError(
                "Chrome cookies from version v130 can be decrypted only when "
                "running as admin due to appbound encryption!"
            )

    monkeypatch.setitem(__import__("sys").modules, "rookiepy", FakeRookie)
    with pytest.raises(RuntimeError, match="App-Bound|firefox|cookies-file"):
        load_session_id_from_browser("edge")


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
            "--save-cookies",
        ]
    )
    assert args.cookies_from_browser == "chrome:Profile 1"
    assert args.save_cookies is True


def test_cookies_output_path_priority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    default = tmp_path / "default.txt"
    configured = tmp_path / "from-config.txt"
    from_env = tmp_path / "from-env.txt"
    monkeypatch.setattr(
        "fantia_downloader.auth.default_cookies_path",
        lambda: default,
    )
    monkeypatch.delenv(ENV_COOKIES_FILE, raising=False)
    assert cookies_output_path(None) == default
    assert cookies_output_path(configured) == configured
    monkeypatch.setenv(ENV_COOKIES_FILE, str(from_env))
    assert cookies_output_path(configured) == from_env


def test_save_session_id_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "cookies.txt"
    assert save_session_id(path, "first-secret") is False
    assert load_session_id_from_file(path) == "first-secret"
    assert path.read_bytes() == b"first-secret\n"
    assert save_session_id(path, "second-secret") is True
    assert load_session_id_from_file(path) == "second-secret"
    assert list(path.parent.glob(".cookies.txt.*.tmp")) == []
    if sys.platform != "win32":
        return
    result = subprocess.run(
        ["icacls", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "(I)" not in result.stdout
    assert "Everyone" not in result.stdout
    assert "BUILTIN\\Users" not in result.stdout


def test_save_session_id_rejects_newline(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="不正"):
        save_session_id(tmp_path / "cookies.txt", "a\nb")
    assert not (tmp_path / "cookies.txt").exists()


def test_save_session_id_rejects_directory(tmp_path: Path) -> None:
    path = tmp_path / "cookies.txt"
    path.mkdir()
    with pytest.raises(OSError, match="ファイルではない"):
        save_session_id(path, "secret")


def test_save_session_id_rejects_symlink(tmp_path: Path) -> None:
    target = tmp_path / "real.txt"
    target.write_text("old\n", encoding="utf-8")
    link = tmp_path / "cookies.txt"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("シンボリックリンクを作成できない")
    with pytest.raises(OSError, match="シンボリックリンク"):
        save_session_id(link, "new-secret")
    assert target.read_text(encoding="utf-8") == "old\n"


def test_save_session_id_keeps_existing_when_restrict_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "cookies.txt"
    path.write_text("old\n", encoding="utf-8")

    def boom(_path: Path) -> None:
        raise OSError("acl failed")

    monkeypatch.setattr("fantia_downloader.auth._restrict_file_permissions", boom)
    with pytest.raises(OSError, match="acl failed"):
        save_session_id(path, "new-secret")
    assert path.read_text(encoding="utf-8") == "old\n"
    assert list(tmp_path.glob(".cookies.txt.*.tmp")) == []


def test_save_session_id_warns_when_under_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.chdir(tmp_path)
    caplog.set_level(logging.WARNING)
    path = tmp_path / "cookies.txt"
    save_session_id(path, "cwd-secret")
    assert "カレントディレクトリ" in caplog.text
    assert "cwd-secret" not in caplog.text


def test_cli_save_cookies_and_verify_conflict() -> None:
    from fantia_downloader.cli import main

    with pytest.raises(SystemExit) as exc:
        main(["--save-cookies", "--verify"])
    assert exc.value.code == 2


def test_cli_save_cookies_after_login(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from fantia_downloader.cli import main

    dest = tmp_path / "saved" / "cookies.txt"
    monkeypatch.delenv(ENV_COOKIES_FILE, raising=False)
    monkeypatch.setattr(
        "fantia_downloader.auth.default_cookies_path",
        lambda: dest,
    )
    monkeypatch.setattr(
        "fantia_downloader.cli.resolve_session_id",
        lambda **_kwargs: ("browser-secret", "--cookies-from-browser (firefox)"),
    )
    monkeypatch.setattr("fantia_downloader.cli.FantiaClient", _SaveCookiesClient)
    monkeypatch.setattr("fantia_downloader.cli._run_target", lambda *_a, **_k: None)
    caplog.set_level(logging.INFO)

    code = main(
        [
            "https://fantia.jp/posts/1",
            "--dry-run",
            "--cookies-from-browser",
            "firefox",
            "--save-cookies",
            "--config",
            str(tmp_path / "absent.toml"),
            "-o",
            str(tmp_path / "out"),
        ]
    )
    assert code == 0
    assert load_session_id_from_file(dest) == "browser-secret"
    assert "cookies を保存した" in caplog.text
    assert "browser-secret" not in caplog.text


def test_cli_save_cookies_skips_file_when_login_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fantia_downloader.cli import main

    dest = tmp_path / "saved" / "cookies.txt"
    monkeypatch.delenv(ENV_COOKIES_FILE, raising=False)
    monkeypatch.setattr(
        "fantia_downloader.auth.default_cookies_path",
        lambda: dest,
    )
    monkeypatch.setattr(
        "fantia_downloader.cli.resolve_session_id",
        lambda **_kwargs: ("browser-secret", "--cookies-from-browser (firefox)"),
    )

    class RejectClient(_SaveCookiesClient):
        def ensure_session(self) -> None:
            raise AuthenticationError("ログインできない")

    monkeypatch.setattr("fantia_downloader.cli.FantiaClient", RejectClient)
    code = main(
        [
            "https://fantia.jp/posts/1",
            "--dry-run",
            "--cookies-from-browser",
            "firefox",
            "--save-cookies",
            "--config",
            str(tmp_path / "absent.toml"),
            "-o",
            str(tmp_path / "out"),
        ]
    )
    assert code == 2
    assert not dest.exists()


def test_cli_save_cookies_stops_before_download_on_write_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fantia_downloader.cli import main

    dest = tmp_path / "cookies.txt"
    monkeypatch.delenv(ENV_COOKIES_FILE, raising=False)
    monkeypatch.setattr(
        "fantia_downloader.auth.default_cookies_path",
        lambda: dest,
    )
    monkeypatch.setattr(
        "fantia_downloader.cli.resolve_session_id",
        lambda **_kwargs: ("browser-secret", "--cookies-from-browser (firefox)"),
    )
    monkeypatch.setattr("fantia_downloader.cli.FantiaClient", _SaveCookiesClient)

    def fail_save(_path: Path, _session_id: str) -> bool:
        raise OSError("disk full")

    called = {"run": False}

    def run_target(*_args: object, **_kwargs: object) -> None:
        called["run"] = True

    monkeypatch.setattr("fantia_downloader.cli.save_session_id", fail_save)
    monkeypatch.setattr("fantia_downloader.cli._run_target", run_target)
    code = main(
        [
            "https://fantia.jp/posts/1",
            "--dry-run",
            "--cookies-from-browser",
            "firefox",
            "--save-cookies",
            "--config",
            str(tmp_path / "absent.toml"),
            "-o",
            str(tmp_path / "out"),
        ]
    )
    assert code == 1
    assert called["run"] is False


class _SaveCookiesClient:
    def __init__(self, session_id: str, request_interval: float = 0.5) -> None:
        self.session_id = session_id

    def __enter__(self) -> "_SaveCookiesClient":
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def ensure_session(self) -> None:
        return None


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


def test_load_config_rejects_string_bool(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text('include_thumb = "false"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="真偽値"):
        load_config(config_path)


def test_load_config_rejects_toml_formfeed_escape(tmp_path: Path) -> None:
    # "...\\\fantia" in TOML: \\ then \f → form feed (common UNC typo)
    bad = tmp_path / "bad.toml"
    bad.write_bytes(
        b'output = "\\\\\\\\192.168.1.10\\\\evs\\\\\\fantia-download"\n'
    )
    with pytest.raises(ValueError, match="制御文字"):
        load_config(bad)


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


def test_create_fantia_cookies_domain_and_secure() -> None:
    cookies = create_fantia_cookies("SECRET")
    jar_cookies = list(cookies.jar)
    assert len(jar_cookies) == 1
    cookie = jar_cookies[0]
    assert cookie.name == "_session_id"
    assert cookie.value == "SECRET"
    assert cookie.domain == ".fantia.jp"
    assert cookie.secure is True


def test_cookie_not_sent_to_foreign_or_http_hosts() -> None:
    sent: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((str(request.url), request.headers.get("cookie"))
        )
        return httpx.Response(200, text="ok")

    transport = httpx.MockTransport(handler)
    with httpx.Client(
        transport=transport,
        cookies=create_fantia_cookies("SECRET"),
        follow_redirects=True,
    ) as client:
        client.get("https://evil.example/x")
        client.get("http://fantia.jp/x")
        client.get("https://fantia.jp/x")
        client.get("https://www.fantia.jp/x")

    by_url = {url: cookie for url, cookie in sent}
    assert by_url["https://evil.example/x"] is None
    assert by_url["http://fantia.jp/x"] is None
    assert by_url["https://fantia.jp/x"] == "_session_id=SECRET"
    assert by_url["https://www.fantia.jp/x"] == "_session_id=SECRET"


def test_validate_media_url() -> None:
    validate_media_url("https://fantia.jp/a.jpg")
    validate_media_url("https://c.fantia.jp/a.jpg")
    with pytest.raises(PermanentDownloadError):
        validate_media_url("http://fantia.jp/a.jpg")
    with pytest.raises(PermanentDownloadError):
        validate_media_url("/relative")
    with pytest.raises(PermanentDownloadError):
        validate_media_url("https://evil.example/a.jpg")
    with pytest.raises(PermanentDownloadError):
        validate_media_url("https://127.0.0.1/a.jpg")


def test_extract_csrf_token_attribute_order() -> None:
    html = '<meta content="tok123" name="csrf-token">'
    assert extract_csrf_token(html) == "tok123"
    html2 = '<meta name="csrf-token" content="tok456" data-x="1">'
    assert extract_csrf_token(html2) == "tok456"


def test_is_authenticated_me_response() -> None:
    assert is_authenticated_me_response({"current_user": {"id": 1, "name": "a"}})
    assert not is_authenticated_me_response({})
    assert not is_authenticated_me_response({"current_user": None})


def test_ensure_session_rejects_guest(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(
                200,
                text='<meta name="csrf-token" content="csrf">',
                headers={"content-type": "text/html"},
            )
        if request.url.path == "/api/v1/me":
            return httpx.Response(
                200,
                json={"current_user": None},
                headers={"content-type": "application/json"},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    client = FantiaClient("guest", request_interval=0, max_retries=1)
    client._client = httpx.Client(
        base_url="https://fantia.jp",
        cookies=create_fantia_cookies("guest"),
        transport=transport,
        follow_redirects=True,
    )
    try:
        with pytest.raises(AuthenticationError, match="ログイン"):
            client.ensure_session()
    finally:
        client.close()


def test_download_rejects_html_content_type(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text="<html>login</html>",
            headers={"content-type": "text/html"},
        )

    transport = httpx.MockTransport(handler)
    client = FantiaClient("s", request_interval=0, max_retries=1)
    client._client = httpx.Client(
        base_url="https://fantia.jp",
        cookies=create_fantia_cookies("s"),
        transport=transport,
        follow_redirects=True,
    )
    dest = tmp_path / "out.jpg"
    try:
        with pytest.raises(AuthenticationError, match="text/html"):
            client.download_to_file("https://fantia.jp/media/1.jpg", dest)
        assert not dest.exists()
    finally:
        client.close()


def test_download_rejects_json_content_type(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"error": "no"},
            headers={"content-type": "application/json"},
        )

    transport = httpx.MockTransport(handler)
    client = FantiaClient("s", request_interval=0, max_retries=1)
    client._client = httpx.Client(
        base_url="https://fantia.jp",
        cookies=create_fantia_cookies("s"),
        transport=transport,
        follow_redirects=True,
    )
    dest = tmp_path / "out.jpg"
    try:
        with pytest.raises(AuthenticationError, match="application/json"):
            client.download_to_file("https://fantia.jp/media/1.jpg", dest)
    finally:
        client.close()


def test_csrf_retry_once_then_stop() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(
                200,
                text='<meta name="csrf-token" content="csrf1">',
                headers={"content-type": "text/html"},
            )
        if request.url.path.startswith("/api/"):
            calls["n"] += 1
            return httpx.Response(403, text="forbidden")
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    client = FantiaClient("s", request_interval=0, max_retries=1)
    client._client = httpx.Client(
        base_url="https://fantia.jp",
        cookies=create_fantia_cookies("s"),
        transport=transport,
        follow_redirects=True,
    )
    try:
        client._csrf_token = "old"
        with pytest.raises(AuthenticationError, match="403"):
            client.get_json("/api/v1/posts/1")
        # 初回 403 + CSRF 更新後の再試行 403
        assert calls["n"] == 2
    finally:
        client.close()


def test_download_auth_error_stops_remaining(tmp_path: Path) -> None:
    from fantia_downloader.archive_db import ArchiveDb
    from fantia_downloader.downloader import PostDownloader
    from fantia_downloader.models import MediaFile, PostInfo

    hits = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        return httpx.Response(401, text="no")

    transport = httpx.MockTransport(handler)
    client = FantiaClient("s", request_interval=0, max_retries=1)
    client._client = httpx.Client(
        base_url="https://fantia.jp",
        cookies=create_fantia_cookies("s"),
        transport=transport,
        follow_redirects=True,
    )
    info = PostInfo(
        post_id="1",
        title="t",
        posted_at="",
        fanclub_id="1",
        fanclub_name="c",
        media=[
            MediaFile("1", "https://fantia.jp/a.jpg", "10", "photo_gallery"),
            MediaFile("2", "https://fantia.jp/b.jpg", "10", "photo_gallery"),
            MediaFile("3", "https://fantia.jp/c.jpg", "10", "photo_gallery"),
        ],
    )
    try:
        with ArchiveDb(tmp_path) as db:
            downloader = PostDownloader(
                client, tmp_path, db, concurrency=2, check_remote_meta=False
            )
            planned = [
                ((m, tmp_path / f"{m.file_id}.jpg"), False) for m in info.media
            ]
            with pytest.raises(AuthenticationError):
                downloader._download_media(info, planned)
    finally:
        client.close()
