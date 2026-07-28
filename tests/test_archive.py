"""アーカイブ DB・migrate・verify のテスト。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from fantia_downloader.archive_db import (
    ArchiveDb,
    local_file_matches_record,
    stable_post_dir,
)
from fantia_downloader.client import FantiaClient, create_fantia_cookies
from fantia_downloader.downloader import PostDownloader
from fantia_downloader.migrate import migrate_output_tree
from fantia_downloader.models import MediaFile, PostInfo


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
    media = payload["media"][0]
    assert media["local_filename"] == "100_99.jpg"
    assert media["relative_path"] == "fanclub_10/post_20/100_99.jpg"
    assert media["url"] == "https://fantia.jp/uploads/photo/original/abc123.jpg"
    assert "sig=" not in media["url"]
