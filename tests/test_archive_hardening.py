"""アーカイブ健全性の回帰テスト。"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from fantia_downloader.archive_db import (
    STATUS_CORRUPT,
    STATUS_MISSING,
    ArchiveDb,
    stable_post_dir,
)
from fantia_downloader.client import FantiaClient, create_fantia_cookies
from fantia_downloader.downloader import PostDownloader
from fantia_downloader.errors import (
    AuthenticationError,
    PermanentDownloadError,
    RetryableDownloadError,
    StructureError,
)
from fantia_downloader.models import MediaFile, PostInfo
from fantia_downloader.util import require_numeric_id, validate_download_url


def test_missing_file_does_not_send_conditional_get(tmp_path: Path) -> None:
    """欠損時は If-None-Match を付けず 200 で再取得する。"""
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(
            200,
            content=b"restored",
            headers={"content-type": "image/jpeg", "content-length": "8"},
        )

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
    info = PostInfo("20", "t", "", "10", "c", media=[
        MediaFile("1", "https://fantia.jp/a.jpg", "100", "photo_gallery"),
    ])
    try:
        with ArchiveDb(tmp_path) as db:
            db.upsert_fanclub("10", "c")
            db.upsert_post(post_id="20", fanclub_id="10", title="t", posted_at="")
            db.upsert_media_ok(
                post_id="20",
                content_id="100",
                file_id="1",
                category="photo_gallery",
                relative_path="fanclub_10/post_20/100_1.jpg",
                source_url="https://fantia.jp/a.jpg",
                content_length=8,
                etag='"e1"',
                last_modified=None,
                sha256="old",
            )
            downloader = PostDownloader(
                client, tmp_path, db, concurrency=1, check_remote_meta=False
            )
            downloader._download_one(info, info.media[0], dest)
            assert dest.read_bytes() == b"restored"
            assert "if-none-match" not in {
                k.lower() for h in seen_headers for k in h
            }
            record = db.get_media("20", "100", "1")
            assert record is not None
            assert record.sha256 is not None
            assert record.sha256 != "old"
            assert record.verified_at is None
    finally:
        client.close()


def test_304_on_invalid_local_raises(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(304)

    transport = httpx.MockTransport(handler)
    client = FantiaClient("s", request_interval=0, max_retries=1)
    client._client = httpx.Client(
        base_url="https://fantia.jp",
        cookies=create_fantia_cookies("s"),
        transport=transport,
        follow_redirects=True,
    )
    # 壊れた実装を直接再現するため local_valid を強制的に True に見える record + 欠ファイル
    # 実際の _download_one は local_valid=False なので etag を送らない。
    # ここでは etag 付き呼び出しを client 経由で確認し、downloader のガードを単体で検証する。
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    dest = post_dir / "100_1.jpg"
    info = PostInfo("20", "t", "", "10", "c", media=[
        MediaFile("1", "https://fantia.jp/a.jpg", "100", "photo_gallery"),
    ])
    try:
        with ArchiveDb(tmp_path) as db:
            db.upsert_fanclub("10", "c")
            db.upsert_post(post_id="20", fanclub_id="10", title="t", posted_at="")
            # status ok だがファイル無し → local_valid False → 条件付きGET無し
            # 強制的に 304 を受けた場合のガードを試すため、レコードを作り dest 無しで
            # download_to_file に etag を渡す経路は _download_one が防ぐ。
            # 代わりに local_valid True 相当（ファイルあり・サイズ違い）を作る:
            dest.write_bytes(b"xx")  # size 2 != content_length 8
            db.upsert_media_ok(
                post_id="20",
                content_id="100",
                file_id="1",
                category="photo_gallery",
                relative_path="fanclub_10/post_20/100_1.jpg",
                source_url="https://fantia.jp/a.jpg",
                content_length=8,
                etag='"e1"',
                last_modified=None,
                sha256=None,
            )
            downloader = PostDownloader(
                client, tmp_path, db, concurrency=1, check_remote_meta=False
            )
            # size mismatch → local_valid False → no conditional; mock returns 304 anyway
            # if somehow 304 without conditional... our mock always 304.
            # Without If-None-Match server still returns 304 in this mock - downloader
            # still gets not_modified with local_valid False → should raise
            with pytest.raises(RetryableDownloadError, match="304"):
                downloader._download_one(info, info.media[0], dest)
    finally:
        client.close()


def test_upsert_clears_old_sha(tmp_path: Path) -> None:
    with ArchiveDb(tmp_path) as db:
        db.upsert_fanclub("1", "c")
        db.upsert_post(post_id="2", fanclub_id="1", title="t", posted_at="")
        db.upsert_media_ok(
            post_id="2",
            content_id="3",
            file_id="4",
            category="photo_gallery",
            relative_path="fanclub_1/post_2/3_4.jpg",
            source_url="https://fantia.jp/a.jpg",
            content_length=1,
            etag='"e"',
            last_modified=None,
            sha256="oldhash",
        )
        db.mark_verified("2", "3", "4", sha256="oldhash")
        db.upsert_media_ok(
            post_id="2",
            content_id="3",
            file_id="4",
            category="photo_gallery",
            relative_path="fanclub_1/post_2/3_4.jpg",
            source_url="https://fantia.jp/a.jpg",
            content_length=2,
            etag='"e2"',
            last_modified=None,
            sha256=None,
        )
        record = db.get_media("2", "3", "4")
        assert record is not None
        assert record.sha256 is None
        assert record.verified_at is None


def test_verify_marks_corrupt_and_reschedules(tmp_path: Path) -> None:
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    dest = post_dir / "100_1.jpg"
    dest.write_bytes(b"hello")

    with ArchiveDb(tmp_path) as db:
        db.upsert_fanclub("10", "c")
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
        record = db.get_media("20", "100", "1")
        assert record is not None
        assert record.status == STATUS_CORRUPT

        info = PostInfo(
            "20",
            "t",
            "",
            "10",
            "c",
            media=[MediaFile("1", "https://fantia.jp/a.jpg", "100", "photo_gallery")],
        )
        assert downloader._should_skip("20", info.media[0], dest, mutate_state=False) is False


def test_require_numeric_ids() -> None:
    assert require_numeric_id("123", "post.id") == "123"
    with pytest.raises(StructureError):
        require_numeric_id("../../outside", "fanclub.id")


def test_reject_http_and_private_hosts() -> None:
    with pytest.raises(PermanentDownloadError):
        validate_download_url("http://fantia.jp/a.jpg")
    with pytest.raises(PermanentDownloadError):
        validate_download_url("https://127.0.0.1/a.jpg")
    validate_download_url("https://fantia.jp/a.jpg")


def test_media_key_collision(tmp_path: Path) -> None:
    info = PostInfo(
        "20",
        "t",
        "",
        "10",
        "c",
        media=[
            MediaFile("1", "https://fantia.jp/a.jpg", "100", "photo_gallery"),
            MediaFile("1", "https://fantia.jp/a.png", "100", "photo_gallery"),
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
        with pytest.raises(StructureError, match="content_id=100"):
            downloader._plan_media(info, tmp_path / "p")


def test_dry_run_does_not_mutate_db(tmp_path: Path) -> None:
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    # ファイル欠損
    with ArchiveDb(tmp_path) as db:
        db.upsert_fanclub("10", "c")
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
            "20",
            "t",
            "",
            "10",
            "c",
            media=[MediaFile("1", "https://fantia.jp/a.jpg", "100", "photo_gallery")],
        )
        downloader._plan_media(info, post_dir)
        record = db.get_media("20", "100", "1")
        assert record is not None
        assert record.status != STATUS_MISSING
        assert record.status == "ok"


def test_head_401_raises(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="no")

    transport = httpx.MockTransport(handler)
    client = FantiaClient("s", request_interval=0, max_retries=1)
    client._client = httpx.Client(
        base_url="https://fantia.jp",
        cookies=create_fantia_cookies("s"),
        transport=transport,
        follow_redirects=True,
    )
    try:
        with pytest.raises(AuthenticationError):
            client.probe_media_headers("https://fantia.jp/a.jpg")
    finally:
        client.close()


def test_config_rejects_bool_as_int(tmp_path: Path) -> None:
    from fantia_downloader.config import load_config

    path = tmp_path / "c.toml"
    path.write_text("concurrency = true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="整数"):
        load_config(path)


def test_browser_profile_rejected_before_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    from fantia_downloader.browser_cookies import load_session_id_from_browser

    monkeypatch.setitem(sys.modules, "rookiepy", None)
    # ImportError path shouldn't be reached for firefox:profile
    with pytest.raises(ValueError, match="Chromium"):
        load_session_id_from_browser("firefox:default-release")


def test_redirect_to_http_rejected(tmp_path: Path) -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path == "/start":
            return httpx.Response(
                302,
                headers={"location": "http://cdn.example/file.jpg"},
            )
        return httpx.Response(200, content=b"abc", headers={"content-type": "image/jpeg"})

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
        with pytest.raises(PermanentDownloadError, match="HTTPS"):
            client.download_to_file("https://fantia.jp/start", dest)
        assert not dest.exists()
        assert seen_urls == ["https://fantia.jp/start"]
    finally:
        client.close()


def test_redirect_to_private_host_not_requested(tmp_path: Path) -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path == "/start":
            return httpx.Response(
                302,
                headers={"location": "https://127.0.0.1/private"},
            )
        return httpx.Response(200, content=b"secret")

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
        with pytest.raises(PermanentDownloadError, match="内部向け"):
            client.download_to_file("https://fantia.jp/start", dest)
        assert seen_urls == ["https://fantia.jp/start"]
        assert not dest.exists()
    finally:
        client.close()


def test_readonly_dry_run_without_database(tmp_path: Path) -> None:
    with ArchiveDb(tmp_path, readonly=True) as db:
        assert db.readonly
        assert db.get_media("1", "2", "3") is None
    assert not (tmp_path / "fantia-archive.sqlite").exists()


def test_changed_source_url_reschedules_same_media_id(tmp_path: Path) -> None:
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    dest = post_dir / "100_1.jpg"
    dest.write_bytes(b"old-bytes")
    with ArchiveDb(tmp_path) as db:
        db.upsert_fanclub("10", "c")
        db.upsert_post(post_id="20", fanclub_id="10", title="t", posted_at="")
        db.upsert_media_ok(
            post_id="20",
            content_id="100",
            file_id="1",
            category="photo_gallery",
            relative_path="fanclub_10/post_20/100_1.jpg",
            source_url="https://fantia.jp/old.jpg",
            content_length=9,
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
        media = MediaFile(
            "1", "https://fantia.jp/new.jpg", "100", "photo_gallery"
        )
        assert downloader._should_skip("20", media, dest, mutate_state=False) is False


def test_local_oserror_is_not_http_retried(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(
            200,
            content=b"abc",
            headers={"content-type": "image/jpeg", "content-length": "3"},
        )

    transport = httpx.MockTransport(handler)
    client = FantiaClient("s", request_interval=0, max_retries=3)
    client._client = httpx.Client(
        base_url="https://fantia.jp",
        cookies=create_fantia_cookies("s"),
        transport=transport,
        follow_redirects=True,
    )
    # 保存先の親をファイルにして mkdir を失敗させる
    blocker = tmp_path / "blocked"
    blocker.write_bytes(b"x")
    dest = blocker / "out.jpg"
    try:
        with pytest.raises(OSError):
            client.download_to_file("https://fantia.jp/a.jpg", dest)
        assert calls["n"] == 1
    finally:
        client.close()


def test_database_rejects_different_output_root(tmp_path: Path) -> None:
    db_path = tmp_path / "shared.sqlite"
    out_a = tmp_path / "a"
    out_b = tmp_path / "b"
    out_a.mkdir()
    out_b.mkdir()
    with ArchiveDb(out_a, db_path=db_path) as db:
        db.upsert_fanclub("1", "c")
    with pytest.raises(RuntimeError, match="別の出力先"):
        ArchiveDb(out_b, db_path=db_path)


def test_readonly_rejects_unknown_schema_version(tmp_path: Path) -> None:
    import sqlite3

    db_file = tmp_path / "fantia-archive.sqlite"
    conn = sqlite3.connect(db_file)
    conn.executescript(
        """
        CREATE TABLE schema_version (version INTEGER NOT NULL);
        INSERT INTO schema_version (version) VALUES (999);
        CREATE TABLE media (
          post_id TEXT, content_id TEXT, file_id TEXT,
          category TEXT, relative_path TEXT, status TEXT,
          PRIMARY KEY (post_id, content_id, file_id)
        );
        """
    )
    conn.close()
    with pytest.raises(RuntimeError, match="未対応"):
        ArchiveDb(tmp_path, readonly=True)


def test_head_429_retries_and_honors_retry_after(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(
            200,
            headers={
                "etag": '"e"',
                "content-length": "3",
                "content-type": "image/jpeg",
            },
        )

    transport = httpx.MockTransport(handler)
    client = FantiaClient("s", request_interval=0, max_retries=3)
    client._client = httpx.Client(
        base_url="https://fantia.jp",
        cookies=create_fantia_cookies("s"),
        transport=transport,
        follow_redirects=True,
    )
    try:
        headers = client.probe_media_headers("https://fantia.jp/a.jpg")
        assert headers is not None
        assert headers.get("etag") == '"e"'
        assert calls["n"] == 2
    finally:
        client.close()


def test_output_lock_second_process_fails(tmp_path: Path) -> None:
    from fantia_downloader.output_lock import OutputLock, OutputLockError

    with OutputLock(tmp_path):
        with pytest.raises(OutputLockError):
            with OutputLock(tmp_path):
                pass
    with OutputLock(tmp_path):
        pass


def test_migrate_rejects_metadata_fanclub_path_traversal(tmp_path: Path) -> None:
    import json

    from fantia_downloader.migrate import migrate_output_tree

    legacy = tmp_path / "10_club" / "20_title"
    legacy.mkdir(parents=True)
    (legacy / "100_1.jpg").write_bytes(b"img")
    (legacy / "metadata.json").write_text(
        json.dumps(
            {
                "fanclub_id": "../../../escaped",
                "post_id": "20",
                "title": "t",
                "media": [],
            }
        ),
        encoding="utf-8",
    )
    stats = migrate_output_tree(tmp_path, dry_run=False)
    assert stats.errors >= 1
    assert not (tmp_path.parent / "escaped").exists()


def test_migrate_uses_configured_database(tmp_path: Path) -> None:
    import json

    from fantia_downloader.migrate import migrate_output_tree

    out = tmp_path / "media"
    db_path = tmp_path / "local" / "archive.sqlite"
    legacy = out / "10_club" / "20_title"
    legacy.mkdir(parents=True)
    (legacy / "100_1.jpg").write_bytes(b"img")
    (legacy / "metadata.json").write_text(
        json.dumps(
            {
                "fanclub_id": "10",
                "post_id": "20",
                "title": "t",
                "media": [
                    {
                        "content_id": "100",
                        "file_id": "1",
                        "content_category": "photo_gallery",
                        "url": "https://fantia.jp/a.jpg",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    stats = migrate_output_tree(out, db_path=db_path, dry_run=False)
    assert stats.errors == 0
    assert db_path.is_file()
    assert not (out / "fantia-archive.sqlite").exists()
    with ArchiveDb(out, db_path=db_path) as db:
        assert db.get_media("20", "100", "1") is not None


def test_verify_fills_missing_sha256(tmp_path: Path) -> None:
    post_dir = stable_post_dir(tmp_path, "10", "20")
    post_dir.mkdir(parents=True)
    dest = post_dir / "100_1.jpg"
    dest.write_bytes(b"abc")
    with ArchiveDb(tmp_path) as db:
        db.upsert_fanclub("10", "c")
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
        )
        downloader.verify_media()
        record = db.get_media("20", "100", "1")
        assert record is not None
        assert record.sha256 is not None
        assert downloader.stats.verified_ok == 1
