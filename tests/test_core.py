"""ユニットテスト。"""

from __future__ import annotations

import json
from pathlib import Path

from fantia_downloader.crawler import _assert_list_page_structure, _extract_post_ids
from fantia_downloader.errors import StructureError
from fantia_downloader.extractor import classify_visibility, extract_post_info
from fantia_downloader.models import VisibilityKind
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


def test_cli_help() -> None:
    from fantia_downloader.cli import build_parser

    parser = build_parser()
    args = parser.parse_args(
        ["fanclub", "123", "--cookies-file", "cookies.txt", "-l", "5", "--dry-run"]
    )
    assert args.command == "fanclub"
    assert args.fanclub_id == "123"
    assert args.cookies_file.name == "cookies.txt"
    assert args.limit == 5
    assert args.dry_run is True
    assert args.concurrency == 2

    args2 = parser.parse_args(["post", "999", "--cookies-file", "cookies.txt"])
    assert args2.command == "post"
    assert args2.post_id == "999"
