"""SQLite アーカイブ索引。"""

from __future__ import annotations

import logging
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from fantia_downloader.util import redact_url

logger = logging.getLogger(__name__)

DB_FILENAME = "fantia-archive.sqlite"
SCHEMA_VERSION = 2

STATUS_OK = "ok"
STATUS_FAILED = "failed"
STATUS_PARTIAL = "partial"
STATUS_MISSING = "missing"
STATUS_CORRUPT = "corrupt"

JournalMode = str  # "wal" | "delete"
_META_OUTPUT_ROOT = "output_root"
_META_ARCHIVE_UUID = "archive_uuid"
_META_CREATED_AT = "created_at"
_ITER_FETCH_SIZE = 500


@dataclass(slots=True, frozen=True)
class MediaRecord:
    post_id: str
    content_id: str
    file_id: str
    category: str
    relative_path: str
    source_url: str | None
    content_length: int | None
    etag: str | None
    last_modified: str | None
    sha256: str | None
    status: str
    downloaded_at: str | None
    verified_at: str | None
    checked_at: str | None
    error: str | None


def archive_db_path(output_dir: Path) -> Path:
    return output_dir / DB_FILENAME


def fanclub_dir_name(fanclub_id: str) -> str:
    return f"fanclub_{fanclub_id}"


def post_dir_name(post_id: str) -> str:
    return f"post_{post_id}"


def stable_post_dir(output_dir: Path, fanclub_id: str, post_id: str) -> Path:
    return output_dir / fanclub_dir_name(fanclub_id) / post_dir_name(post_id)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def resolve_db_path(output_dir: Path, database: Path | None = None) -> Path:
    if database is not None:
        return database.expanduser()
    return archive_db_path(output_dir)


