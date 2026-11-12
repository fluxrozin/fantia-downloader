"""オフラインビューワーの生成テスト。"""

from __future__ import annotations

import io
import json
import logging
import os
import re
from pathlib import Path

from PIL import Image

from fantia_downloader.archive_db import ArchiveDb
from fantia_downloader.downloader import PostDownloader
from fantia_downloader.viewer import (
    _ViewerProgress,
    classify_media,
    rebuild_fanclub_viewer,
)


def test_lead_body_is_first_and_system_files_are_omitted(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    post = fanclub / "post_20"
    post.mkdir(parents=True)
    (post / "metadata.json").write_text(
        json.dumps(
            {
                "title": "t",
                "posted_at": "Mon, 01 Jan 2024 00:00:00 +0900",
                "fanclub_name": "Club",
                "skipped_contents": [
                    {"content_id": "300", "status": "plan_only", "kind": "locked"}
                ],
                "contents": [
                    {
                        "content_id": "100",
                        "category": "photo_gallery",
                        "title": "gallery",
                        "files": [
                            {"file_id": "1", "local_filename": "100_1.png"},
                            {"file_id": "db", "local_filename": "Thumbs.db"},
                        ],
                    },
                    {
                        "content_id": "post-body",
                        "category": "blog",
                        "title": "post-body",
                        "text": "リード",
                        "files": [],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    Image.new("RGB", (20, 20), (10, 10, 10)).save(post / "100_1.png")
    (post / "Thumbs.db").write_bytes(b"db")
    rebuild_fanclub_viewer(fanclub)
    html = (fanclub / "index.html").read_text(encoding="utf-8")
    assert "Asia/Tokyo" in html
    assert "content-id" in html
    payload = _payload((fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8"))
    assert [item["content_id"] for item in payload["contents"]] == ["post-body", "100"]
    assert payload["contents"][0]["title"] == ""
    names = [item["name"] for item in payload["contents"][1]["files"]]
    assert names == ["100_1.png"]
    assert payload["skipped"]["items"] == [{"content_id": "300", "kind": "locked"}]


def test_represented_skip_is_not_counted_again(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    post = fanclub / "post_20"
    post.mkdir(parents=True)
    Image.new("RGB", (20, 20), (10, 10, 10)).save(post / "200_1.png")
    (post / "metadata.json").write_text(
        json.dumps(
            {
                "title": "t",
                "posted_at": "2024-01-01T00:00:00+09:00",
                "fanclub_name": "Club",
                "skipped_contents": [
                    {"content_id": "200", "status": "catchable", "kind": "locked", "title": "有料"},
                    {"content_id": "300", "status": "uncatchable", "kind": "locked"},
                ],
                "contents": [
                    {
                        "content_id": "200",
                        "category": "photo_gallery",
                        "title": "有料",
                        "visible_status": "catchable",
                        "kind": "locked",
                        "files": [
                            {
                                "file_id": "1",
                                "local_filename": "200_1.png",
                                "availability": "local_only",
                            }
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rebuild_fanclub_viewer(fanclub)
    payload = _payload((fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8"))
    assert payload["complete"] is False
    assert payload["skipped"]["locked"] == 1
    assert payload["skipped"]["items"] == [{"content_id": "300", "kind": "locked"}]
    assert [item["content_id"] for item in payload["contents"]] == ["200"]

    meta = json.loads((post / "metadata.json").read_text(encoding="utf-8"))
    meta["skipped_contents"] = [
        item for item in meta["skipped_contents"] if item["content_id"] != "300"
    ]
    (post / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    rebuild_fanclub_viewer(fanclub)
    payload = _payload((fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8"))
    assert payload["complete"] is True
    assert payload["skipped"]["locked"] == 0


def test_expired_title_is_kept_for_the_viewer(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    post = fanclub / "post_20"
    post.mkdir(parents=True)
    (post / "metadata.json").write_text(
        json.dumps(
            {
                "title": "t",
                "posted_at": "2024-01-01T00:00:00+09:00",
                "fanclub_name": "Club",
                "skipped_contents": [
                    {
                        "content_id": "80",
                        "status": "expired",
                        "kind": "expired",
                        "title": "夏の写真",
                    }
                ],
                "contents": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rebuild_fanclub_viewer(fanclub)
    payload = _payload((fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8"))
    assert payload["skipped"]["items"] == [
        {"content_id": "80", "kind": "expired", "title": "夏の写真"}
    ]
    html = (fanclub / "index.html").read_text(encoding="utf-8")
    assert "renderExpired" in html


def test_system_thumbnail_cache_is_omitted(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    post = fanclub / "post_20"
    post.mkdir(parents=True)
    (post / "Thumbs.db").write_bytes(b"db")
    (post / "metadata.json").write_text(
        json.dumps(
            {
                "title": "t",
                "posted_at": "2024-01-01T00:00:00+09:00",
                "fanclub_name": "Club",
                "skipped_contents": [],
                "contents": [
                    {
                        "content_id": "post-body",
                        "category": "blog",
                        "title": "",
                        "text": "本文",
                        "files": [],
                    },
                    {
                        "content_id": "Thumbs",
                        "category": "unknown",
                        "title": "",
                        "kind": "retained",
                        "files": [
                            {
                                "file_id": "Thumbs",
                                "local_filename": "Thumbs.db",
                                "availability": "local_only",
                            }
                        ],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rebuild_fanclub_viewer(fanclub)
    payload = _payload((fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8"))
    assert [item["content_id"] for item in payload["contents"]] == ["post-body"]


def test_classify_media() -> None:
    assert classify_media("a.jpg") == "image"
    assert classify_media("a.PNG") == "image"
    assert classify_media("clip.mp4") == "video"
    assert classify_media("clip.m4v") == "video"
    assert classify_media("clip.webm") == "video"
    assert classify_media("clip.mov") == "video_try"
    assert classify_media("clip.mkv") == "video_external"
    assert classify_media("clip.avi") == "video_external"
    assert classify_media("data.zip") == "file"


def test_catalog_keeps_tags_and_likes(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    meta = _write_post(
        fanclub,
        "20",
        title="tagged",
        posted_at="2024-01-01T00:00:00+09:00",
        fanclub_name="Club",
        text="本文",
        files=[("100_1.png", "image")],
    )
    payload = json.loads(meta.read_text(encoding="utf-8"))
    payload["tags"] = ["夏", "  ", "夏", 1]
    payload["likes_count"] = 12
    meta.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    bare = _write_post(
        fanclub,
        "21",
        title="bare",
        posted_at="2024-02-01T00:00:00+09:00",
        fanclub_name="Club",
        text="",
        files=[],
    )
    bare_payload = json.loads(bare.read_text(encoding="utf-8"))
    bare_payload["likes_count"] = True
    bare.write_text(json.dumps(bare_payload, ensure_ascii=False), encoding="utf-8")

    assert rebuild_fanclub_viewer(fanclub) == 2
    catalog = _catalog((fanclub / "index.html").read_text(encoding="utf-8"))
    by_id = {post["id"]: post for post in catalog["posts"]}
    assert by_id["20"]["tags"] == ["夏"]
    assert by_id["20"]["likes_count"] == 12
    assert by_id["21"]["tags"] == []
    assert by_id["21"]["likes_count"] is None
    html = (fanclub / "index.html").read_text(encoding="utf-8")
    assert "post.tags" in html
    assert "★" in html
    assert 'class="likes"' in html


def test_rebuild_writes_light_catalog_and_post_script(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    _write_post(
        fanclub,
        "20",
        title='hello </script><img alt="x">',
        posted_at="2020-01-02T00:00:00+09:00",
        fanclub_name="Club",
        text="本文 [image:1] です",
        files=[
            ("100_1.png", "image"),
            ("100_2.mp4", "video"),
            ("100_3.mov", "video"),
            ("100_4.mkv", "video"),
            ("100_5.zip", "file"),
        ],
    )
    _write_post(
        fanclub,
        "21",
        title="newer",
        posted_at="2024-03-12T00:00:00+09:00",
        fanclub_name='Club <b>&"q"',
        text="",
        files=[],
    )
    (fanclub / "viewer").mkdir()
    (fanclub / "viewer" / "post_99.js").write_text("stale", encoding="utf-8")
    thumb_orphan = fanclub / "viewer" / "thumbs" / "99"
    thumb_orphan.mkdir(parents=True)
    (thumb_orphan / "gone.jpg").write_bytes(b"x")

    assert rebuild_fanclub_viewer(fanclub) == 2

    html = (fanclub / "index.html").read_text(encoding="utf-8")
    assert "fetch(" not in html
    assert 'type="module"' not in html
    assert "<dialog" in html
    assert "<search>" in html
    assert 'id="row-tpl"' in html
    assert 'id="head-tpl"' in html
    assert 'src="viewer/vendor/viewer.min.js"' in html
    assert 'src="viewer/vendor/plyr.min.js"' in html
    assert "cdn.plyr.io" not in html
    assert "jsdelivr" not in html
    assert "https://fantia.jp/posts/" in html
    vendor = fanclub / "viewer" / "vendor"
    assert (vendor / "viewer.min.js").is_file()
    assert (vendor / "plyr.min.js").is_file()
    assert (vendor / "blank.mp4").is_file()
    assert "Club &lt;b&gt;&amp;&quot;q&quot;" in html
    catalog = _catalog(html)
    assert [post["id"] for post in catalog["posts"]] == ["21", "20"]
    older = catalog["posts"][1]
    assert older["images"] == 1
    assert older["videos"] == 3
    assert older["cover"] == "viewer/thumbs/20/100_1.jpg"
    assert older["text"] == "本文 です"
    assert "post_99.js" not in {path.name for path in (fanclub / "viewer").glob("post_*.js")}
    assert not thumb_orphan.exists()

    script = (fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8")
    assert "\\u003c/script" in script
    assert "<img" not in script
    payload = _payload(script)
    files = payload["contents"][0]["files"]
    by_name = {item["name"]: item for item in files}
    assert by_name["100_1.png"]["href"] == "post_20/100_1.png"
    assert by_name["100_1.png"]["kind"] == "image"
    assert by_name["100_1.png"]["thumb"] == "viewer/thumbs/20/100_1.jpg"
    assert by_name["100_1.png"]["width"] == 1000
    assert by_name["100_1.png"]["height"] == 800
    assert "width" not in by_name["100_2.mp4"]
    assert by_name["100_2.mp4"]["kind"] == "video"
    assert by_name["100_3.mov"]["kind"] == "video_try"
    assert by_name["100_4.mkv"]["kind"] == "video_external"
    assert by_name["100_5.zip"]["kind"] == "file"
    assert "url" not in by_name["100_1.png"]
    with Image.open(fanclub / "viewer" / "thumbs" / "20" / "100_1.jpg") as im:
        assert im.size == (480, 384)
    texts = json.loads((fanclub / "texts.json").read_text(encoding="utf-8"))
    assert [post["id"] for post in texts["posts"]] == ["21", "20"]
    assert texts["posts"][1]["contents"][0]["text"] == "本文 [image:1] です"


def test_texts_json_keeps_titles_and_catalog_searches_full_body(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    body = ("あ" * 100) + "\n検索語\n[image:9]\n続き"
    post = fanclub / "post_20"
    post.mkdir(parents=True)
    (post / "metadata.json").write_text(
        json.dumps(
            {
                "title": "投稿タイトル",
                "posted_at": "2024-03-12T00:00:00+09:00",
                "fanclub_name": "Club",
                "contents": [
                    {
                        "content_id": "100",
                        "category": "photo_gallery",
                        "title": "ギャラリー",
                        "text": "   ",
                        "files": [],
                    },
                    {
                        "content_id": "post-body",
                        "category": "blog",
                        "title": "post-body",
                        "text": body,
                        "files": [],
                    },
                    {
                        "content_id": "200",
                        "category": "file",
                        "title": "",
                        "text": "",
                        "files": [],
                    },
                    {
                        "content_id": "400",
                        "category": "blog",
                        "title": "",
                        "kind": "retained",
                        "text": "",
                        "files": [],
                    },
                ],
                "skipped_contents": [
                    {
                        "content_id": "100",
                        "status": "expired",
                        "kind": "expired",
                        "title": "重なり",
                    },
                    {
                        "content_id": "300",
                        "status": "expired",
                        "kind": "expired",
                        "title": "期間限定",
                    },
                    {"content_id": "301", "status": "plan_only", "kind": "locked"},
                    {
                        "content_id": "302",
                        "status": "",
                        "kind": "unknown",
                        "title": "post-body",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rebuild_fanclub_viewer(fanclub)
    html = (fanclub / "index.html").read_text(encoding="utf-8")
    assert "post.text" in html
    assert "post.snippet" not in html
    catalog = _catalog(html)
    search_text = catalog["posts"][0]["text"]
    assert "検索語" in search_text
    assert search_text.startswith("あ" * 100)
    assert "[image:" not in search_text
    saved = json.loads((fanclub / "texts.json").read_text(encoding="utf-8"))
    assert saved["fanclub_id"] == "10"
    assert saved["fanclub_name"] == "Club"
    contents = saved["posts"][0]["contents"]
    assert contents == [
        {"content_id": "post-body", "text": body},
        {"content_id": "100", "title": "ギャラリー"},
        {"content_id": "400", "kind": "retained"},
        {"content_id": "300", "title": "期間限定", "kind": "expired"},
        {"content_id": "301", "kind": "locked"},
        {"content_id": "302", "kind": "unknown"},
    ]


def test_texts_json_keeps_replaced_title_and_body(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    post = fanclub / "post_20"
    post.mkdir(parents=True)
    (post / "metadata.json").write_text(
        json.dumps(
            {
                "title": "新しい題",
                "title_history": [
                    {"title": "古い題", "recorded_at": "2026-01-01T00:00:00+00:00"}
                ],
                "posted_at": "2024-03-12T00:00:00+09:00",
                "fanclub_name": "Club",
                "contents": [
                    {
                        "content_id": "post-body",
                        "category": "blog",
                        "title": "",
                        "text": "新しい本文",
                        "revisions": [
                            {
                                "text": "古い本文の検索語",
                                "recorded_at": "2026-01-01T00:00:00+00:00",
                            }
                        ],
                        "files": [],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rebuild_fanclub_viewer(fanclub)
    html = (fanclub / "index.html").read_text(encoding="utf-8")
    assert "以前のタイトル" in html
    assert "以前の本文" in html
    catalog = _catalog(html)
    assert "古い本文の検索語" in catalog["posts"][0]["text"]
    assert "古い題" in catalog["posts"][0]["text"]
    payload = _payload((fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8"))
    assert payload["title_history"][0]["title"] == "古い題"
    assert payload["contents"][0]["revisions"][0]["text"] == "古い本文の検索語"
    saved = json.loads((fanclub / "texts.json").read_text(encoding="utf-8"))
    assert saved["posts"][0]["title_history"][0]["title"] == "古い題"
    assert saved["posts"][0]["contents"][0]["revisions"][0]["text"] == "古い本文の検索語"


def test_rebuild_skips_fresh_script_and_thumb(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    meta = _write_post(
        fanclub,
        "20",
        title="t",
        posted_at="2024-01-01T00:00:00+09:00",
        fanclub_name="Club",
        text="",
        files=[("100_1.png", "image")],
    )
    rebuild_fanclub_viewer(fanclub)
    script = fanclub / "viewer" / "post_20.js"
    thumb = fanclub / "viewer" / "thumbs" / "20" / "100_1.jpg"
    script.write_text(script.read_text(encoding="utf-8") + "/*keep*/\n", encoding="utf-8")
    os.utime(meta, (1_900_000_000, 1_900_000_000))
    os.utime(script, (2_000_000_000, 2_000_000_000))
    os.utime(thumb, (2_000_000_000, 2_000_000_000))
    source = fanclub / "post_20" / "100_1.png"
    os.utime(source, (1_900_000_000, 1_900_000_000))

    rebuild_fanclub_viewer(fanclub)

    assert script.read_text(encoding="utf-8").endswith("/*keep*/\n")
    assert script.stat().st_mtime == 2_000_000_000
    assert thumb.stat().st_mtime == 2_000_000_000


def test_unsafe_filename_is_omitted(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    post = fanclub / "post_20"
    post.mkdir(parents=True)
    (post / "metadata.json").write_text(
        json.dumps(
            {
                "title": "t",
                "posted_at": "2024-01-01T00:00:00+09:00",
                "fanclub_name": "Club",
                "contents": [
                    {
                        "content_id": "100",
                        "category": "file",
                        "files": [
                            {"file_id": "1", "local_filename": "../evil.jpg"},
                            {"file_id": "2", "local_filename": "ok.txt"},
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (post / "ok.txt").write_text("ok", encoding="utf-8")
    rebuild_fanclub_viewer(fanclub)
    payload = _payload((fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8"))
    names = [item["name"] for item in payload["contents"][0]["files"]]
    assert names == ["ok.txt"]
    assert not (tmp_path / "evil.jpg").exists()


def test_write_viewers_respects_dry_run(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    _write_post(
        fanclub,
        "20",
        title="t",
        posted_at="",
        fanclub_name="Club",
        text="",
        files=[],
    )
    with ArchiveDb(tmp_path) as db:
        dry = PostDownloader(client=None, output_dir=tmp_path, archive_db=db, dry_run=True)  # type: ignore[arg-type]
        dry.viewer_fanclub_ids.add("10")
        dry.write_viewers()
        assert not (fanclub / "index.html").exists()

        live = PostDownloader(client=None, output_dir=tmp_path, archive_db=db, dry_run=False)  # type: ignore[arg-type]
        live.viewer_fanclub_ids.add("10")
        live.write_viewers()
    assert (fanclub / "index.html").is_file()


def test_catalog_orders_by_parsed_datetime(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    _write_post(
        fanclub,
        "1",
        title="old",
        posted_at="Wed, 15 Jan 2020 00:00:00 +0900",
        fanclub_name="Club",
        text="",
        files=[],
    )
    _write_post(
        fanclub,
        "2",
        title="newer-small-id",
        posted_at="Mon, 01 Jan 2024 00:00:00 +0900",
        fanclub_name="Club",
        text="",
        files=[],
    )
    _write_post(
        fanclub,
        "9",
        title="newer-large-id",
        posted_at="Mon, 01 Jan 2024 00:00:00 +0900",
        fanclub_name="Club",
        text="",
        files=[],
    )
    _write_post(
        fanclub,
        "3",
        title="undated",
        posted_at="",
        fanclub_name="Club",
        text="",
        files=[],
    )
    rebuild_fanclub_viewer(fanclub)
    catalog = _catalog((fanclub / "index.html").read_text(encoding="utf-8"))
    assert [post["id"] for post in catalog["posts"]] == ["9", "2", "1", "3"]


def test_complete_requires_local_files_and_no_skips(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    post = fanclub / "post_7"
    post.mkdir(parents=True)
    Image.new("RGB", (8, 8), (1, 2, 3)).save(post / "100_1.png")
    (post / "200_2.txt").write_bytes(b"old")
    (post / "metadata.json").write_text(
        json.dumps(
            {
                "title": "full",
                "posted_at": "2024-01-01T00:00:00+09:00",
                "fanclub_name": "Club",
                "skipped_contents": [],
                "contents": [
                    {
                        "content_id": "post-body",
                        "category": "blog",
                        "kind": "visible",
                        "title": "",
                        "text": "本文",
                        "text_source": "current",
                        "files": [],
                    },
                    {
                        "content_id": "100",
                        "category": "photo_gallery",
                        "kind": "visible",
                        "title": "gallery",
                        "files": [{"file_id": "1", "local_filename": "100_1.png", "availability": "current"}],
                    },
                    {
                        "content_id": "200",
                        "category": "file",
                        "kind": "visible",
                        "title": "kept",
                        "text_source": "retained",
                        "text": "古い本文",
                        "files": [{"file_id": "2", "local_filename": "200_2.txt", "availability": "local_only"}],
                    },
                    {
                        "content_id": "300",
                        "category": "file",
                        "kind": "visible",
                        "title": "missing",
                        "files": [{"file_id": "3", "local_filename": "300_3.bin", "availability": "current"}],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rebuild_fanclub_viewer(fanclub)
    payload = _payload((fanclub / "viewer" / "post_7.js").read_text(encoding="utf-8"))
    assert all("complete" not in item for item in payload["contents"])
    assert payload["complete"] is False
    catalog = _catalog((fanclub / "index.html").read_text(encoding="utf-8"))
    assert catalog["posts"][0]["complete"] is False

    meta = json.loads((post / "metadata.json").read_text(encoding="utf-8"))
    meta["contents"] = [
        item for item in meta["contents"] if item["content_id"] != "300"
    ]
    (post / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    rebuild_fanclub_viewer(fanclub)
    payload = _payload((fanclub / "viewer" / "post_7.js").read_text(encoding="utf-8"))
    assert payload["complete"] is True
    assert "post-body" not in (fanclub / "index.html").read_text(encoding="utf-8").split("id=\"catalog\"")[0]


def test_video_thumb_falls_back_without_ffmpeg(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("fantia_downloader.viewer.shutil.which", lambda _name: None)
    fanclub = tmp_path / "fanclub_10"
    _write_post(
        fanclub,
        "20",
        title="clip",
        posted_at="2024-01-01T00:00:00+09:00",
        fanclub_name="Club",
        text="",
        files=[("100_2.mp4", "video")],
    )
    meta_path = fanclub / "post_20" / "metadata.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["skipped_contents"] = []
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    rebuild_fanclub_viewer(fanclub)
    html = (fanclub / "index.html").read_text(encoding="utf-8")
    assert 'id="theater-video"' in html
    assert "openVideo" in html
    catalog = _catalog(html)
    assert catalog["posts"][0]["cover"] is None
    assert catalog["posts"][0]["videos"] == 1
    payload = _payload((fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8"))
    video = payload["contents"][0]["files"][0]
    assert video["kind"] == "video"
    assert video["thumb"] is None
    assert "complete" not in payload["contents"][0]
    assert payload["complete"] is True
    assert not (fanclub / "viewer" / "thumbs" / "20").exists()


def test_video_thumb_writes_jpeg_via_ffmpeg(tmp_path: Path, monkeypatch) -> None:
    commands: list[list[str]] = []

    def fake_run(command, **_kwargs):
        commands.append(list(command))
        Path(command[-1]).write_bytes(b"\xff\xd8\xff\xd9")

        class Result:
            returncode = 0
            stderr = b""

        return Result()

    monkeypatch.setattr("fantia_downloader.viewer.shutil.which", lambda _name: "ffmpeg")
    monkeypatch.setattr("fantia_downloader.viewer.subprocess.run", fake_run)
    fanclub = tmp_path / "fanclub_10"
    _write_post(
        fanclub,
        "20",
        title="clip",
        posted_at="2024-01-01T00:00:00+09:00",
        fanclub_name="Club",
        text="",
        files=[("100_2.mp4", "video")],
    )
    rebuild_fanclub_viewer(fanclub)
    assert commands
    output = commands[0][-1]
    assert output.endswith("100_2.part.jpg")
    assert any("scale=trunc(iw/2)*2:trunc(ih/2)*2" in part for part in commands[0])
    payload = _payload((fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8"))
    catalog = _catalog((fanclub / "index.html").read_text(encoding="utf-8"))
    assert catalog["posts"][0]["video_cover"] is True
    assert payload["contents"][0]["files"][0]["thumb"] == "viewer/thumbs/20/100_2.jpg"
    assert (fanclub / "viewer" / "thumbs" / "20" / "100_2.jpg").is_file()
    assert not list((fanclub / "viewer" / "thumbs" / "20").glob("*.part.jpg"))


def test_duplicate_local_file_is_shown_once(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    post = fanclub / "post_20"
    post.mkdir(parents=True)
    (post / "6368224_LongVideo_0.mov").write_bytes(b"data")
    (post / "metadata.json").write_text(
        json.dumps(
            {
                "title": "clip",
                "posted_at": "2024-01-01T00:00:00+09:00",
                "fanclub_name": "Club",
                "skipped_contents": [],
                "contents": [
                    {
                        "content_id": "6368224",
                        "category": "file",
                        "kind": "visible",
                        "title": "動画",
                        "files": [
                            {
                                "file_id": "LongVideo",
                                "local_filename": "6368224_LongVideo_0.mov",
                                "availability": "local_only",
                            },
                            {
                                "file_id": "6368224",
                                "local_filename": "6368224_LongVideo_0.mov",
                                "availability": "current",
                            },
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rebuild_fanclub_viewer(fanclub)
    payload = _payload((fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8"))
    files = payload["contents"][0]["files"]
    assert [item["name"] for item in files] == ["6368224_LongVideo_0.mov"]
    assert files[0]["file_id"] == "6368224"
    catalog = _catalog((fanclub / "index.html").read_text(encoding="utf-8"))
    assert catalog["posts"][0]["videos"] == 1
    assert payload["complete"] is True


def test_media_rows_drop_same_file_alias() -> None:
    from fantia_downloader.migrate import _media_rows

    rows = _media_rows(
        {
            "contents": [
                {
                    "content_id": "6368224",
                    "category": "file",
                    "files": [
                        {
                            "file_id": "LongVideo",
                            "local_filename": "6368224_LongVideo_0.mov",
                            "availability": "local_only",
                        },
                        {
                            "file_id": "6368224",
                            "local_filename": "6368224_LongVideo_0.mov",
                            "availability": "current",
                        },
                    ],
                }
            ]
        }
    )
    assert [(row["file_id"], row["availability"]) for row in rows] == [
        ("6368224", "current")
    ]


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_viewer_progress_overwrites_one_line(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    for post_id in ("20", "21"):
        post = fanclub / f"post_{post_id}"
        post.mkdir(parents=True)
        (post / "metadata.json").write_text(
            json.dumps(
                {
                    "title": "t",
                    "posted_at": "2024-01-01T00:00:00+09:00",
                    "fanclub_name": "Club",
                    "contents": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    stream = _Tty()
    assert rebuild_fanclub_viewer(fanclub, progress_stream=stream) == 2
    text = stream.getvalue()
    assert "\n" not in text
    assert "ビューワー fanclub_10" in text
    assert "1/2" in text
    assert "2/2" in text
    assert "post_20" in text
    assert "post_21" in text
    assert "[#" in text
    assert text.endswith("\r")


def test_viewer_progress_logs_when_not_a_terminal(caplog) -> None:
    stream = io.StringIO()
    bar = _ViewerProgress("fanclub_10", 40, stream)
    with caplog.at_level(logging.INFO, logger="fantia_downloader.viewer"):
        with bar:
            for index in range(1, 41):
                bar.advance(str(index))
    assert stream.getvalue() == ""
    messages = [rec.message for rec in caplog.records]
    assert any("1/40" in message and "post_1" in message for message in messages)
    assert any("40/40" in message and "100%" in message for message in messages)
    assert len(messages) < 40


def test_viewer_progress_clears_before_a_log() -> None:
    stream = _Tty()
    bar = _ViewerProgress("fanclub_10", 2, stream)
    with bar:
        bar.advance("20")
        logging.getLogger("fantia_downloader.viewer").warning("サムネイルを作れなかった")
        drawn = stream.getvalue()
        assert drawn.endswith("\r")
        assert "post_20" in drawn
    assert stream.getvalue().endswith("\r")


def test_unchanged_post_skips_image_decode(tmp_path: Path, monkeypatch) -> None:
    fanclub = tmp_path / "fanclub_10"
    _write_post(
        fanclub,
        "20",
        title="photo",
        posted_at="2024-01-01T00:00:00+09:00",
        fanclub_name="Club",
        text="本文",
        files=[("100_1.png", "image"), ("100_2.mp4", "video")],
    )
    rebuild_fanclub_viewer(fanclub)
    calls: list[Path] = []

    def fake_pixels(path: Path):
        calls.append(path)
        return (1, 1)

    monkeypatch.setattr("fantia_downloader.viewer._image_pixels", fake_pixels)
    rebuild_fanclub_viewer(fanclub)
    assert calls == []
    payload = _payload((fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8"))
    image = payload["contents"][0]["files"][0]
    assert image["width"] == 1000
    catalog = _catalog((fanclub / "index.html").read_text(encoding="utf-8"))
    assert catalog["posts"][0]["video_cover"] is False
    assert catalog["posts"][0]["cover"] == "viewer/thumbs/20/100_1.jpg"
    html = (fanclub / "index.html").read_text(encoding="utf-8")
    assert "dataset.full" in html
    assert "releaseDetailObservers" in html
    assert "post.video_cover" in html


def test_newer_image_is_decoded_again(tmp_path: Path, monkeypatch) -> None:
    fanclub = tmp_path / "fanclub_10"
    _write_post(
        fanclub,
        "20",
        title="photo",
        posted_at="2024-01-01T00:00:00+09:00",
        fanclub_name="Club",
        text="",
        files=[("100_1.png", "image")],
    )
    rebuild_fanclub_viewer(fanclub)
    image = fanclub / "post_20" / "100_1.png"
    future = image.stat().st_mtime + 120
    os.utime(image, (future, future))
    calls: list[Path] = []
    monkeypatch.setattr(
        "fantia_downloader.viewer._image_pixels",
        lambda path: calls.append(path) or (4, 5),
    )
    rebuild_fanclub_viewer(fanclub)
    assert calls
    payload = _payload((fanclub / "viewer" / "post_20.js").read_text(encoding="utf-8"))
    assert payload["contents"][0]["files"][0]["width"] == 4


def test_progress_ignores_unreadable_metadata(tmp_path: Path) -> None:
    fanclub = tmp_path / "fanclub_10"
    _write_post(
        fanclub,
        "20",
        title="photo",
        posted_at="2024-01-01T00:00:00+09:00",
        fanclub_name="Club",
        text="",
        files=[],
    )
    broken = fanclub / "post_99"
    broken.mkdir()
    (broken / "metadata.json").write_text("{", encoding="utf-8")
    stream = _Tty()
    assert rebuild_fanclub_viewer(fanclub, progress_stream=stream) == 1
    text = stream.getvalue()
    assert "1/1" in text
    assert "2/2" not in text


def test_migrate_ignores_thumbs_db() -> None:
    from fantia_downloader.migrate import _parse_media_filename

    assert _parse_media_filename("Thumbs.db") is None
    assert _parse_media_filename("ehthumbs.db") is None
    assert _parse_media_filename("100_1.jpg") == ("100", "1")
    assert _parse_media_filename("6368224_LongVideo_0.mov") == ("6368224", "6368224")
    assert _parse_media_filename("6392390_VID_20250727170832033.mp4") == (
        "6392390",
        "6392390",
    )


def _write_post(
    fanclub: Path,
    post_id: str,
    *,
    title: str,
    posted_at: str,
    fanclub_name: str,
    text: str,
    files: list[tuple[str, str]],
) -> Path:
    post = fanclub / f"post_{post_id}"
    post.mkdir(parents=True, exist_ok=True)
    file_entries = []
    for name, kind in files:
        path = post / name
        if kind == "image":
            Image.new("RGB", (1000, 800), (180, 40, 40)).save(path)
        else:
            path.write_bytes(b"data")
        file_entries.append(
            {
                "file_id": Path(name).stem.split("_")[-1],
                "local_filename": name,
            }
        )
    content: dict = {
        "content_id": "100",
        "category": "blog" if text else "file",
        "title": "",
        "files": file_entries,
    }
    if text:
        content["text"] = text
    meta = post / "metadata.json"
    meta.write_text(
        json.dumps(
            {
                "post_id": post_id,
                "title": title,
                "posted_at": posted_at,
                "fanclub_id": "10",
                "fanclub_name": fanclub_name,
                "skipped_contents": [
                    {"content_id": "9", "status": "locked", "kind": "locked"}
                ],
                "contents": [content],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return meta


def _catalog(html: str) -> dict:
    match = re.search(
        r'<script id="catalog" type="application/json">(.*)</script>',
        html,
    )
    assert match is not None
    return json.loads(match.group(1))


def _payload(script: str) -> dict:
    line = script.splitlines()[2]
    raw = line.split("]=", 1)[1].removesuffix(";")
    return json.loads(raw)
