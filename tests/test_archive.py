"""アーカイブ DB・migrate・verify のテスト。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from fantia_downloader.archive_db import (
    ArchiveDb,
    local_file_matches_record,
    relative_to_output,
    stable_post_dir,
)
from fantia_downloader.client import FantiaClient, create_fantia_cookies
from fantia_downloader.downloader import PostDownloader
from fantia_downloader.migrate import migrate_output_tree
from fantia_downloader.models import (
    MediaFile,
    PostContent,
    PostInfo,
    SkippedContent,
    VisibilityKind,
)


def test_archive_db_roundtrip(tmp_path: Path) -> None:
    with ArchiveDb(tmp_path) as db:
        db.upsert_fanclub("10", "club")
        db.upsert_post(
            post_id="20",
            fanclub_id="10",
            title="hello",
            posted_at="t",
        )
        db.upsert_media_ok(
            post_id="20",
            content_id="100",
            file_id="1",
            category="photo_gallery",
            relative_path="fanclub_10/post_20/100_1.jpg",
            source_url="https://fantia.jp/a.jpg?token=secret",
            content_length=3,
            etag='"abc"',
            last_modified="Mon, 01 Jan 2024 00:00:00 GMT",
            sha256="deadbeef",
        )
        record = db.get_media("20", "100", "1")
        assert record is not None
        assert record.status == "ok"
        assert record.source_url == "https://fantia.jp/a.jpg"
        assert record.sha256 == "deadbeef"
        assert record.content_length == 3


def test_skip_when_db_ok_and_file_exists(tmp_path: Path) -> None:
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    dest = post_dir / "100_1.jpg"
    dest.write_bytes(b"abc")

    with ArchiveDb(tmp_path) as db:
        db.upsert_fanclub("10", "club")
        db.upsert_post(post_id="20", fanclub_id="10", title="t", posted_at="")
        db.upsert_media_ok(
            post_id="20",
            content_id="100",
            file_id="1",
            category="photo_gallery",
            relative_path="fanclub_10/post_20/100_1.jpg",
            source_url="https://fantia.jp/a.jpg",
            content_length=3,
            etag=None,
            last_modified=None,
            sha256=None,
        )
        downloader = PostDownloader(
            client=None,  # type: ignore[arg-type]
            output_dir=tmp_path,
            archive_db=db,
            dry_run=True,
            check_remote_meta=False,
        )
        info = PostInfo(
            post_id="20",
            title="t",
            posted_at="",
            fanclub_id="10",
            fanclub_name="club",
            media=[
                MediaFile("1", "https://fantia.jp/a.jpg", "100", "photo_gallery"),
            ],
        )
        planned = downloader._plan_media(info, post_dir)
        assert planned[0][1] is True
        assert downloader.stats.skipped_existing == 1


def test_redownload_when_file_deleted(tmp_path: Path) -> None:
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)

    with ArchiveDb(tmp_path) as db:
        db.upsert_fanclub("10", "club")
        db.upsert_post(post_id="20", fanclub_id="10", title="t", posted_at="")
        db.upsert_media_ok(
            post_id="20",
            content_id="100",
            file_id="1",
            category="photo_gallery",
            relative_path="fanclub_10/post_20/100_1.jpg",
            source_url="https://fantia.jp/a.jpg",
            content_length=3,
            etag=None,
            last_modified=None,
            sha256=None,
        )
        downloader = PostDownloader(
            client=None,  # type: ignore[arg-type]
            output_dir=tmp_path,
            archive_db=db,
            dry_run=True,
            check_remote_meta=False,
        )
        info = PostInfo(
            post_id="20",
            title="t",
            posted_at="",
            fanclub_id="10",
            fanclub_name="club",
            media=[
                MediaFile("1", "https://fantia.jp/a.jpg", "100", "photo_gallery"),
            ],
        )
        planned = downloader._plan_media(info, post_dir)
        assert planned[0][1] is False
        # dry_run では DB を更新しない
        record = db.get_media("20", "100", "1")
        assert record is not None
        assert record.status == "ok"


def test_title_change_keeps_stable_path(tmp_path: Path) -> None:
    info1 = PostInfo("20", "old", "", "10", "club")
    info2 = PostInfo("20", "new-title", "", "10", "club")
    with ArchiveDb(tmp_path) as db:
        downloader = PostDownloader(
            client=None,  # type: ignore[arg-type]
            output_dir=tmp_path,
            archive_db=db,
            dry_run=True,
            check_remote_meta=False,
        )
        assert downloader._post_dir(info1) == downloader._post_dir(info2)
        assert downloader._post_dir(info1) == tmp_path / "fanclub_10" / "post_20"


def test_download_stores_sha256_and_headers(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"hello",
            headers={
                "content-type": "image/jpeg",
                "content-length": "5",
                "etag": '"e1"',
                "last-modified": "Mon, 01 Jan 2024 00:00:00 GMT",
            },
        )

    transport = httpx.MockTransport(handler)
    client = FantiaClient("s", request_interval=0, max_retries=1)
    client._client = httpx.Client(
        base_url="https://fantia.jp",
        cookies=create_fantia_cookies("s"),
        transport=transport,
        follow_redirects=True,
    )
    info = PostInfo(
        post_id="20",
        title="t",
        posted_at="",
        fanclub_id="10",
        fanclub_name="club",
        media=[
            MediaFile("1", "https://fantia.jp/a.jpg", "100", "photo_gallery"),
        ],
    )
    try:
        with ArchiveDb(tmp_path) as db:
            db.upsert_fanclub("10", "club")
            db.upsert_post(post_id="20", fanclub_id="10", title="t", posted_at="")
            downloader = PostDownloader(
                client, tmp_path, db, concurrency=1, check_remote_meta=False
            )
            dest = stable_post_dir(tmp_path, "10", "20") / "100_1.jpg"
            dest.parent.mkdir(parents=True)
            downloader._download_one(info, info.media[0], dest)
            assert dest.read_bytes() == b"hello"
            record = db.get_media("20", "100", "1")
            assert record is not None
            assert record.sha256 is not None
            assert len(record.sha256) == 64
            assert record.etag == '"e1"'
            assert record.content_length == 5
    finally:
        client.close()


def test_download_not_modified_304(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("if-none-match") == '"e1"'
        return httpx.Response(304)

    transport = httpx.MockTransport(handler)
    client = FantiaClient("s", request_interval=0, max_retries=1)
    client._client = httpx.Client(
        base_url="https://fantia.jp",
        cookies=create_fantia_cookies("s"),
        transport=transport,
        follow_redirects=True,
    )
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    dest = post_dir / "100_1.jpg"
    dest.write_bytes(b"hello")
    info = PostInfo(
        post_id="20",
        title="t",
        posted_at="",
        fanclub_id="10",
        fanclub_name="club",
        media=[
            MediaFile("1", "https://fantia.jp/a.jpg", "100", "photo_gallery"),
        ],
    )
    try:
        with ArchiveDb(tmp_path) as db:
            db.upsert_fanclub("10", "club")
            db.upsert_post(post_id="20", fanclub_id="10", title="t", posted_at="")
            db.upsert_media_ok(
                post_id="20",
                content_id="100",
                file_id="1",
                category="photo_gallery",
                relative_path="fanclub_10/post_20/100_1.jpg",
                source_url="https://fantia.jp/a.jpg",
                content_length=5,
                etag='"e1"',
                last_modified=None,
                sha256=None,
            )
            downloader = PostDownloader(
                client, tmp_path, db, concurrency=1, check_remote_meta=False
            )
            downloader._download_one(info, info.media[0], dest)
            assert dest.read_bytes() == b"hello"
    finally:
        client.close()


def test_verify_detects_mismatch(tmp_path: Path) -> None:
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    dest = post_dir / "100_1.jpg"
    dest.write_bytes(b"hello")

    with ArchiveDb(tmp_path) as db:
        db.upsert_fanclub("10", "club")
        db.upsert_post(post_id="20", fanclub_id="10", title="t", posted_at="")
        db.upsert_media_ok(
            post_id="20",
            content_id="100",
            file_id="1",
            category="photo_gallery",
            relative_path="fanclub_10/post_20/100_1.jpg",
            source_url="https://fantia.jp/a.jpg",
            content_length=5,
            etag=None,
            last_modified=None,
            sha256="0" * 64,
        )
        downloader = PostDownloader(
            client=None,  # type: ignore[arg-type]
            output_dir=tmp_path,
            archive_db=db,
            dry_run=True,
            check_remote_meta=False,
        )
        downloader.verify_media()
        assert downloader.stats.verified_mismatch == 1


def test_migrate_legacy_layout(tmp_path: Path) -> None:
    legacy_post = tmp_path / "10_club" / "20_old title"
    legacy_post.mkdir(parents=True)
    media = legacy_post / "100_1.jpg"
    media.write_bytes(b"img")
    (legacy_post / "metadata.json").write_text(
        json.dumps(
            {
                "post_id": "20",
                "title": "old title",
                "fanclub_id": "10",
                "fanclub_name": "club",
                "media": [
                    {
                        "file_id": "1",
                        "content_id": "100",
                        "content_category": "photo_gallery",
                        "url": "https://fantia.jp/a.jpg?x=1",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    dry = migrate_output_tree(tmp_path, dry_run=True)
    assert dry.posts_moved == 1

    stats = migrate_output_tree(tmp_path, dry_run=False)
    assert stats.errors == 0
    dest = stable_post_dir(tmp_path, "10", "20")
    assert (dest / "100_1.jpg").is_file()
    assert not (tmp_path / "10_club" / "20_old title").exists()

    with ArchiveDb(tmp_path) as db:
        record = db.get_media("20", "100", "1")
        assert record is not None
        assert record.status == "ok"
        assert record.source_url == "https://fantia.jp/a.jpg"
        assert local_file_matches_record(tmp_path, record)

    payload = json.loads((dest / "metadata.json").read_text(encoding="utf-8"))
    assert "media" not in payload
    content = payload["contents"][0]
    assert content["content_id"] == "100"
    assert content["category"] == "photo_gallery"
    assert content["files"][0]["file_id"] == "1"
    assert content["files"][0]["url"] == "https://fantia.jp/a.jpg"
    assert content["files"][0]["relative_path"] == "fanclub_10/post_20/100_1.jpg"


def test_cli_migrate_dry_run(tmp_path: Path) -> None:
    from fantia_downloader.cli import main

    legacy_post = tmp_path / "1_c" / "2_t"
    legacy_post.mkdir(parents=True)
    (legacy_post / "10_1.jpg").write_bytes(b"x")
    assert main(["migrate", "-o", str(tmp_path), "--dry-run"]) == 0


def test_metadata_includes_local_filename(tmp_path: Path) -> None:
    import json

    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    info = PostInfo(
        post_id="20",
        title="t",
        posted_at="",
        fanclub_id="10",
        fanclub_name="club",
        media=[
            MediaFile(
                "99",
                "https://fantia.jp/uploads/photo/original/abc123.jpg?sig=1",
                "100",
                "photo_gallery",
            ),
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
        planned = downloader._plan_media(info, post_dir)
        downloader._write_metadata(post_dir, info, {"id": 20}, planned)

    payload = json.loads((post_dir / "metadata.json").read_text(encoding="utf-8"))
    assert "media" not in payload
    content = payload["contents"][0]
    assert content["content_id"] == "100"
    assert content["category"] == "photo_gallery"
    assert content["kind"] == "visible"
    media = content["files"][0]
    assert media["local_filename"] == "100_99.jpg"
    assert media["relative_path"] == "fanclub_10/post_20/100_99.jpg"
    assert media["url"] == "https://fantia.jp/uploads/photo/original/abc123.jpg"
    assert "sig=" not in media["url"]
    assert media["availability"] == "current"
    assert "content_id" not in media


def test_metadata_retains_local_only_media(tmp_path: Path) -> None:
    """権限喪失後も DB 上の取得済み media を metadata に残す。"""
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    locked_path = post_dir / "200_88.jpg"
    locked_path.write_bytes(b"locked-bytes")

    with ArchiveDb(tmp_path) as db:
        db.upsert_fanclub("10", "club")
        db.upsert_post(
            post_id="20",
            fanclub_id="10",
            title="t",
            posted_at="",
        )
        db.upsert_media_ok(
            post_id="20",
            content_id="200",
            file_id="88",
            category="photo_gallery",
            relative_path=relative_to_output(tmp_path, locked_path),
            source_url="https://fantia.jp/uploads/photo/original/paid.jpg?sig=1",
            content_length=len(b"locked-bytes"),
            etag=None,
            last_modified=None,
            sha256=None,
        )

        # いま visible なのは無料 content のみ
        info = PostInfo(
            post_id="20",
            title="t",
            posted_at="",
            fanclub_id="10",
            fanclub_name="club",
            media=[
                MediaFile(
                    "99",
                    "https://fantia.jp/uploads/photo/original/free.jpg",
                    "100",
                    "photo_gallery",
                ),
            ],
            skipped_contents=[
                SkippedContent("200", "uncatchable", VisibilityKind.LOCKED),
            ],
        )
        downloader = PostDownloader(
            client=None,  # type: ignore[arg-type]
            output_dir=tmp_path,
            archive_db=db,
            dry_run=True,
            check_remote_meta=False,
        )
        planned = downloader._plan_media(info, post_dir)
        downloader._write_metadata(post_dir, info, {"id": 20}, planned)

    payload = json.loads((post_dir / "metadata.json").read_text(encoding="utf-8"))
    assert payload["skipped_contents"] == []
    by_content = {c["content_id"]: c for c in payload["contents"]}
    assert by_content["100"]["files"][0]["availability"] == "current"
    retained_content = by_content["200"]
    assert retained_content["kind"] == "locked"
    assert retained_content["category"] == "photo_gallery"
    assert retained_content["visible_status"] == "uncatchable"
    retained = retained_content["files"][0]
    assert retained["availability"] == "local_only"
    assert retained["local_filename"] == "200_88.jpg"
    assert retained["relative_path"] == "fanclub_10/post_20/200_88.jpg"
    assert retained["url"] == "https://fantia.jp/uploads/photo/original/paid.jpg"
    assert "sig=" not in retained["url"]


def test_metadata_keeps_content_text(tmp_path: Path) -> None:
    """本文は contents に置き、見えなくなったあとも引き継ぐ。"""
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    media = MediaFile(
        "99",
        "https://fantia.jp/uploads/blog/99.jpg",
        "100",
        "blog",
    )
    visible = PostContent(
        content_id="100",
        category="blog",
        title="日記",
        visible_status="visible",
        kind=VisibilityKind.VISIBLE,
        text="hello\n[image:99]",
        media=[media],
    )

    def write(info: PostInfo) -> dict:
        with ArchiveDb(tmp_path) as db:
            downloader = PostDownloader(
                client=None,  # type: ignore[arg-type]
                output_dir=tmp_path,
                archive_db=db,
                dry_run=True,
                check_remote_meta=False,
            )
            planned = downloader._plan_media(info, post_dir)
            downloader._write_metadata(post_dir, info, {"id": 20}, planned)
        return json.loads((post_dir / "metadata.json").read_text(encoding="utf-8"))

    base = dict(
        post_id="20",
        title="t",
        posted_at="",
        fanclub_id="10",
        fanclub_name="club",
    )
    payload = write(
        PostInfo(
            **base,
            media=[media],
            contents=[visible],
            tags=["夏", "海"],
            likes_count=3,
        )
    )
    assert payload["tags"] == ["夏", "海"]
    assert payload["likes_count"] == 3
    content = payload["contents"][0]
    assert content["text"] == "hello\n[image:99]"
    assert content["text_source"] == "current"
    assert content["title"] == "日記"
    assert content["files"][0]["file_id"] == "99"
    assert payload["skipped_contents"] == []

    cleared = PostContent(
        content_id="100",
        category="blog",
        title="日記",
        visible_status="visible",
        kind=VisibilityKind.VISIBLE,
        text="",
        media=[media],
    )
    payload = write(PostInfo(**base, media=[media], contents=[cleared]))
    assert "text" not in payload["contents"][0]
    cleared_revision = payload["contents"][0]["revisions"][0]
    assert cleared_revision["title"] == "日記"
    assert cleared_revision["text"] == "hello\n[image:99]"
    assert cleared_revision["recorded_at"]

    payload = write(PostInfo(**base, media=[media], contents=[visible]))
    assert "revisions" not in payload["contents"][0]
    locked = PostInfo(
        **base,
        media=[],
        skipped_contents=[
            SkippedContent(
                "100",
                "uncatchable",
                VisibilityKind.LOCKED,
                category="blog",
                title="日記",
            )
        ],
    )
    payload = write(locked)
    content = payload["contents"][0]
    assert content["kind"] == "locked"
    assert content["text"] == "hello\n[image:99]"
    assert content["text_source"] == "retained"
    assert content["files"] == []
    assert content["title"] == "日記"
    assert payload["skipped_contents"] == []

    payload = write(PostInfo(**base))
    content = payload["contents"][0]
    assert content["kind"] == "retained"
    assert content["category"] == "blog"
    assert content["title"] == "日記"
    assert content["text"] == "hello\n[image:99]"
    assert content["text_source"] == "retained"
    assert payload["skipped_contents"] == []


def test_metadata_keeps_replaced_title_and_text(tmp_path: Path) -> None:
    """変わった投稿タイトルと本文だけを履歴に残す。"""
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    content = PostContent(
        content_id="post-body",
        category="blog",
        title="",
        visible_status="visible",
        kind=VisibilityKind.VISIBLE,
        text="最初の本文",
    )

    def write(info: PostInfo) -> dict:
        with ArchiveDb(tmp_path) as db:
            downloader = PostDownloader(
                client=None,  # type: ignore[arg-type]
                output_dir=tmp_path,
                archive_db=db,
                dry_run=True,
                check_remote_meta=False,
            )
            downloader._write_metadata(post_dir, info, {"id": 20}, [])
        return json.loads((post_dir / "metadata.json").read_text(encoding="utf-8"))

    base = dict(post_id="20", posted_at="", fanclub_id="10", fanclub_name="club")
    payload = write(PostInfo(**base, title="旧題", contents=[content]))
    assert "title_history" not in payload
    assert "revisions" not in payload["contents"][0]

    payload = write(PostInfo(**base, title="旧題", contents=[content]))
    assert "title_history" not in payload
    assert "revisions" not in payload["contents"][0]

    renamed = PostContent(
        content_id="post-body",
        category="blog",
        title="節",
        visible_status="visible",
        kind=VisibilityKind.VISIBLE,
        text="次の本文",
    )
    payload = write(PostInfo(**base, title="新題", contents=[renamed]))
    assert payload["title"] == "新題"
    assert payload["title_history"][0]["title"] == "旧題"
    assert payload["title_history"][0]["recorded_at"]
    revision = payload["contents"][0]["revisions"][0]
    assert revision["text"] == "最初の本文"
    assert "title" not in revision
    assert payload["contents"][0]["title"] == "節"
    assert payload["contents"][0]["text"] == "次の本文"

    payload = write(PostInfo(**base, title="新題", contents=[renamed]))
    assert len(payload["title_history"]) == 1
    assert len(payload["contents"][0]["revisions"]) == 1

    payload = write(PostInfo(**base, title="旧題", contents=[content]))
    assert [item["title"] for item in payload["title_history"]] == ["旧題", "新題"]
    assert payload["title"] == "旧題"
    assert [item["text"] for item in payload["contents"][0]["revisions"]] == [
        "最初の本文",
        "次の本文",
    ]
    assert "text" in payload["contents"][0]


def test_migrate_keeps_content_text(tmp_path: Path) -> None:
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    (post_dir / "100_9.jpg").write_bytes(b"img")
    (post_dir / "metadata.json").write_text(
        json.dumps(
            {
                "post_id": "20",
                "title": "t",
                "title_history": [
                    {"title": "旧題", "recorded_at": "2026-01-01T00:00:00+00:00"}
                ],
                "fanclub_id": "10",
                "fanclub_name": "club",
                "skipped_contents": [],
                "contents": [
                    {
                        "content_id": "100",
                        "category": "blog",
                        "title": "日記",
                        "visible_status": "visible",
                        "kind": "visible",
                        "text": "本文\n[image:9]",
                        "text_source": "current",
                        "revisions": [
                            {
                                "text": "古い本文",
                                "recorded_at": "2026-01-01T00:00:00+00:00",
                            }
                        ],
                        "files": [
                            {
                                "file_id": "9",
                                "url": "https://fantia.jp/a.jpg?x=1",
                            }
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    stats = migrate_output_tree(tmp_path, dry_run=False)
    assert stats.errors == 0
    payload = json.loads((post_dir / "metadata.json").read_text(encoding="utf-8"))
    assert "media" not in payload
    content = payload["contents"][0]
    assert content["text"] == "本文\n[image:9]"
    assert content["text_source"] == "current"
    assert content["title"] == "日記"
    assert content["revisions"][0]["text"] == "古い本文"
    assert payload["title_history"][0]["title"] == "旧題"
    assert content["files"][0]["relative_path"] == "fanclub_10/post_20/100_9.jpg"
    assert content["files"][0]["url"] == "https://fantia.jp/a.jpg"


def test_migrate_keeps_each_gallery_photo(tmp_path: Path) -> None:
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    for name in (
        "7905989_30989261.jpeg",
        "7905989_30989262.jpeg",
        "7905989_30989263.jpeg",
        "7905992_LongVideo_0.mov",
    ):
        (post_dir / name).write_bytes(name.encode())
    (post_dir / "metadata.json").write_text(
        json.dumps(
            {
                "post_id": "20",
                "title": "t",
                "fanclub_id": "10",
                "fanclub_name": "club",
                "skipped_contents": [],
                "contents": [
                    {
                        "content_id": "7905989",
                        "category": "photo_gallery",
                        "title": "さんぷる",
                        "visible_status": "visible",
                        "kind": "visible",
                        "files": [
                            {
                                "file_id": "30989261",
                                "url": "https://cc.fantia.jp/uploads/post_content_photo/file/30989261/a.jpeg",
                                "local_filename": "7905989_30989261.jpeg",
                                "availability": "current",
                            },
                            {
                                "file_id": "30989262",
                                "url": "https://cc.fantia.jp/uploads/post_content_photo/file/30989262/b.jpeg",
                                "local_filename": "7905989_30989261.jpeg",
                                "availability": "current",
                            },
                            {
                                "file_id": "30989263",
                                "url": "",
                                "local_filename": "7905989_30989261.jpeg",
                                "availability": "current",
                            },
                        ],
                    },
                    {
                        "content_id": "7905992",
                        "category": "file",
                        "title": "動画",
                        "visible_status": "visible",
                        "kind": "visible",
                        "files": [
                            {
                                "file_id": "7905992",
                                "url": "https://fantia.jp/posts/20/download/7905992",
                                "filename_hint": "LongVideo_0.mov",
                                "local_filename": "7905992_LongVideo_0.mov",
                                "availability": "current",
                            }
                        ],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    stats = migrate_output_tree(tmp_path, dry_run=False)
    assert stats.errors == 0
    payload = json.loads((post_dir / "metadata.json").read_text(encoding="utf-8"))
    gallery = payload["contents"][0]
    by_id = {item["file_id"]: item for item in gallery["files"]}
    assert set(by_id) == {"30989261", "30989262", "30989263"}
    assert by_id["30989261"]["local_filename"] == "7905989_30989261.jpeg"
    assert by_id["30989262"]["local_filename"] == "7905989_30989262.jpeg"
    assert by_id["30989263"]["local_filename"] == "7905989_30989263.jpeg"
    assert by_id["30989261"]["url"].endswith("/30989261/a.jpeg")
    assert by_id["30989262"]["url"].endswith("/30989262/b.jpeg")
    assert by_id["30989263"]["url"] == ""
    video = payload["contents"][1]
    assert video["files"][0]["local_filename"] == "7905992_LongVideo_0.mov"
    assert video["files"][0]["url"] == "https://fantia.jp/posts/20/download/7905992"

    again = migrate_output_tree(tmp_path, dry_run=False)
    assert again.errors == 0
    payload = json.loads((post_dir / "metadata.json").read_text(encoding="utf-8"))
    by_id = {item["file_id"]: item for item in payload["contents"][0]["files"]}
    assert by_id["30989262"]["local_filename"] == "7905989_30989262.jpeg"
    assert by_id["30989262"]["url"].endswith("/30989262/b.jpeg")