class ArchiveDb:
    """アーカイブ索引 SQLite。

    既定では output_dir/fantia-archive.sqlite。
    NAS 上のメディアと分ける場合は db_path をローカルに指定する。
    """

    def __init__(
        self,
        output_dir: Path,
        *,
        db_path: Path | None = None,
        journal_mode: JournalMode = "wal",
        readonly: bool = False,
    ) -> None:
        self._output_dir = output_dir
        self._path = resolve_db_path(output_dir, db_path)
        self._readonly = readonly
        self._journal_mode = journal_mode if journal_mode in {"wal", "delete"} else "wal"
        self._lock = threading.RLock()
        self._memory = False

        db_missing = readonly and not self._path.is_file()
        if db_missing:
            # dry-run で DB が無い場合はプロセス専用メモリ DB
            self._memory = True
            self._conn = sqlite3.connect(
                ":memory:",
                check_same_thread=False,
                isolation_level=None,
            )
        elif readonly:
            uri = self._path.resolve().as_uri() + "?mode=ro"
            self._conn = sqlite3.connect(
                uri,
                uri=True,
                check_same_thread=False,
                isolation_level=None,
            )
        else:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(
                self._path,
                check_same_thread=False,
                isolation_level=None,
            )

        self._conn.row_factory = sqlite3.Row

        if db_missing:
            self._configure_base()
            self._migrate_schema()
            self._conn.execute("PRAGMA query_only=ON")
        elif readonly:
            self._configure_readonly()
            self._assert_schema()
            self._assert_output_root()
        else:
            self._configure_writable()
            self._migrate_schema()
            self._assert_output_root()

    @property
    def path(self) -> Path:
        return self._path

    @property
    def readonly(self) -> bool:
        return self._readonly

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> ArchiveDb:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _configure_base(self) -> None:
        self._conn.execute("PRAGMA foreign_keys=ON")

    def _configure_readonly(self) -> None:
        self._configure_base()
        self._conn.execute("PRAGMA query_only=ON")

    def _configure_writable(self) -> None:
        self._configure_base()
        if self._journal_mode == "delete":
            self._conn.execute("PRAGMA journal_mode=DELETE")
            self._conn.execute("PRAGMA synchronous=FULL")
        else:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")

    def _assert_schema(self) -> None:
        row = self._conn.execute(
            "SELECT version FROM schema_version LIMIT 1"
        ).fetchone()
        if row is None:
            raise RuntimeError(f"schema_version が存在しない: {self._path}")
        version = int(row["version"])
        if version != SCHEMA_VERSION:
            raise RuntimeError(
                f"未対応の DB スキーマ version={version} "
                f"(期待={SCHEMA_VERSION}): {self._path}"
            )
        required = {"fanclub", "post", "media", "archive_meta"}
        names = {
            r["name"]
            for r in self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        missing = required - names
        if missing:
            raise RuntimeError(
                f"DB に必須テーブルが無い {sorted(missing)}: {self._path}"
            )

    def _assert_output_root(self) -> None:
        if self._memory:
            return
        stored = self.get_meta(_META_OUTPUT_ROOT)
        if stored is None:
            raise RuntimeError(f"DB に output_root が無い: {self._path}")
        current = str(self._output_dir.resolve())
        if Path(stored) != Path(current):
            raise RuntimeError(
                "DB が別の出力先に紐づいている。"
                f" DB={stored} current={current}"
            )

    def _migrate_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)"
            )
            row = cur.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
            if row is None:
                cur.executescript(_SCHEMA_SQL)
                cur.execute(
                    "INSERT INTO schema_version (version) VALUES (?)",
                    (SCHEMA_VERSION,),
                )
                self._init_archive_meta(cur)
                return

            version = int(row["version"])
            if version == 1:
                cur.executescript(_ARCHIVE_META_SQL)
                self._init_archive_meta(cur)
                cur.execute(
                    "UPDATE schema_version SET version=?",
                    (SCHEMA_VERSION,),
                )
                return
            if version != SCHEMA_VERSION:
                raise RuntimeError(
                    f"未対応の DB スキーマ version={version} "
                    f"(期待={SCHEMA_VERSION}): {self._path}"
                )
            # 既存 v2 でも meta 欠損なら補完（通常は不要）
            if self.get_meta(_META_OUTPUT_ROOT) is None and not self._readonly:
                self._init_archive_meta(cur)

    def _init_archive_meta(self, cur: sqlite3.Cursor) -> None:
        now = utc_now_iso()
        root = str(self._output_dir.resolve())
        cur.execute(
            """
            INSERT OR IGNORE INTO archive_meta (key, value) VALUES (?, ?)
            """,
            (_META_OUTPUT_ROOT, root),
        )
        cur.execute(
            """
            INSERT OR IGNORE INTO archive_meta (key, value) VALUES (?, ?)
            """,
            (_META_ARCHIVE_UUID, str(uuid.uuid4())),
        )
        cur.execute(
            """
            INSERT OR IGNORE INTO archive_meta (key, value) VALUES (?, ?)
            """,
            (_META_CREATED_AT, now),
        )

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            try:
                row = self._conn.execute(
                    "SELECT value FROM archive_meta WHERE key=?",
                    (key,),
                ).fetchone()
            except sqlite3.OperationalError:
                return None
        return str(row["value"]) if row else None

    def _ensure_writable(self) -> None:
        if self._readonly:
            raise RuntimeError("読み取り専用の ArchiveDb へ書き込めない")

    def upsert_fanclub(self, fanclub_id: str, name: str) -> None:
        self._ensure_writable()
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO fanclub (fanclub_id, name, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(fanclub_id) DO UPDATE SET
                    name=excluded.name,
                    updated_at=excluded.updated_at
                """,
                (fanclub_id, name, now),
            )

    def upsert_post(
        self,
        *,
        post_id: str,
        fanclub_id: str,
        title: str,
        posted_at: str,
    ) -> None:
        self._ensure_writable()
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO post (post_id, fanclub_id, title, posted_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(post_id) DO UPDATE SET
                    fanclub_id=excluded.fanclub_id,
                    title=excluded.title,
                    posted_at=excluded.posted_at,
                    updated_at=excluded.updated_at
                """,
                (post_id, fanclub_id, title, posted_at or None, now),
            )

    def get_media(
        self,
        post_id: str,
        content_id: str,
        file_id: str,
    ) -> MediaRecord | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM media
                WHERE post_id=? AND content_id=? AND file_id=?
                """,
                (post_id, content_id, file_id),
            ).fetchone()
        return _row_to_media(row) if row else None

    def iter_ok_media(
        self,
        *,
        fanclub_id: str | None = None,
        post_id: str | None = None,
        limit: int | None = None,
    ) -> Iterator[MediaRecord]:
        clauses = ["m.status = ?"]
        params: list[object] = [STATUS_OK]
        join = ""
        if fanclub_id is not None:
            join = "JOIN post p ON p.post_id = m.post_id"
            clauses.append("p.fanclub_id = ?")
            params.append(fanclub_id)
        if post_id is not None:
            clauses.append("m.post_id = ?")
            params.append(post_id)
        sql = f"SELECT m.* FROM media m {join} WHERE " + " AND ".join(clauses)
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)

        with self._lock:
            cursor = self._conn.execute(sql, params)
        while True:
            with self._lock:
                rows = cursor.fetchmany(_ITER_FETCH_SIZE)
            if not rows:
                break
            for row in rows:
                yield _row_to_media(row)

    def upsert_media_ok(
        self,
        *,
        post_id: str,
        content_id: str,
        file_id: str,
        category: str,
        relative_path: str,
        source_url: str | None,
        content_length: int | None,
        etag: str | None,
        last_modified: str | None,
        sha256: str | None,
    ) -> None:
        self._ensure_writable()
        now = utc_now_iso()
        redacted = redact_url(source_url) if source_url else None
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO media (
                    post_id, content_id, file_id, category, relative_path,
                    source_url, content_length, etag, last_modified, sha256,
                    status, downloaded_at, verified_at, checked_at, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL)
                ON CONFLICT(post_id, content_id, file_id) DO UPDATE SET
                    category=excluded.category,
                    relative_path=excluded.relative_path,
                    source_url=excluded.source_url,
                    content_length=excluded.content_length,
                    etag=excluded.etag,
                    last_modified=excluded.last_modified,
                    sha256=excluded.sha256,
                    status=excluded.status,
                    downloaded_at=excluded.downloaded_at,
                    verified_at=NULL,
                    checked_at=excluded.checked_at,
                    error=NULL
                """,
                (
                    post_id,
                    content_id,
                    file_id,
                    category,
                    relative_path,
                    redacted,
                    content_length,
                    etag,
                    last_modified,
                    sha256,
                    STATUS_OK,
                    now,
                    now,
                ),
            )

    def mark_media_failed(
        self,
        *,
        post_id: str,
        content_id: str,
        file_id: str,
        category: str,
        relative_path: str,
        source_url: str | None,
        error: str,
    ) -> None:
        self._ensure_writable()
        now = utc_now_iso()
        redacted = redact_url(source_url) if source_url else None
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO media (
                    post_id, content_id, file_id, category, relative_path,
                    source_url, content_length, etag, last_modified, sha256,
                    status, downloaded_at, verified_at, checked_at, error
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, ?, NULL, NULL, ?, ?)
                ON CONFLICT(post_id, content_id, file_id) DO UPDATE SET
                    category=excluded.category,
                    relative_path=excluded.relative_path,
                    source_url=excluded.source_url,
                    status=excluded.status,
                    checked_at=excluded.checked_at,
                    error=excluded.error
                """,
                (
                    post_id,
                    content_id,
                    file_id,
                    category,
                    relative_path,
                    redacted,
                    STATUS_FAILED,
                    now,
                    error[:500],
                ),
            )

    def mark_media_missing(
        self,
        post_id: str,
        content_id: str,
        file_id: str,
    ) -> None:
        self._ensure_writable()
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE media SET status=?, checked_at=?, error='file missing'
                WHERE post_id=? AND content_id=? AND file_id=?
                """,
                (STATUS_MISSING, now, post_id, content_id, file_id),
            )

    def mark_media_corrupt(
        self,
        post_id: str,
        content_id: str,
        file_id: str,
        reason: str,
    ) -> None:
        self._ensure_writable()
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE media SET status=?, checked_at=?, error=?
                WHERE post_id=? AND content_id=? AND file_id=?
                """,
                (STATUS_CORRUPT, now, reason[:500], post_id, content_id, file_id),
            )

    def touch_checked(
        self,
        post_id: str,
        content_id: str,
        file_id: str,
    ) -> None:
        self._ensure_writable()
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE media SET checked_at=?
                WHERE post_id=? AND content_id=? AND file_id=?
                """,
                (now, post_id, content_id, file_id),
            )

    def mark_verified(
        self,
        post_id: str,
        content_id: str,
        file_id: str,
        *,
        sha256: str | None = None,
    ) -> None:
        self._ensure_writable()
        now = utc_now_iso()
        with self._lock:
            if sha256 is not None:
                self._conn.execute(
                    """
                    UPDATE media SET verified_at=?, sha256=?, status=?
                    WHERE post_id=? AND content_id=? AND file_id=?
                    """,
                    (now, sha256, STATUS_OK, post_id, content_id, file_id),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE media SET verified_at=?
                    WHERE post_id=? AND content_id=? AND file_id=?
                    """,
                    (now, post_id, content_id, file_id),
                )


def local_file_matches_record(output_dir: Path, record: MediaRecord) -> bool:
    """DB ok レコードに対し、実ファイルがスキップ可能か判定する。"""
    if record.status != STATUS_OK or not record.relative_path:
        return False
    path = output_dir / record.relative_path
    if not path.is_file():
        return False
    size = path.stat().st_size
    if record.content_length is not None:
        return size == record.content_length
    return size > 0


def relative_to_output(output_dir: Path, path: Path) -> str:
    return path.resolve().relative_to(output_dir.resolve()).as_posix()


def _row_to_media(row: sqlite3.Row) -> MediaRecord:
    return MediaRecord(
        post_id=row["post_id"],
        content_id=row["content_id"],
        file_id=row["file_id"],
        category=row["category"],
        relative_path=row["relative_path"],
        source_url=row["source_url"],
        content_length=row["content_length"],
        etag=row["etag"],
        last_modified=row["last_modified"],
        sha256=row["sha256"],
        status=row["status"],
        downloaded_at=row["downloaded_at"],
        verified_at=row["verified_at"],
        checked_at=row["checked_at"],
        error=row["error"],
    )


_ARCHIVE_META_SQL = """
CREATE TABLE IF NOT EXISTS archive_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS fanclub (
  fanclub_id   TEXT PRIMARY KEY,
  name         TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS post (
  post_id      TEXT PRIMARY KEY,
  fanclub_id   TEXT NOT NULL REFERENCES fanclub(fanclub_id),
  title        TEXT NOT NULL,
  posted_at    TEXT,
  updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS media (
  post_id         TEXT NOT NULL,
  content_id      TEXT NOT NULL,
  file_id         TEXT NOT NULL,
  category        TEXT NOT NULL,
  relative_path   TEXT NOT NULL,
  source_url      TEXT,
  content_length  INTEGER,
  etag            TEXT,
  last_modified   TEXT,
  sha256          TEXT,
  status          TEXT NOT NULL,
  downloaded_at   TEXT,
  verified_at     TEXT,
  checked_at      TEXT,
  error           TEXT,
  PRIMARY KEY (post_id, content_id, file_id)
);

CREATE TABLE IF NOT EXISTS archive_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_post_fanclub ON post(fanclub_id, post_id);
CREATE INDEX IF NOT EXISTS idx_media_status ON media(status);
"""
