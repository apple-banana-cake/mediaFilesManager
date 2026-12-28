"""数据库访问层：所有 SQL 只出现在这里。"""

import datetime
import hashlib
import json
import os
import random
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from . import group_files, paths
from .media_time import normalize_published_at
from .tag_search import matches_spelling, spelling_query

_STANDALONE_TYPE_PARAMS = ','.join('?' for _ in group_files.STANDALONE_TYPES)


class ThumbnailCache:
    """Disposable, versioned sidecar. Each scan owns one connection, never the library lock."""
    limit = 50000

    def __init__(self, library_path):
        library = Path(library_path)
        self.path = library.with_name(library.name + ".thumb-index.sqlite3")
        self.conn = None
        self._room = 0

    def __enter__(self):
        try:
            if self.path.is_symlink() or self.path.resolve().parent != self.path.parent.resolve():
                return self
            self.conn = sqlite3.connect(self.path, timeout=.25)
            with self.conn:
                self.conn.execute("PRAGMA trusted_schema=OFF")
                self.conn.execute("PRAGMA page_size=8192")
                self.conn.execute("""CREATE TABLE IF NOT EXISTS sample (
                    id INTEGER PRIMARY KEY, stamp INTEGER, size INTEGER, created INTEGER,
                    version INTEGER, vector BLOB, pixels BLOB)""")
        except (OSError, sqlite3.Error, RuntimeError):
            self.close()
        return self

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def __exit__(self, *exc):
        self.close()

    def fetch(self, ids, column):
        if not self.conn or not ids:
            return {}
        field = {"vector": "vector", "pixels": "pixels", "present": "1"}[column]
        try:
            rows = self.conn.execute(
                f"SELECT id,stamp,size,created,{field} FROM sample WHERE version=1 "
                f"AND length(vector)=400 AND length(pixels)=1728 AND id IN ({','.join('?'*len(ids))})", ids)
            return {r[0]: (r[1:4], r[4]) for r in rows}
        except sqlite3.Error:
            self.close()
            return {}

    def save(self, batch):
        if not self.conn or not batch:
            return
        try:
            with self.conn:
                self.conn.executemany("INSERT OR REPLACE INTO sample VALUES(?,?,?,?,1,?,?)", batch)
                self._room -= len(batch)
                if self._room >= 0:
                    return
                excess = self.conn.execute("SELECT count(*) FROM sample").fetchone()[0] - self.limit
                self._room = max(0, -excess)
                if excess > 0:
                    self.conn.execute("DELETE FROM sample WHERE id IN (SELECT id FROM sample ORDER BY id LIMIT ?)", (excess,))
        except (sqlite3.Error, OverflowError):
            self.close()  # Read-only, busy, damaged or full disk. Results still come from thumbnails.

    def discard_removed(self, active):
        if self.conn:
            try:
                with self.conn:
                    obsolete = [r for r in self.conn.execute("SELECT id FROM sample LIMIT ?", (self.limit,))
                                if r[0] not in active]
                    self.conn.executemany("DELETE FROM sample WHERE id=?", obsolete)
            except sqlite3.Error:
                self.close()


class AITagCache:
    """Disposable derived results kept outside library snapshots."""
    max_entries = 2048
    max_bytes = 16 * 1024**2

    def __init__(self, library_path):
        library = Path(library_path)
        self.path = library.with_name(library.name + ".ai-cache.sqlite3")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=1)) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS result (digest TEXT PRIMARY KEY, payload BLOB NOT NULL, used INTEGER NOT NULL)")
            yield conn

    def get(self, key, validate=None):
        try:
            if self.path.is_file():
                with self.connection() as conn:
                    row = conn.execute("SELECT payload FROM result WHERE digest=? AND length(payload)<=?", (key, self.max_bytes)).fetchone()
                    if row:
                        value = json.loads(row[0])
                        if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
                            return None
                        if validate is not None:
                            valid = validate(value)
                        else:
                            valid = all(all(isinstance(v.get(k), str) for k in ("name", "category", "reason", "target"))
                                        and v.get("action") in ("add", "move", "remove", "alias") for v in value)
                        if valid:
                            conn.execute("UPDATE result SET used=? WHERE digest=?", (time.time_ns(), key))
                            return value
        except (OSError, sqlite3.Error, TypeError, ValueError, RecursionError):
            pass  # The derived cache is optional; the library remains usable.
        return None

    def put(self, key, result):
        payload = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()
        try:
            with self.connection() as conn:
                if len(payload) > self.max_bytes:
                    conn.execute("DELETE FROM result WHERE digest=?", (key,))
                    return
                conn.execute("INSERT OR REPLACE INTO result VALUES(?,?,?)", (key, payload, time.time_ns()))
                count, size = conn.execute("SELECT count(*),sum(length(payload)) FROM result").fetchone()
                if count > self.max_entries or size > self.max_bytes:
                    evicted = []
                    for old, length in conn.execute("SELECT digest,length(payload) FROM result ORDER BY used,rowid"):
                        evicted.append((old,))
                        count -= 1
                        size -= length
                        if count <= self.max_entries and size <= self.max_bytes:
                            break
                    conn.executemany("DELETE FROM result WHERE digest=?", evicted)
        except (OSError, sqlite3.Error):
            pass

# A reimport can give the same work a new ID and path, or reuse its compressed copy.
_ARCHIVED_MEDIA_ABSENT = """
    NOT EXISTS (SELECT 1 FROM media m
        WHERE m.id = json_extract(a.payload,'$.media.id')
           OR m.sha256 IN (NULLIF(json_extract(a.payload,'$.media.sha256'),''), NULLIF(json_extract(a.payload,'$.media.lossy_sha256'),''))
           OR m.lossy_sha256 IN (NULLIF(json_extract(a.payload,'$.media.sha256'),''), NULLIF(json_extract(a.payload,'$.media.lossy_sha256'),''))
           OR (m.rel_path = json_extract(a.payload,'$.media.rel_path') COLLATE NOCASE
               AND (NULLIF(m.sha256,'') IS NULL OR NULLIF(json_extract(a.payload,'$.media.sha256'),'') IS NULL)))
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS media (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    file_name     TEXT NOT NULL,
    rel_path      TEXT NOT NULL UNIQUE,
    original_name TEXT NOT NULL,
    alias         TEXT,
    media_type    TEXT NOT NULL,
    file_size     INTEGER,
    width         INTEGER,
    height        INTEGER,
    duration      REAL,
    phash         TEXT,
    imported_at   TEXT NOT NULL,
    missing       INTEGER NOT NULL DEFAULT 0,
    group_id      INTEGER,
    cover_media_id INTEGER,
    cover_hidden   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS inspiration_board (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE, revision INTEGER NOT NULL DEFAULT 1,
    cards TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reading_position (
    slot INTEGER PRIMARY KEY CHECK(slot=1),
    media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    member INTEGER REFERENCES media(id) ON DELETE CASCADE,
    mode TEXT NOT NULL, seconds REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS video_mark (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    seconds REAL NOT NULL, label TEXT NOT NULL, notes TEXT NOT NULL, favorite INTEGER NOT NULL,
    UNIQUE(media_id,seconds)
);
CREATE TABLE IF NOT EXISTS organize_later (
    media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
    added TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tool_history (
    media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
    steps TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tool_origin (
    result_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    PRIMARY KEY(result_id,source_id), CHECK(result_id<>source_id)
);
CREATE INDEX IF NOT EXISTS origin_reverse ON tool_origin(source_id);
CREATE TABLE IF NOT EXISTS image_version (
    media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
    family TEXT NOT NULL, preferred INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS version_family ON image_version(family, preferred DESC, media_id);
CREATE UNIQUE INDEX IF NOT EXISTS version_primary ON image_version(family) WHERE preferred=1;
CREATE TABLE IF NOT EXISTS different_image (
    first_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    second_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    PRIMARY KEY(first_id,second_id), CHECK(first_id < second_id)
);
CREATE INDEX IF NOT EXISTS different_reverse ON different_image(second_id);
CREATE TABLE IF NOT EXISTS storage_check (
    media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL,
    policy_key TEXT NOT NULL,
    allocated_bytes INTEGER,
    file_identity TEXT
);
CREATE TABLE IF NOT EXISTS library_revision (
    id INTEGER PRIMARY KEY CHECK(id = 1), revision INTEGER NOT NULL
);
INSERT OR IGNORE INTO library_revision VALUES (1, 0);
CREATE TABLE IF NOT EXISTS group_folder (
    group_id INTEGER PRIMARY KEY, label TEXT NOT NULL, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nested INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS pending_group_cover (
    group_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE
);
-- A restored copy may reuse its old path and even a previously clear missing flag.
CREATE TRIGGER IF NOT EXISTS invalidate_storage_check
AFTER UPDATE OF missing, rel_path ON media
BEGIN
    DELETE FROM storage_check WHERE media_id = NEW.id;
END;

CREATE TABLE IF NOT EXISTS site_icon (
    host TEXT PRIMARY KEY, content BLOB, mime TEXT, status TEXT NOT NULL DEFAULT 'pending'
);
CREATE INDEX IF NOT EXISTS idx_site_icon_status ON site_icon(status);
CREATE TABLE IF NOT EXISTS capture_member (
    work_key TEXT NOT NULL, position INTEGER NOT NULL, total INTEGER NOT NULL,
    media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    PRIMARY KEY(work_key, position)
);
CREATE INDEX IF NOT EXISTS idx_capture_member_media ON capture_member(media_id);
CREATE TABLE IF NOT EXISTS media_link (
    media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    url TEXT NOT NULL, alias TEXT NOT NULL DEFAULT '', host TEXT, PRIMARY KEY(media_id,url)
);
CREATE TABLE IF NOT EXISTS author_link (
    author_id INTEGER NOT NULL REFERENCES author(id) ON DELETE CASCADE,
    url TEXT NOT NULL, alias TEXT NOT NULL DEFAULT '', host TEXT, PRIMARY KEY(author_id,url)
);
CREATE TABLE IF NOT EXISTS author_avatar (
    author_id INTEGER PRIMARY KEY REFERENCES author(id) ON DELETE CASCADE,
    content BLOB NOT NULL, mime TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS record_archive (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    file_trashed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS smart_collection (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    spec TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS import_batch (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    result TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS category (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    name  TEXT NOT NULL UNIQUE,
    color TEXT
);

CREATE TABLE IF NOT EXISTS tag (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    category_id INTEGER REFERENCES category(id) ON DELETE SET NULL,
    UNIQUE(name, category_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_tag_uncategorized
    ON tag(name) WHERE category_id IS NULL;

CREATE TABLE IF NOT EXISTS tag_alias (
    name_key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    tag_id INTEGER NOT NULL REFERENCES tag(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_tag_alias_tag ON tag_alias(tag_id);

CREATE TABLE IF NOT EXISTS media_tag (
    media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    tag_id   INTEGER NOT NULL REFERENCES tag(id) ON DELETE CASCADE,
    auto     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (media_id, tag_id)
);

CREATE TABLE IF NOT EXISTS media_group (
    group_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (group_id, media_id)
);

CREATE TABLE IF NOT EXISTS author (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT NOT NULL UNIQUE,
    cover_media_id INTEGER REFERENCES media(id) ON DELETE SET NULL,
    created_at     TEXT
);

CREATE TABLE IF NOT EXISTS author_alias (
    name_key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    author_id INTEGER NOT NULL REFERENCES author(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_author_alias_author ON author_alias(author_id);

CREATE TABLE IF NOT EXISTS platform (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS author_platform (
    author_id INTEGER NOT NULL REFERENCES author(id) ON DELETE CASCADE,
    platform_id INTEGER NOT NULL REFERENCES platform(id) ON DELETE CASCADE,
    PRIMARY KEY (author_id, platform_id)
);

CREATE TABLE IF NOT EXISTS media_author (
    media_id  INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES author(id) ON DELETE CASCADE,
    auto      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (media_id, author_id)
);

"""

# 索引在 _migrate() 之后创建，避免旧库缺少新增列时建索引失败。
INDEXES = """
CREATE INDEX IF NOT EXISTS idx_archive_trashed ON record_archive(id) WHERE file_trashed=1;
CREATE INDEX IF NOT EXISTS idx_media_link_url ON media_link(url);
CREATE INDEX IF NOT EXISTS idx_media_link_host ON media_link(host);
CREATE INDEX IF NOT EXISTS idx_author_link_host ON author_link(host);
CREATE UNIQUE INDEX IF NOT EXISTS idx_author_name_key ON author(name_key);
CREATE INDEX IF NOT EXISTS idx_media_sha256 ON media(sha256);
CREATE INDEX IF NOT EXISTS idx_media_lossy_sha ON media(lossy_sha256) WHERE lossy_sha256 IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_media_type     ON media(media_type);
CREATE INDEX IF NOT EXISTS idx_media_imported ON media(imported_at DESC);
CREATE INDEX IF NOT EXISTS idx_media_group_id ON media(group_id);
CREATE INDEX IF NOT EXISTS idx_media_library_order ON media(group_id, imported_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_media_hidden_cover ON media(cover_media_id)
    WHERE cover_hidden = 1 AND cover_media_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_media_disk_path ON media(rel_path COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_media_home_path ON media(ungrouped_path) WHERE ungrouped_path IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_media_layout_source ON media(layout_source_path) WHERE layout_source_path IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_media_cover    ON media(cover_media_id);
CREATE INDEX IF NOT EXISTS idx_media_tag_tag  ON media_tag(tag_id);
CREATE INDEX IF NOT EXISTS idx_media_group_group ON media_group(group_id);
CREATE INDEX IF NOT EXISTS idx_media_author_author ON media_author(author_id);
CREATE INDEX IF NOT EXISTS idx_author_directory ON author(name COLLATE NOCASE);
"""

# PRAGMA data_version alone also changes on every page of disk accounting.
# Track visible changes in the same transaction, including edits from a peer
# between two storage batches. Rollbacks also roll back this counter.
_VISIBLE_TABLES = (
    "inspiration_board", "video_mark", "image_version", "different_image", "organize_later", "tool_history", "tool_origin",
    "media", "media_group", "group_folder", "media_tag", "media_author", "media_link",
    "author", "author_alias", "author_link", "author_avatar", "author_platform", "platform",
    "tag", "category", "tag_alias", "record_archive", "smart_collection", "import_batch",
)
REVISION_TRIGGERS = "".join(
    f"CREATE TRIGGER IF NOT EXISTS revision_{table}_{action} AFTER {action} ON {table} "
    "BEGIN UPDATE library_revision SET revision=revision+1 WHERE id=1; END;\n"
    for table in _VISIBLE_TABLES for action in ("INSERT", "UPDATE", "DELETE")
)


def _link_host(url):
    try:
        return urlsplit(url).hostname or ""
    except (TypeError, ValueError):
        return ""


def _published_first_order_sql(alias):
    """Known publication dates first; import dates only order undated works."""
    published = f"NULLIF({alias}.published_at, '')"
    return (f"{published} DESC, "
            f"CASE WHEN {published} IS NULL THEN {alias}.imported_at END DESC, "
            f"{alias}.id DESC")


_MEDIA_NAME_FIELDS = ("alias", "original_name")
_MEDIA_SEARCH_FIELDS = (*_MEDIA_NAME_FIELDS, "file_name", "notes", "description")
# Only these fixed identifiers are interpolated. All search text is bound.
_SEARCH_RELATIONS = (
    ("tag", "tag", "tag", "id"),
    ("tag_alias", "tag", "tag_alias", "tag_id"),
    ("author", "author", "author", "id"),
    ("author_alias", "author", "author_alias", "author_id"),
)


def _search_terms(keyword):
    """Quoted phrases, required words and -exclusions. Bound SQL for long pasted text."""
    terms = []
    for match in re.finditer(r'(-?)"([^"]+)"(?=\s|$)|(-?)(\S+)', keyword.strip()):
        if len(terms) == 11:
            terms.append((False, match.string[match.start():]))
            break
        negative, phrase, minus, word = match.groups()
        item = (bool(negative or minus), phrase or word)
        if item not in terms:
            terms.append(item)
    return terms


def _first_term(keyword):
    return next((word for negative, word in _search_terms(keyword) if not negative), "")


def _picture_distance(a, b):
    if all(isinstance(v, str) and re.fullmatch("[0-9a-fA-F]{16}", v) for v in (a, b)):
        return (int(a, 16) ^ int(b, 16)).bit_count()
    return 65


def _keyword_pattern(keyword):
    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _like_fields(alias, fields):
    return " OR ".join(f"{alias}.{field} LIKE ? ESCAPE '\\'" for field in fields)


def _label_match(kind, pattern, spelling, column="name"):
    clause = f"{column} LIKE ? ESCAPE '\\'"
    if kind == "tag" and spelling:
        return f"({clause} OR tag_spelling({column}, ?))", (pattern, spelling)
    return clause, (pattern,)


def _media_keyword(alias, term, search_metadata, *, exact=False):
    pattern = _keyword_pattern(term)
    if exact:
        pattern = pattern[1:-1]
    fields = _MEDIA_SEARCH_FIELDS if search_metadata else _MEDIA_NAME_FIELDS
    clause = _like_fields(alias, fields)
    params = (pattern,) * len(fields)
    if search_metadata:
        clause += (f" OR EXISTS (SELECT 1 FROM media_link link WHERE link.media_id={alias}.id "
                   f"AND ({_like_fields('link', ('url', 'alias'))}))")
        params += (pattern, pattern)
        # Only literal whole fields get the existing exact-match sort boost.
        spelling = "" if exact else spelling_query(term)
        for _, kind, table, ref in _SEARCH_RELATIONS:
            match, values = _label_match(kind, pattern, spelling)
            clause += (f" OR {alias}.id IN (SELECT media_id FROM media_{kind} WHERE {kind}_id IN "
                       f"(SELECT {ref} FROM {table} WHERE {match}))")
            params += values
    return f"({clause})", params


def _relevant_first(keyword, order, params):
    """Promote whole-field matches before paginating the default search order."""
    term = _first_term(keyword)
    if not term:
        return order, params
    exact, values = _media_keyword("m", term, True, exact=True)
    member = exact.replace("m.", "detail.")
    return (f"CASE WHEN {exact} OR (m.media_type='group' AND EXISTS (SELECT 1 FROM media detail "
            f"WHERE detail.group_id=m.id AND {member})) THEN 0 ELSE 1 END, {order}",
            [*params, *values, *values])


def _search_excerpt(value, needle):
    match = needle.search(value or "")
    if not match:
        return None
    start, end = match.span()
    left = max(0, start - 14)
    right = min(len(value), end + 30)
    if end - start > 80:
        return dict(before="", match=value[start:start + 80], after="…")
    return dict(before=("…" if left else "") + value[left:start],
                match=match[0],
                after=value[end:right] + ("…" if right < len(value) else ""))


class Database:
    def __init__(self, db_path=None, *, recovery_guard=None):
        self.path = Path(db_path) if db_path else paths.DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.integrity_ok = True
        self._lock = threading.RLock()
        self._relocate_checked = set()
        self._file_changes = None
        self._connect()
        if not self._check_integrity():
            self.integrity_ok = False
            if recovery_guard is not None and not recovery_guard.acquire(blocking=False):
                self.conn.close()
                raise RuntimeError("共用数据库需要恢复，请先退出另一端")
            try:
                self._backup_and_recreate()
            finally:
                if recovery_guard is not None:
                    recovery_guard.release()
        with self._lock:
            self._initialize_schema()

    def _initialize_schema(self):
        # Batch DDL without changing migration order. Reserve the writer before
        # reading the schema so a peer's storage commit can finish first. SQLite
        # cannot wait to upgrade a stale WAL read transaction to a writer.
        with self.conn:
            self.conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        self._migrate()
        self._migrate_author_profiles()
        with self.conn:
            self.conn.executescript("BEGIN IMMEDIATE;\n" + INDEXES + REVISION_TRIGGERS)

    def data_version(self):
        with self._lock:
            return self.conn.execute("PRAGMA data_version").fetchone()[0]

    def change_versions(self):
        with self._lock:
            return tuple(self.conn.execute(
                "SELECT data_version, revision FROM library_revision, pragma_data_version WHERE id=1"
            ).fetchone())

    def _migrate(self):
        if "nested" not in {row["name"] for row in self.conn.execute("PRAGMA table_info(group_folder)")}:
            self.conn.execute("ALTER TABLE group_folder ADD COLUMN nested INTEGER NOT NULL DEFAULT 0")
        for table in ("media_link", "author_link"):
            if "host" not in {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN host TEXT")
            self.conn.execute(f"UPDATE {table} SET host=link_host(url) WHERE host IS NULL")
        storage_columns = {r["name"] for r in self.conn.execute("PRAGMA table_info(storage_check)")}
        for column, kind in (("allocated_bytes", "INTEGER"), ("file_identity", "TEXT")):
            if column not in storage_columns:
                self.conn.execute(f"ALTER TABLE storage_check ADD COLUMN {column} {kind}")
        columns = {
            row["name"] for row in
            self.conn.execute("PRAGMA table_info(media)").fetchall()
        }
        for name, declaration in (("favorite", "INTEGER NOT NULL DEFAULT 0"),
                                  ("notes", "TEXT NOT NULL DEFAULT ''"),
                                  ("import_batch_id", "TEXT"), ("sha256", "TEXT"), ("ungrouped_path", "TEXT"),
                                  ("layout_source_path", "TEXT"),
                                  ("lossy_sha256", "TEXT"), ("lossy_size", "INTEGER"),
                                  ("lossy_pending", "INTEGER NOT NULL DEFAULT 0"),
                                  ("converted_ext", "TEXT"),
                                  ("description", "TEXT NOT NULL DEFAULT ''"), ("published_at", "TEXT"),
                                  ("source_context", "TEXT NOT NULL DEFAULT '{}'")):
            if name not in columns:
                self.conn.execute(f"ALTER TABLE media ADD COLUMN {name} {declaration}")
        if "alias" not in columns:
            self.conn.execute("ALTER TABLE media ADD COLUMN alias TEXT")
        if "group_id" not in columns:
            self.conn.execute("ALTER TABLE media ADD COLUMN group_id INTEGER")
            self.conn.execute(
                "UPDATE media SET group_id = ("
                "  SELECT group_id FROM media_group mg WHERE mg.media_id = media.id"
                ") WHERE id IN (SELECT media_id FROM media_group)"
            )
            self.conn.commit()
        if "cover_media_id" not in columns:
            self.conn.execute(
                "ALTER TABLE media ADD COLUMN cover_media_id INTEGER"
            )
        if "cover_hidden" not in columns:
            self.conn.execute(
                "ALTER TABLE media ADD COLUMN cover_hidden INTEGER "
                "NOT NULL DEFAULT 0"
            )
        if "webp_static_stamp" not in columns:
            self.conn.execute("ALTER TABLE media ADD COLUMN webp_static_stamp TEXT")
            self._upgrade_animation_records()
        if "display_metadata_checked" not in columns:
            self.conn.execute("ALTER TABLE media ADD COLUMN display_metadata_checked INTEGER NOT NULL DEFAULT 0")
        self.conn.commit()
        category_columns = {
            row["name"] for row in
            self.conn.execute("PRAGMA table_info(category)").fetchall()
        }
        if "color" not in category_columns:
            self.conn.execute("ALTER TABLE category ADD COLUMN color TEXT")
        media_tag_columns = {
            row["name"] for row in
            self.conn.execute("PRAGMA table_info(media_tag)").fetchall()
        }
        if "auto" not in media_tag_columns:
            self.conn.execute(
                "ALTER TABLE media_tag ADD COLUMN auto INTEGER NOT NULL DEFAULT 0"
            )
            self.conn.commit()
            # 旧库中的组标签无法区分“继承”与“手动”：把能由成员并集解释的
            # 标签改回继承（auto=1），其余保留为手动，再统一重算一次。
            for group in self.conn.execute(
                "SELECT id FROM media WHERE media_type = 'group'"
            ).fetchall():
                group_id = group["id"]
                member_ids = [
                    row["media_id"] for row in self.conn.execute(
                        "SELECT media_id FROM media_group WHERE group_id = ?",
                        (group_id,),
                    ).fetchall()
                ]
                if member_ids:
                    marks = ",".join("?" * len(member_ids))
                    self.conn.execute(
                        f"DELETE FROM media_tag WHERE media_id = ? AND "
                        f"tag_id IN (SELECT DISTINCT tag_id FROM media_tag "
                        f"WHERE media_id IN ({marks}))",
                        (group_id, *member_ids),
                    )
                self.refresh_group_tags(group_id)

    def _upgrade_animation_records(self, media_id=None):
        """Recognize legacy capture containers from the recorded resource of this item."""
        predicate = """
            (media_type='image' AND lower(rel_path) LIKE '%.gif')
            OR (media_type='image' AND lower(rel_path) LIKE '%.webp' AND EXISTS (
                SELECT 1 FROM media_link l WHERE l.media_id=media.id
                AND l.alias IN ('原始资源','原图') AND l.host GLOB '*.pximg.net'
                AND l.url GLOB 'https://*/img-original/*_ugoira0.*'))
            OR (media_type='video' AND lower(rel_path) LIKE '%.mp4' AND EXISTS (
                SELECT 1 FROM media_link l WHERE l.media_id=media.id
                AND l.alias IN ('原始资源','原图') AND l.host='video.twimg.com'
                AND (l.url GLOB 'https://video.twimg.com/tweet_video/*.mp4'
                     OR l.url GLOB 'https://video.twimg.com/tweet_video/*.mp4[?]*')))
        """
        sql = f"UPDATE media SET media_type='animation' WHERE ({predicate})"
        if media_id is not None:
            self.conn.execute(sql + " AND id=?", (media_id,))
        else:
            self.conn.execute(sql)

    def mark_animation(self, media_id):
        with self._group_file_write() as changes:
            if self.conn.execute("UPDATE media SET media_type='animation' WHERE id=? AND media_type IN ('image','video')",
                                 (media_id,)).rowcount:
                changes.members.add(media_id)

    def _migrate_author_profiles(self):
        columns = {r["name"] for r in self.conn.execute("PRAGMA table_info(author)")}
        with self.conn:
            if "introduction" not in columns:
                self.conn.execute("ALTER TABLE author ADD COLUMN introduction TEXT NOT NULL DEFAULT ''")
            if "name_key" not in columns:
                self.conn.execute("ALTER TABLE author ADD COLUMN name_key TEXT")
            canonical = {}
            for row in self.conn.execute("SELECT * FROM author ORDER BY id").fetchall():
                key = row["name"].strip().casefold()
                if key not in canonical:
                    canonical[key] = row["id"]
                    if row["name_key"] != key:
                        self.conn.execute("UPDATE author SET name_key = ? WHERE id = ?", (key, row["id"]))
                    continue
                target = canonical[key]
                self.conn.execute(
                    "INSERT INTO media_author (media_id, author_id, auto) "
                    "SELECT media_id, ?, auto FROM media_author WHERE author_id = ? "
                    "ON CONFLICT(media_id, author_id) DO UPDATE SET auto = MIN(media_author.auto, excluded.auto)",
                    (target, row["id"]),
                )
                self.conn.execute(
                    "INSERT OR IGNORE INTO author_platform SELECT ?, platform_id FROM author_platform WHERE author_id = ?",
                    (target, row["id"]),
                )
                self.conn.execute(
                    "UPDATE author SET cover_media_id = COALESCE(cover_media_id, ?), "
                    "introduction = CASE WHEN introduction = '' THEN ? ELSE introduction END WHERE id = ?",
                    (row["cover_media_id"], row["introduction"], target),
                )
                self.conn.execute("DELETE FROM author WHERE id = ?", (row["id"],))

    # ------------------------------------------------------------ 基础
    def _connect(self):
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.create_function("link_host", 1, _link_host)
        self.conn.create_function("picture_distance", 2, _picture_distance, deterministic=True)
        self.conn.create_function("tag_spelling", 2, matches_spelling, deterministic=True)
        self.conn.create_function("fs_path_key", 1, os.path.normcase, deterministic=True)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass

    def _check_integrity(self) -> bool:
        try:
            row = self.conn.execute("PRAGMA integrity_check").fetchone()
            return bool(row) and row[0] == "ok"
        except sqlite3.DatabaseError as exc:
            # Transient locks and I/O errors are not evidence of a corrupt database.
            if (getattr(exc, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                return False
            raise

    def _backup_and_recreate(self):
        stamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
        try:
            self.conn.close()
        except sqlite3.Error:
            pass
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(self.path) + suffix)
            if src.exists():
                dst = Path(f"{self.path}.bak.{stamp}{suffix}")
                try:
                    shutil.move(str(src), str(dst))
                except OSError:
                    pass
        self._connect()

    def close(self):
        with self._lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass

    def reopen(self) -> bool:
        """关闭并重新连接数据库（用于配置包覆盖导入后）。"""
        with self._lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass
            self._connect()
            self.integrity_ok = self._check_integrity()
            if not self.integrity_ok:
                self._backup_and_recreate()
            self._initialize_schema()
            # Configuration backups carry metadata but not the files it describes.
            self.conn.execute("UPDATE media SET lossy_pending=1 WHERE lossy_sha256 IS NOT NULL")
            self.conn.execute("UPDATE media SET webp_static_stamp=NULL WHERE webp_static_stamp IS NOT NULL")
            self.reset_storage_checks()
            return self.integrity_ok

    def snapshot_to(self, dest_path) -> None:
        """用 SQLite 备份 API 生成一致性快照。"""
        dest_path = Path(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            dest = sqlite3.connect(str(dest_path))
            try:
                self.conn.backup(dest)
            finally:
                dest.close()

    def export_stats(self) -> dict:
        with self._lock:
            media = self.conn.execute(
                "SELECT COUNT(*) AS c FROM media"
            ).fetchone()["c"]
            missing = self.conn.execute(
                "SELECT COUNT(*) AS c FROM media WHERE missing = 1"
            ).fetchone()["c"]
            tags = self.conn.execute(
                "SELECT COUNT(*) AS c FROM tag"
            ).fetchone()["c"]
            categories = self.conn.execute(
                "SELECT COUNT(*) AS c FROM category"
            ).fetchone()["c"]
            authors = self.conn.execute(
                "SELECT COUNT(*) AS c FROM author"
            ).fetchone()["c"]
        return {"media": media, "missing": missing, "tags": tags,
                "categories": categories, "authors": authors}

    def find_merge_media(self, data):
        existing = self.get_media_by_rel_path(data["rel_path"])
        if not existing and data['media_type'] != 'group':
            home = data.get('ungrouped_path') or data['rel_path']
            with self._lock:
                matches = self.conn.execute("SELECT * FROM media WHERE media_type <> 'group' AND "
                                            "(ungrouped_path=? OR rel_path=?) LIMIT 2", (home, home)).fetchall()
            if len(matches) == 1:
                existing = matches[0]
            if not existing:
                prior = data.get('layout_source_path') or home
                with self._lock:
                    matches = self.conn.execute(
                        f"SELECT * FROM media WHERE media_type IN ({_STANDALONE_TYPE_PARAMS}) AND "
                        "(layout_source_path=? OR rel_path=?) LIMIT 2",
                        (*group_files.STANDALONE_TYPES, prior, prior)).fetchall()
                if len(matches) == 1:
                    existing = matches[0]
        if not existing and data.get('sha256') and data['media_type'] != 'group':
            match = self.get_media_by_sha256(data['sha256'])
            if match and (match['ungrouped_path'] or data.get('ungrouped_path') or data.get('group_id')
                          or match['layout_source_path'] or data.get('layout_source_path')):
                existing = match
        return existing

    def merge_media_row(self, data: dict):
        """按库内路径、入组前路径或已知内容指纹复用移动过的媒体。"""
        existing = self.find_merge_media(data)
        if existing:
            with self._lock, self.conn:
                if data.get("media_type") == "animation" and existing["media_type"] in ("image", "video"):
                    self.conn.execute("UPDATE media SET media_type='animation' WHERE id=?", (existing["id"],))
                self.conn.execute("UPDATE media SET favorite = MAX(favorite, ?), "
                                  "notes = CASE WHEN notes = '' THEN ? ELSE notes END, "
                                  "sha256 = COALESCE(sha256, ?), published_at=COALESCE(published_at,?) WHERE id = ?",
                                  (int(bool(data.get("favorite"))), data.get("notes") or "", data.get("sha256"), normalize_published_at(data.get("published_at")), existing["id"]))
                if data.get("lossy_sha256") and data.get("sha256"):
                    self.conn.execute("""UPDATE media SET lossy_sha256=?, lossy_size=?, lossy_pending=1, converted_ext=?
                                      WHERE id=? AND sha256=? AND lossy_sha256 IS NULL""",
                                      (data["lossy_sha256"], data.get("lossy_size"), data.get("converted_ext"),
                                       existing["id"], data["sha256"]))
            return existing["id"], False
        with self._lock:
            cur = self.conn.execute(
                """INSERT INTO media
                   (file_name, rel_path, original_name, alias, media_type,
                    file_size, width, height, duration, phash, imported_at,
                    missing, favorite, notes, sha256, import_batch_id, published_at,
                    lossy_sha256, lossy_size, lossy_pending, ungrouped_path, layout_source_path, converted_ext)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (data["file_name"], data["rel_path"], data["original_name"],
                 data.get("alias"), data["media_type"], data.get("file_size"),
                 data.get("width"), data.get("height"), data.get("duration"),
                 data.get("phash"), data.get("imported_at") or self.now_iso(),
                 1 if data.get("missing") else 0, int(bool(data.get("favorite"))),
                 data.get("notes") or "", data.get("sha256"), data.get("import_batch_id"), normalize_published_at(data.get("published_at")),
                 data.get("lossy_sha256"), data.get("lossy_size"), int(bool(data.get("lossy_sha256"))),
                 data.get('ungrouped_path'), data.get('layout_source_path'), data.get('converted_ext')),
            )
            self.conn.commit()
            return cur.lastrowid, True

    def get_or_create_category(self, name) -> int:
        name = (name or "").strip()
        if not name:
            raise ValueError("分类名不能为空")
        with self._lock:
            row = self.conn.execute(
                "SELECT id FROM category WHERE name = ?", (name,)
            ).fetchone()
        if row:
            return row["id"]
        return self.add_category(name)

    @staticmethod
    def now_iso() -> str:
        return datetime.datetime.now().isoformat(timespec="seconds")

    @staticmethod
    def _execute(conn, sql, params=()):
        cur = conn.execute(sql, params)
        return cur

    # ------------------------------------------------------------ 媒体
    def insert_media(self, file_name, rel_path, original_name, media_type,
                     file_size=None, width=None, height=None, duration=None,
                     phash=None, imported_at=None, alias=None, sha256=None, import_batch_id=None,
                     display_metadata_checked=False) -> int:
        with self._lock:
            cur = self.conn.execute(
                """INSERT INTO media
                   (file_name, rel_path, original_name, alias, media_type,
                    file_size, width, height, duration, phash, imported_at,
                    missing, sha256, import_batch_id, display_metadata_checked)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)""",
                (file_name, rel_path, original_name, alias, media_type,
                 file_size, width, height, duration, phash,
                 imported_at or self.now_iso(), sha256, import_batch_id, int(display_metadata_checked)),
            )
            self.conn.commit()
            return cur.lastrowid

    def update_media_meta(self, media_id, width=None, height=None,
                          duration=None, phash=None):
        with self._lock:
            self.conn.execute(
                """UPDATE media SET
                     width = COALESCE(?, width),
                     height = COALESCE(?, height),
                     duration = COALESCE(?, duration),
                     phash = COALESCE(?, phash)
                   WHERE id = ?""",
                (width, height, duration, phash, media_id),
            )
            self.conn.commit()

    def get_media(self, media_id):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM media WHERE id = ?", (media_id,)
            ).fetchone()

    def get_media_many(self, media_ids):
        if not media_ids:
            return []
        marks = ",".join("?" * len(media_ids))
        with self._lock:
            rows = self.conn.execute(
                f"SELECT * FROM media WHERE id IN ({marks})", tuple(media_ids)
            ).fetchall()
        order = {mid: i for i, mid in enumerate(media_ids)}
        return sorted(rows, key=lambda r: order.get(r["id"], 0))

    def set_alias(self, media_id, alias):
        alias = (alias or "").strip() or None
        with self._group_file_write() as changes:
            row = self.get_media(media_id)
            if row and row['media_type'] == 'group' and alias != row['alias']:
                changes.groups.add(media_id)
            self.conn.execute(
                "UPDATE media SET alias = ? WHERE id = ?", (alias, media_id)
            )

    def rename_media(self, media_id, new_name, alias=None,
                     rename_file=False) -> dict:
        """重命名显示名（可选同时重命名 data/media 内的物理文件）。"""
        new_name = paths.sanitize_filename(new_name)
        if not new_name:
            raise ValueError("文件名不能为空")
        alias = (alias or "").strip() or None
        updates = {"original_name": new_name, "alias": alias}
        with self._lock:
            moved = False
            try:
                with self.conn:
                    row = self.get_media(media_id)
                    if row is None:
                        raise ValueError("媒体不存在")
                    old_path = paths.from_rel(row["rel_path"])
                    if rename_file and old_path.is_file():
                        if not old_path.resolve().is_relative_to(paths.MEDIA_DIR.resolve()):
                            raise ValueError("媒体路径超出媒体目录")
                        stem = Path(new_name).stem
                        ext = old_path.suffix or Path(new_name).suffix
                        candidate = old_path.with_name(stem + ext)
                        counter = 1
                        while candidate != old_path:
                            relative = Path(row["rel_path"]).with_name(candidate.name).as_posix()
                            reserved = self.conn.execute(
                                "SELECT 1 FROM media WHERE fs_path_key(rel_path)=? AND id<>?",
                                (os.path.normcase(relative), media_id),
                            ).fetchone()
                            if not reserved and not os.path.lexists(candidate):
                                break
                            candidate = old_path.with_name(f"{stem} ({counter}){ext}")
                            counter += 1
                        relative = Path(row["rel_path"]).with_name(candidate.name).as_posix()
                        updates.update(file_name=candidate.name, rel_path=relative)
                        if row['ungrouped_path']:
                            updates['ungrouped_path'] = Path(row['ungrouped_path']).with_name(candidate.name).as_posix()
                    fields = ", ".join(f"{key} = ?" for key in updates)
                    self.conn.execute(
                        f"UPDATE media SET {fields} WHERE id = ?", (*updates.values(), media_id)
                    )
                    if "rel_path" in updates and candidate.name != old_path.name:
                        old_path.rename(candidate)
                        moved = True
            except Exception:
                if moved:
                    candidate.rename(old_path)
                raise
        return updates

    def get_media_by_rel_path(self, rel_path):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM media WHERE rel_path = ?", (rel_path,)
            ).fetchone()

    def storage_candidates(self, policy_key: str, after_id: int, limit: int = 64, *, encoding=False, pending_only=False):
        """Page through actual media by ID. Never stat a file while holding the DB lock."""
        fields = "m.id, m.rel_path"
        if encoding:
            fields += ", m.media_type, m.sha256, m.file_size, m.lossy_sha256, m.lossy_size, m.lossy_pending, m.converted_ext"
        with self._lock:
            return self.conn.execute(
                f"""SELECT {fields} FROM media AS m
                   WHERE m.id > ? AND m.missing = 0 AND m.media_type <> 'group'
                     AND (m.lossy_pending=1 OR (?=0 AND NOT EXISTS (
                         SELECT 1 FROM storage_check AS s
                         WHERE s.media_id = m.id AND s.rel_path = m.rel_path AND s.policy_key = ?
                     )))
                   ORDER BY m.id LIMIT ?""",
                (after_id, int(pending_only), policy_key, min(256, max(0, int(limit)))),
            ).fetchall()

    def mark_storage_checked(self, policy_key: str, rows, *, allocations=None, retry_ids=()):
        """Save a page of physical observations without touching logical media sizes."""
        allocations = allocations or {}
        with self._lock, self.conn:
            self.conn.executemany(
                """INSERT INTO storage_check(media_id, rel_path, policy_key, allocated_bytes, file_identity)
                   SELECT id, rel_path, ?, ?, ? FROM media
                   WHERE id = ? AND rel_path = ? AND missing = 0 AND media_type <> 'group'
                   ON CONFLICT(media_id) DO UPDATE SET
                       rel_path = excluded.rel_path, policy_key = excluded.policy_key,
                       allocated_bytes = excluded.allocated_bytes, file_identity = excluded.file_identity""",
                ((("retry:" + policy_key) if mid in retry_ids else policy_key,
                  *allocations.get(mid, (None, None)), mid, rel) for mid, rel in rows),
            )

    def storage_usage(self, policy_key):
        """Count available registered originals; filesystem hard links share an allocation."""
        with self._lock:
            row = self.conn.execute(
                """SELECT COALESCE(SUM(bytes),0) AS bytes, COALESCE(SUM(unknown),0) AS unknown
                   FROM (SELECT MAX(s.allocated_bytes) AS bytes,
                                COUNT(*) - COUNT(s.allocated_bytes) AS unknown
                         FROM media AS m LEFT JOIN storage_check AS s
                           ON s.media_id = m.id AND s.policy_key IN (?, ?)
                         WHERE m.missing = 0 AND m.media_type <> 'group'
                         GROUP BY COALESCE(s.file_identity, m.id))""",
                (policy_key, "retry:" + policy_key),
            ).fetchone()
            return dict(row)

    def reset_storage_checks(self):
        """Forget derived checks without changing files, media records or history."""
        with self._lock, self.conn:
            self.conn.execute("DELETE FROM storage_check")

    def prepare_lossy_replace(self, media_id, rel, original_hash, original_size, encoded_hash, encoded_size,
                              pending_ext=None):
        """Durable intent before atomic replacement. A crash can leave either complete file."""
        with self._lock, self.conn:
            changed = self.conn.execute("""UPDATE media SET sha256=?, file_size=COALESCE(file_size,?),
                lossy_sha256=?, lossy_size=?, lossy_pending=1, converted_ext=?
                WHERE id=? AND rel_path=? AND missing=0 AND lossy_sha256 IS NULL
                  AND (media_type IN ('image','video') OR (media_type='animation' AND ?='.webp'))
                  AND (sha256 IS NULL OR sha256=?) AND (file_size IS NULL OR file_size=?)""",
                (original_hash, original_size, encoded_hash, encoded_size, pending_ext, media_id, rel,
                 pending_ext, original_hash, original_size))
            return changed.rowcount == 1

    def finish_lossy_replace(self, media_id, encoded_hash, installed, new_rel=None):
        with self._lock, self.conn:
            if new_rel:
                row = self.conn.execute("SELECT ungrouped_path FROM media WHERE id=? AND lossy_sha256=?",
                                        (media_id, encoded_hash)).fetchone()
                if not row:
                    raise ValueError("媒体记录已变化")
                home = row[0] and Path(row[0]).with_suffix(Path(new_rel).suffix).as_posix()
                self.conn.execute("""UPDATE media SET layout_source_path=COALESCE(layout_source_path,rel_path),
                                     rel_path=?,file_name=?,ungrouped_path=?,missing=0 WHERE id=?""",
                                  (new_rel, Path(new_rel).name, home, media_id))
            self.conn.execute("""UPDATE media SET lossy_pending=0,
                converted_ext=CASE WHEN ? THEN converted_ext END,
                lossy_sha256=CASE WHEN ? THEN lossy_sha256 END,
                lossy_size=CASE WHEN ? THEN lossy_size END
                WHERE id=? AND lossy_sha256=?""", (installed, installed, installed, media_id, encoded_hash))

    def lossy_totals(self):
        with self._lock:
            return dict(self.conn.execute("""SELECT COUNT(*) AS lossy_converted,
                COALESCE(SUM(file_size-lossy_size),0) AS lossy_saved_bytes FROM media
                WHERE lossy_sha256 IS NOT NULL AND lossy_pending=0 AND missing=0""").fetchone())

    def converted_media(self):
        """Page through completed encodings without holding the database lock during file checks."""
        after = 0
        while True:
            with self._lock:
                rows = self.conn.execute("""SELECT id,sha256,file_size,lossy_sha256,lossy_size,converted_ext,rel_path
                    FROM media WHERE id>? AND lossy_sha256 IS NOT NULL AND lossy_pending=0 AND missing=0
                    ORDER BY id LIMIT 128""", (after,)).fetchall()
            if not rows:
                return
            yield from rows
            after = rows[-1]["id"]

    def set_missing(self, media_ids, missing=True):
        if not media_ids:
            return
        marks = ",".join("?" * len(media_ids))
        with self._lock:
            self.conn.execute(
                f"UPDATE media SET missing = ? WHERE id IN ({marks})",
                (1 if missing else 0, *media_ids),
            )
            self.conn.commit()

    def delete_media(self, media_id):
        row = self.get_media(media_id)
        if row is None:
            return
        if row["media_type"] == "group":
            self.delete_group(media_id)
            return
        group_id = row["group_id"]
        affected = self.cover_user_ids(media_id)
        with self._lock:
            self.conn.execute(
                "UPDATE media SET cover_media_id = NULL, cover_hidden = 0 "
                "WHERE cover_media_id = ?",
                (media_id,),
            )
            self.conn.execute("DELETE FROM media WHERE id = ?", (media_id,))
            self.conn.commit()
        if group_id:
            self.refresh_group_cover(group_id)
            self.refresh_group_tags(group_id)
            self.refresh_group_authors(group_id)
        for user_id in affected:
            self.refresh_media_cover(user_id)

    def cover_user_ids(self, cover_media_id):
        """返回把该媒体当作封面的媒体 id 列表。"""
        with self._lock:
            rows = self.conn.execute(
                "SELECT id FROM media WHERE cover_media_id = ?",
                (cover_media_id,),
            ).fetchall()
        return [r["id"] for r in rows]

    def set_media_cover(self, media_id, cover_media_id, hidden=False):
        """设置媒体的封面（cover_media_id 为 None 表示移除）。"""
        with self._lock:
            self.conn.execute(
                "UPDATE media SET cover_media_id = ?, cover_hidden = ? "
                "WHERE id = ?",
                (cover_media_id, 1 if hidden else 0, media_id),
            )
            self.conn.commit()
        self.refresh_media_cover(media_id)

    def set_media_cover_ref(self, media_id, cover_media_id, hidden=False):
        """仅更新封面关联，不重新生成缩略图（用于配置合并导入）。"""
        with self._lock:
            self.conn.execute(
                "UPDATE media SET cover_media_id = ?, cover_hidden = ? "
                "WHERE id = ?",
                (cover_media_id, 1 if hidden else 0, media_id),
            )
            self.conn.commit()

    def get_media_cover(self, media_id):
        row = self.get_media(media_id)
        if row is None or row["cover_media_id"] is None:
            return None
        return self.get_media(row["cover_media_id"])

    def refresh_media_cover(self, media_id):
        """根据封面重新生成缩略图；无封面时删除缩略图回退到占位图。"""
        from .config_io import thumbnail_state
        from .importer import delete_thumbnail, generate_thumbnail, thumbnail_path
        row = self.get_media(media_id)
        if row is None or thumbnail_state(thumbnail_path(media_id)) == "blocked":
            return
        cover_id = row["cover_media_id"]
        if cover_id is None and row["media_type"] == "audio":
            delete_thumbnail(media_id)
            return
        source_row = self.get_media(cover_id) if cover_id is not None else row
        if source_row is None or source_row["media_type"] not in ("image", "animation", "video"):
            return
        if cover_id is not None and source_row["media_type"] not in ("image", "animation"):
            return
        try:
            source = paths.from_rel(source_row["rel_path"]).resolve()
            if not source.is_relative_to(paths.MEDIA_DIR.resolve()) or not source.is_file():
                return
        except (OSError, RuntimeError, ValueError):
            return
        generate_thumbnail(source, source_row["media_type"], media_id)

    def absent_records(self, offset=0):
        with self._lock:
            candidates = f"""
                SELECT 'archive' AS kind, a.id, json_extract(payload,'$.media.original_name') AS name,
                       json_extract(payload,'$.media.alias') AS alias, json_extract(payload,'$.media.rel_path') AS path,
                       a.created_at AS removed_at
                FROM record_archive a WHERE {_ARCHIVED_MEDIA_ABSENT}
                UNION ALL
                SELECT 'missing', id, original_name, alias, rel_path, NULL
                FROM media WHERE missing=1 AND media_type<>'group'
            """
            total = self.conn.execute(f"SELECT COUNT(*) FROM ({candidates})").fetchone()[0]
            offset = min(max(0, offset), max(0, total - 1) // 60 * 60)
            rows = self.conn.execute(candidates + " ORDER BY kind, id DESC LIMIT 60 OFFSET ?", (offset,))
            return dict(total=total, offset=offset, items=[dict(row) for row in rows])

    def delete_absent_records(self, archive_ids, missing_ids):
        """Recheck both kinds before permanently deleting the selected database rows."""
        groups, cover_users = set(), set()
        with self._lock, self.conn:
            for aid in archive_ids:
                result = self.conn.execute(f"DELETE FROM record_archive AS a WHERE id=? AND {_ARCHIVED_MEDIA_ABSENT}", (aid,))
                if not result.rowcount:
                    raise ValueError("恢复记录已变化，请重新检索后再删除")
            if missing_ids:
                media_root = paths.MEDIA_DIR.resolve(strict=True)
                if not media_root.is_dir():
                    raise ValueError("无法访问媒体目录")
            for mid in missing_ids:
                row = self.get_media(mid)
                if not row or not row["missing"] or row["media_type"] == "group":
                    raise ValueError("媒体记录已变化，请重新检索后再删除")
                source = paths.from_rel(row["rel_path"]).resolve()
                source.relative_to(media_root)
                try:
                    source.stat()
                except FileNotFoundError:
                    pass
                else:
                    raise ValueError("文件已回到原位置，请重新检索后再删除")
                if row["group_id"]:
                    groups.add(row["group_id"])
                cover_users.update(self.cover_user_ids(mid))
                self.conn.execute("UPDATE media SET cover_media_id=NULL,cover_hidden=0 WHERE cover_media_id=?", (mid,))
                self.conn.execute("DELETE FROM media WHERE id=?", (mid,))
            for gid in groups:
                self._refresh_group_relation(gid, "media_tag", "tag_id")
                self._refresh_group_relation(gid, "media_author", "author_id")
                self.conn.execute("INSERT OR IGNORE INTO pending_group_cover VALUES (?)", (gid,))
        for gid in groups:
            self.retry_group_cover(gid)
        for mid in cover_users:
            self.refresh_media_cover(mid)

    def purge_missing(self):
        with self._lock:
            ids = [row[0] for row in self.conn.execute("SELECT id FROM media WHERE missing=1 AND media_type<>'group'")]
            self.delete_absent_records([], ids)
            return ids

    def count_missing(self) -> int:
        with self._lock:
            row = self.conn.execute(
                "SELECT COUNT(*) AS c FROM media WHERE missing = 1"
            ).fetchone()
            return row["c"]

    def all_rel_paths(self) -> set:
        with self._lock:
            rows = self.conn.execute("SELECT rel_path FROM media").fetchall()
        return {r["rel_path"] for r in rows}

    def list_media_ids(self) -> set:
        with self._lock:
            rows = self.conn.execute("SELECT id FROM media").fetchall()
        return {r["id"] for r in rows}

    def _disk_files(self, cancel_event=None, progress_cb=None):
        """Enumerate once, using directory entry metadata without stat'ing each path."""
        disk = {}
        pending = [paths.MEDIA_DIR]
        while pending:
            directory = pending.pop()
            prefix = directory.relative_to(paths.DATA_DIR).as_posix() + "/"
            with os.scandir(directory) as entries:
                for entry in entries:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("已取消扫描")
                    if entry.is_dir(follow_symlinks=False):
                        if not (hasattr(entry, "is_junction") and entry.is_junction()):
                            pending.append(directory / entry.name)
                    elif entry.is_file():
                        if progress_cb and len(disk) % 100 == 0:
                            progress_cb(len(disk), 0, "正在扫描文件目录")
                        disk[prefix + entry.name] = directory / entry.name
        return disk

    @staticmethod
    def _relocation_index(disk, claimed, cancel_event):
        # Only unclaimed files can resolve a missing record. A normal startup
        # with all originals in place never needs a size or filename index.
        by_name, by_size = {}, {}
        for p in disk.values():
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("已取消扫描")
            if str(p) in claimed:
                continue
            by_name.setdefault(p.name.lower(), []).append(p)
            try:
                by_size.setdefault(p.stat().st_size, []).append(p)
            except OSError:
                continue
        return by_name, by_size

    @staticmethod
    def _find_moved_file(row, by_name, by_size, claimed, digests, cancel_event=None):
        """在 data/media 内为一条记录寻找被移动（或改名）的文件。"""
        file_name = row["file_name"]
        stem = Path(file_name).stem
        expected = row["lossy_sha256"] or row["sha256"]
        if not expected and re.fullmatch(r"(?:[0-9a-fA-F]{16}|[0-9a-fA-F]{64})", stem):
            expected = stem
        stored_size = row["lossy_size"] if row["lossy_size"] is not None else row["file_size"]
        named = by_name.get(file_name.lower(), ())
        by_length = by_size.get(stored_size, ()) if expected else ()
        media_root = paths.MEDIA_DIR.resolve()
        legacy_matches = []
        for path in dict.fromkeys((*named, *by_length)):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("已取消扫描")
            if str(path) in claimed:
                continue
            try:
                if stored_size is not None and path.stat().st_size != stored_size:
                    continue
                if not path.resolve().is_relative_to(media_root):
                    continue
                if expected:
                    if path not in digests:
                        digests[path] = paths.sha256_prefix(path, 64, cancel_event)
                    if digests[path].startswith(expected.lower()):
                        return path
                elif stored_size is not None:
                    legacy_matches.append(path)
            except InterruptedError:
                raise
            except OSError:
                continue
        # Old records without a fingerprint can only identify a unique name/size match.
        return legacy_matches[0] if len(legacy_matches) == 1 else None

    def _relocate_rows(self, rows, disk, claimed, cancel_event=None, previous_folders=()) -> int:
        by_name, by_size = self._relocation_index(disk, claimed, cancel_event)
        relocated = 0
        digests = {}
        for row in rows:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("已取消扫描")
            target = self._find_moved_file(row, by_name, by_size, claimed, digests, cancel_event)
            if target is None:
                continue
            rel = target.relative_to(paths.DATA_DIR).as_posix()
            with self._lock, self.conn:
                changed = self.conn.execute(
                    "UPDATE media SET rel_path = ?, file_name = ?, "
                    "missing = 0, ungrouped_path=COALESCE(ungrouped_path,?) WHERE id = ? AND rel_path = ?",
                    (rel, target.name, row['rel_path'] if target.parent in previous_folders else None, row["id"], row["rel_path"]),
                )
                if not changed.rowcount:
                    continue
            claimed.add(str(target))
            disk[rel] = target
            relocated += 1
        return relocated

    def relocate_media(self, media_id) -> bool:
        """在 data/media 内重新查找某个失效媒体的文件位置。"""
        row = self.get_media(media_id)
        if row is None:
            return False
        disk = self._disk_files()
        if row["rel_path"] in disk:
            if row["missing"]:
                self.set_missing([media_id], False)
                self.sync_member_folder(media_id)
            return True
        with self._lock:
            others = self.conn.execute(
                "SELECT rel_path FROM media WHERE id <> ?", (media_id,)
            ).fetchall()
        claimed = {
            str(disk[other["rel_path"]])
            for other in others if other["rel_path"] in disk
        }
        moved = self._relocate_rows([row], disk, claimed)
        if moved:
            self.sync_member_folder(media_id)
        return moved > 0

    def reconcile_media(self, media_ids):
        """展示前的按需校正：文件不在原路径时先在 data/media 内搜索，
        找到则更新路径，找不到则标记失效；原文件仍在则清除失效标记。
        返回校正后的记录（保持传入顺序）。"""
        if not media_ids:
            return []
        rows = self.get_media_many(media_ids)
        if not rows:
            return rows
        changed = False
        present = {
            row["id"] for row in rows
            if row["media_type"] == "group"
            or paths.from_rel(row["rel_path"]).exists()
        }
        if present:
            for media_id in present:
                self._relocate_checked.discard(media_id)
        restored = [
            row["id"] for row in rows
            if row["missing"] and row["id"] in present
        ]
        if restored:
            self.set_missing(restored, False)
            changed = True
        missing = [r["id"] for r in rows if r["id"] not in present and not r["missing"]]
        if missing:
            self.set_missing(missing, True)
            changed = True
        return self.get_media_many(media_ids) if changed else rows

    @staticmethod
    def _check_legacy_webp(row, source, media_root):
        if row["media_type"] != "image" or source.suffix.lower() != ".webp":
            return None
        from .importer import webp_animation_flag
        try:
            info = source.stat()
            stamp = f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}"
            if not row["missing"] and stamp == row["webp_static_stamp"]:
                return None
            if source.resolve().is_relative_to(media_root):
                animated = webp_animation_flag(source)
                if animated is not None:
                    return ("animation" if animated else "image", None if animated else stamp,
                            row["id"], row["rel_path"])
        except (OSError, RuntimeError):
            pass  # Inaccessible or concurrently moved files can be checked on a later scan.
        return None

    def scan_media_files(self, auto_relocate=True, cancel_event=None, progress_cb=None, *, previous_folders=()) -> dict:
        """启动扫描：先在 data 内自动找回被移动的文件，再更新 missing。"""
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, rel_path, file_name, file_size, sha256, lossy_size, lossy_sha256, "
                "media_type, webp_static_stamp, display_metadata_checked, missing FROM media "
                "WHERE media_type <> 'group'"
            ).fetchall()
        disk = self._disk_files(cancel_event, progress_cb)

        relocated = 0
        if auto_relocate:
            unresolved = [r for r in rows if r["rel_path"] not in disk]
            if unresolved:
                claimed = {
                    str(disk[r["rel_path"]])
                    for r in rows if r["rel_path"] in disk
                }
                relocated = self._relocate_rows(
                    unresolved, disk, claimed, cancel_event, previous_folders
                )
                if relocated:
                    with self._lock:
                        rows = self.conn.execute(
                            "SELECT id, rel_path, file_name, file_size, "
                            "media_type, webp_static_stamp, display_metadata_checked, missing FROM media WHERE media_type <> 'group'"
                        ).fetchall()

        missing_now, restored, checked_webps, metadata = [], [], [], []
        media_root = paths.MEDIA_DIR.resolve()
        for row in rows:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("已取消扫描")
            if row["rel_path"] in disk:
                checked = self._check_legacy_webp(row, disk[row["rel_path"]], media_root)
                if checked:
                    checked_webps.append(checked)
                source = disk[row["rel_path"]]
                kind = checked[0] if checked else row["media_type"]
                if (not row["display_metadata_checked"] and (source.suffix.lower() in (".jpeg", ".jpg")
                        or kind == "animation" and source.suffix.lower() in (".webp", ".gif"))
                        and source.resolve().is_relative_to(media_root)):
                    from .importer import probe_media
                    width, height, duration = probe_media(source, kind)
                    if width and height:
                        metadata.append((width, height, duration, row["id"], row["rel_path"]))
                if row["missing"]:
                    restored.append(row["id"])
            elif not row["missing"]:
                missing_now.append(row["id"])
        self.set_missing(missing_now, True)
        self.set_missing(restored, False)
        if metadata:
            with self._lock, self.conn:
                self.conn.executemany("UPDATE media SET width=?,height=?,duration=COALESCE(?,duration),"
                                      "display_metadata_checked=1 WHERE id=? AND rel_path=?", metadata)
        if checked_webps:
            with self._lock, self.conn:
                self.conn.executemany("UPDATE media SET media_type=?, webp_static_stamp=? "
                                      "WHERE id=? AND rel_path=? AND media_type='image'", checked_webps)
        folder_status = self.sync_group_folders(cancel_event, previous_folders, progress_cb)
        if previous_folders:
            group_files.GroupFileChanges.cleanup(previous_folders - self.registered_group_folders())
        return {"missing": len(missing_now), "restored": len(restored),
                "relocated": relocated, **folder_status}

    def list_untracked_files(self):
        """存在于 data/media 但数据库无记录的文件（相对路径列表）。"""
        tracked = self.all_rel_paths()
        result = []
        if paths.MEDIA_DIR.exists():
            for p in paths.MEDIA_DIR.rglob("*"):
                if p.is_file():
                    rel = p.relative_to(paths.DATA_DIR).as_posix()
                    if rel not in tracked:
                        result.append(rel)
        return sorted(result)

    # ------------------------------------------------------------ 查询
    def _where(self, media_type=None, keyword=None, tag_ids=None,
               collapse=True, exclude_tag_ids=None, author_id=None, platform_id=None,
               collection="", tag_mode="all", orientation="", min_size=0, max_size=0,
               min_width=0, min_height=0, min_duration=0, max_duration=0,
               search_metadata=False):
        """构造查询条件。

        collapse=True 时用于媒体库展示：已被归入“组”的单个媒体不再单独显示，
        只显示组本身；关键字/类型命中组内媒体时，命中结果指向组。同时隐藏被
        用作音频封面且勾选了“不在媒体库中显示”的图片。
        collapse=False 时用于“选择文件”等场景，列出所有单个媒体。
        """
        clauses = ["1 = 1"]
        where_params = []
        joins = ""
        join_params = []
        if collapse:
            clauses.append("m.group_id IS NULL")
            clauses.append(
                "m.id NOT IN (SELECT cover_media_id FROM media "
                "WHERE cover_hidden = 1 AND cover_media_id IS NOT NULL)"
            )

        def match_self_or_member(expression, parameters=(), negative=False):
            if negative:
                expression = f"COALESCE({expression}, 0)"
            prefix = "NOT " if negative else ""
            if collapse:
                member = expression.replace("m.", "detail.")
                # Only groups can have children. Skip a correlated lookup for
                # every ordinary file that does not match the filter.
                clauses.append(
                    f"{prefix}({expression} OR (m.media_type = 'group' AND EXISTS ("
                    f"SELECT 1 FROM media detail WHERE detail.group_id = m.id AND {member})))"
                )
                where_params.extend((*parameters, *parameters))
            else:
                clauses.append(prefix + expression)
                where_params.extend(parameters)

        if media_type:
            match_self_or_member("m.media_type = ?", [media_type])
        if author_id:
            clauses.append("m.id IN (SELECT media_id FROM media_author WHERE author_id = ?)")
            where_params.append(author_id)
        if keyword:
            terms = _search_terms(keyword) if search_metadata else [(False, keyword)]
            for negative, term in terms:
                clause, values = _media_keyword("m", term, search_metadata)
                match_self_or_member(clause, values, negative)

        # All selected attributes must match the same member of a group.
        shapes = {
            "landscape": "m.width > m.height",
            "portrait": "m.width < m.height",
            "square": "m.width = m.height AND m.width > 0",
        }
        attribute_clauses = [shapes[orientation]] if orientation in shapes else []
        attribute_params = []
        bounds = (
            ("file_size", ">=", min_size),
            ("file_size", "<=", max_size),
            ("width", ">=", min_width),
            ("height", ">=", min_height),
            ("duration", ">=", min_duration),
            ("duration", "<=", max_duration),
        )
        for column, operator, value in bounds:
            if value:
                attribute_clauses.append(f"m.{column} {operator} ?")
                attribute_params.append(value)
        if attribute_clauses:
            match_self_or_member(" AND ".join(attribute_clauses), attribute_params)
        if platform_id:
            clauses.append(
                "EXISTS (SELECT 1 FROM media_author ma "
                "JOIN author_platform ap ON ap.author_id = ma.author_id "
                "WHERE ma.media_id = m.id AND ap.platform_id = ?)"
            )
            where_params.append(platform_id)

        collection_filters = {
            "untagged": "NOT EXISTS (SELECT 1 FROM media_tag mt WHERE mt.media_id = m.id)",
            "unauthored": "NOT EXISTS (SELECT 1 FROM media_author ma WHERE ma.media_id = m.id)",
            "missing": "m.missing = 1",
            "favorites": "m.favorite = 1",
            "recent": "datetime(m.imported_at) >= datetime('now', 'localtime', '-7 days')",
        }
        if collection in collection_filters:
            match_self_or_member(collection_filters[collection])
        elif collection.startswith("batch:"):
            match_self_or_member("m.import_batch_id = ?", [collection[6:]])

        if tag_ids:
            marks = ",".join("?" * len(tag_ids))
            match_any = tag_mode == "any"
            comparison = ">=" if match_any else "="
            joins = (
                " JOIN (SELECT media_id FROM media_tag "
                f"WHERE tag_id IN ({marks}) "
                f"GROUP BY media_id HAVING COUNT(DISTINCT tag_id) {comparison} ?) t "
                "ON t.media_id = m.id"
            )
            join_params.extend(tag_ids)
            join_params.append(1 if match_any else len(set(tag_ids)))

        if exclude_tag_ids:
            marks = ",".join("?" * len(exclude_tag_ids))
            clauses.append(
                "NOT EXISTS (SELECT 1 FROM media_tag mt "
                "WHERE mt.media_id = m.id "
                f"AND mt.tag_id IN ({marks}))"
            )
            where_params.extend(exclude_tag_ids)
        return joins, " AND ".join(clauses), join_params + where_params

    def web_stats(self):
        """Small aggregate for the browser sidebar; never enumerate files."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT media_type, COUNT(*) AS count, SUM(COALESCE(file_size,0)) AS size "
                "FROM media GROUP BY media_type"
            ).fetchall()
        return {row["media_type"]: {"count": row["count"], "size": row["size"]} for row in rows}

    def web_taxonomy(self):
        with self._lock:
            tags = self.conn.execute(
                "SELECT t.*,c.name AS category_name,c.color AS category_color,COUNT(mt.media_id) AS usage_count "
                "FROM tag t LEFT JOIN category c ON c.id=t.category_id "
                "LEFT JOIN media_tag mt ON mt.tag_id=t.id GROUP BY t.id ORDER BY t.name COLLATE NOCASE").fetchall()
            categories = self.conn.execute(
                "SELECT c.*,COUNT(t.id) AS tag_count FROM category c LEFT JOIN tag t ON t.category_id=c.id "
                "GROUP BY c.id ORDER BY c.name COLLATE NOCASE").fetchall()
            aliases = self._tag_aliases()
        return [{**dict(r), "aliases": [n for n in aliases.get(r["id"], []) if n.casefold() != r["name"].casefold()],
                 "has_alias_rule": bool(aliases.get(r['id']))} for r in tags], [dict(r) for r in categories]

    def _update_web_tag(self, tag_id, name, category_id):
        """Update an existing tag within the caller's transaction, preserving its rules."""
        existing = self.find_tag(name, category_id)
        if existing and existing["id"] != tag_id:
            raise ValueError("此名称已被同分类标签或其它标签的同类名称使用")
        self.conn.execute("UPDATE tag SET name=?,category_id=? WHERE id=?", (name, category_id, tag_id))
        self._update_tag_rule_name(tag_id, name)

    def save_web_tag(self, label, tag_id=None, category_name="", *, return_mapping=False, **options):
        """Resolve/create the category and save a tag as one rollback-safe write."""
        if not isinstance(label, str) or not isinstance(category_name, str):
            raise ValueError("标签名称或分类名称无效")
        label, category_name = label.strip(), category_name.strip()
        if not label or max(len(label), len(category_name)) > 300:
            raise ValueError("名称不能为空，且不能超过 300 字符")
        with self._lock, self.conn:
            mapping = {}
            original = self.get_tag(tag_id) if tag_id else None
            if tag_id and original is None:
                raise ValueError("标签不存在")
            alias = self._find_tag_alias(label)
            if alias:
                if tag_id and alias["id"] != tag_id:
                    raise ValueError("此名称已是其它标签的同类名称")
            if alias and not tag_id:
                tag_id = alias['id']
            else:
                cid = None
                if category_name:
                    self.conn.execute("INSERT INTO category(name) VALUES(?) ON CONFLICT(name) DO NOTHING", (category_name,))
                    cid = self.conn.execute("SELECT id FROM category WHERE name=?", (category_name,)).fetchone()[0]
                if tag_id:
                    self._update_web_tag(tag_id, label, cid)
                else:
                    existing = self.find_tag(label, cid)
                    tag_id = existing["id"] if existing else self.conn.execute(
                        "INSERT INTO tag(name,category_id) VALUES(?,?)", (label, cid)).lastrowid
            if 'aliases' in options:
                self._set_tag_aliases(tag_id, options['aliases'], mapping,
                                      renamed=original is not None and original['name'] != label)
                self._remap_tag_references(mapping)
            return (tag_id, mapping) if return_mapping else tag_id

    def save_web_category(self, label, category_id=None, **options):
        label = label.strip()
        color = options.get("color") or None
        if not label or len(label) > 300:
            raise ValueError("分类名称不能为空，且不能超过300字符")
        if color is not None and (not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color)):
            raise ValueError("分类颜色必须为六位十六进制颜色")
        with self._lock, self.conn:
            if category_id:
                if not self.conn.execute("SELECT 1 FROM category WHERE id=?", (category_id,)).fetchone():
                    raise ValueError("分类不存在")
                self.conn.execute("UPDATE category SET name=? WHERE id=?", (label, category_id))
            else:
                self.conn.execute("INSERT INTO category(name) VALUES(?) ON CONFLICT(name) DO NOTHING", (label,))
                category_id = self.conn.execute("SELECT id FROM category WHERE name=?", (label,)).fetchone()[0]
            if "color" in options:
                self.conn.execute("UPDATE category SET color=? WHERE id=?", (color.lower() if color else None, category_id))
        return category_id

    def move_web_tags(self, tag_ids, category_name):
        category_name = category_name.strip()
        if len(category_name) > 300:
            raise ValueError("分类名称不能超过 300 字符")
        with self._lock, self.conn:
            cid = None
            if category_name:
                self.conn.execute("INSERT INTO category(name) VALUES(?) ON CONFLICT(name) DO NOTHING", (category_name,))
                cid = self.conn.execute("SELECT id FROM category WHERE name=?", (category_name,)).fetchone()[0]
            for tid in tag_ids:
                if not self.conn.execute("SELECT 1 FROM tag WHERE id=?", (tid,)).fetchone():
                    raise ValueError("所选标签已被移除")
                self.conn.execute("UPDATE tag SET category_id=? WHERE id=?", (cid, tid))

    def group_summaries(self, group_ids):
        if not group_ids:
            return {}
        marks = ",".join("?" * len(group_ids))
        with self._lock:
            rows = self.conn.execute(
                "SELECT g.id,COUNT(m.id) AS member_count,COALESCE(SUM(m.media_type='image'),0) AS image_count,"
                "COALESCE(SUM(m.media_type='animation'),0) AS animation_count, "
                "COALESCE(SUM(m.file_size),0) AS total_size FROM media g "
                "LEFT JOIN media_group mg ON mg.group_id=g.id LEFT JOIN media m ON m.id=mg.media_id "
                f"WHERE g.id IN ({marks}) AND g.media_type='group' GROUP BY g.id", group_ids).fetchall()
            previews = self.conn.execute(
                "SELECT group_id,media_id,width,height FROM (SELECT mg.group_id,mg.media_id,m.width,m.height,"
                "ROW_NUMBER() OVER(PARTITION BY mg.group_id ORDER BY mg.position) AS position "
                f"FROM media_group mg JOIN media m ON m.id=mg.media_id WHERE mg.group_id IN ({marks})) "
                "WHERE position<=4 ORDER BY group_id,position", group_ids).fetchall()
        result = {r["id"]: {**dict(r), "can_read": bool(r["member_count"] and r["member_count"] == r["image_count"] + r["animation_count"]), "previews": []} for r in rows}
        for row in previews:
            if not result[row["group_id"]]["previews"]:
                result[row["group_id"]].update(preview_width=row["width"], preview_height=row["height"])
            result[row["group_id"]]["previews"].append(row["media_id"])
        return result

    _ROAM_AVAILABLE = ("m.missing = 0 AND (m.media_type != 'group' OR EXISTS "
                       "(SELECT 1 FROM media member WHERE member.group_id = m.id AND member.missing = 0))")

    def web_media(self, spec, offset=0, limit=60, sort="newest", *, search_metadata=False,
                  available_only=False):
        orders = {"newest": "m.imported_at DESC, m.id DESC",
                  "published": _published_first_order_sql("m"),
                  "oldest": "m.imported_at, m.id", "name": "COALESCE(NULLIF(m.alias,''),m.original_name) COLLATE NOCASE, m.id",
                  "size": "m.file_size DESC, m.id DESC"}
        joins, where, params = self._where(spec.media_type, spec.keyword or None,
                                         spec.tag_ids or None, search_metadata=search_metadata,
                                         **spec.extra_filters())
        order = orders.get(sort, orders["newest"])
        if search_metadata and spec.keyword and sort in ("", "newest", None):
            order, params = _relevant_first(spec.keyword, order, params)
        if available_only:
            where += " AND " + self._ROAM_AVAILABLE
        with self._lock:
            return self.conn.execute(
                f"SELECT m.* FROM media m{joins} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                (*params, limit, offset)).fetchall()

    def roam_group_covers(self, group_ids):
        """Resolve an explicit cover or the first available visual member in reading order."""
        if not group_ids:
            return {}
        marks = ",".join("?" for _ in group_ids)
        with self._lock:
            rows = self.conn.execute(f"""
                SELECT g.id AS group_id, c.id, c.media_type, c.file_name, c.rel_path, c.width, c.height,
                       c.lossy_size, c.lossy_pending
                FROM media g JOIN media c ON c.id = COALESCE(
                    (SELECT id FROM media WHERE id=g.cover_media_id AND missing=0
                     AND media_type IN ('image','animation')),
                    (SELECT mg.media_id FROM media_group mg JOIN media m ON m.id=mg.media_id
                     WHERE mg.group_id=g.id AND m.missing=0 AND m.media_type IN ('image','animation','video')
                     ORDER BY mg.position, mg.media_id LIMIT 1))
                WHERE g.id IN ({marks}) AND g.media_type='group'""", group_ids).fetchall()
        return {r["group_id"]: dict(r) for r in rows}

    def _roam_source(self, scope, filters, available):
        joins, where, params = self._where(filters.media_type, filters.keyword.strip(),
                                           filters.tag_ids, search_metadata=True,
                                           **filters.extra_filters())
        if not scope.is_empty():
            sj, sw, sp = self._where(scope.media_type, scope.keyword, scope.tag_ids,
                                     search_metadata=True, **scope.extra_filters())
            where += f" AND m.id IN (SELECT m.id FROM media m{sj} WHERE {sw})"
            params = [*params, *sp]
        if available:
            where += f" AND {self._ROAM_AVAILABLE}"
        return f"FROM media m{joins} WHERE {where}", params

    def roam_discovery(self, mode, seed, previous, history, anchor, explore, scope, filters, limit=12, omit=()):
        """Rank IDs within the filtered library. Only fetch full records for the short list."""
        source, args = self._roam_source(scope, filters, True)
        today = self.now_iso()[:10]
        if mode == "older":
            source += " AND m.imported_at < ?"
            args.append(today)
        if mode == "anniversary":
            source += " AND substr(m.imported_at,1,4) < ? AND substr(m.imported_at,6,2)=?"
            args.extend((today[:4], today[5:7]))
        if omit:
            source += " AND m.id NOT IN (" + ",".join("?" * len(omit)) + ")"
            args.extend(omit)
        if mode == "similar":
            source += " AND m.id != ? AND m.id != COALESCE((SELECT group_id FROM media WHERE id=?),-1)"
            args.extend((anchor, anchor))

        def positions(items):
            first = {}
            for pos, mid in enumerate(items, 1):
                first.setdefault(mid, pos)
            return first

        def values(items):
            # Give SQLite integer affinity so it can index the lookups by id.
            return ("VALUES " + ",".join(f"(CAST(? AS INTEGER),{pos})" for pos in items.values())
                    if items else "SELECT NULL,0 WHERE 0")

        history, previous = positions(history), positions(previous)

        # The seed produces the same order for a page refresh. Shuffle inside each month
        # as well as across months, without materializing the library on the client.
        rng = random.Random(seed)
        multiplier = rng.randrange(1, 2147483647)
        shuffle = "(((m.id % 2147483647) * ? + ?) % 2147483647)" if mode != "random" else "random()"
        fields = "0 AS affinity, 65 AS distance"
        candidates = "SELECT * FROM sample"
        prefix = []
        if mode in ("similar", "mix", "surprise"):
            if mode == "similar":
                anchors = "SELECT ?"
                prefix.append(anchor)
            else:
                anchors = ("SELECT id FROM seen WHERE pos<=32 UNION SELECT id FROM "
                           "(SELECT id FROM media WHERE favorite=1 AND missing=0 ORDER BY imported_at DESC,id DESC LIMIT 32)")
            # Probe the few relations on this work, not every tag or author of
            # the anchors. Unary + keeps the IN test out of the composite index.
            fields = """(SELECT count(*) FROM media_tag rel WHERE rel.media_id=m.id AND +rel.tag_id IN
                             (SELECT tag_id FROM media_tag WHERE media_id IN (SELECT id FROM anchors)))
                       + 2*(SELECT count(*) FROM media_author rel WHERE rel.media_id=m.id AND +rel.author_id IN
                             (SELECT author_id FROM media_author WHERE media_id IN (SELECT id FROM anchors))) AS affinity"""
            if mode == "similar":
                fields += ", picture_distance(m.phash,(SELECT phash FROM media WHERE id=(SELECT id FROM anchors))) AS distance"
                candidates += " WHERE affinity>0 OR distance<=12"
            else:
                fields += ", 65 AS distance"
        else:
            anchors = "SELECT NULL WHERE 0"
        rank = {
            "older": "month_row, draw", "time": "month_row, draw",
            "forgotten": "last_seen DESC, draw",
            "anniversary": "same_day DESC, draw",
            "similar": "((distance<=12)*4 + affinity) DESC, distance, draw",
            "surprise": "affinity, last_seen DESC, draw",
            "random": "draw",
            "mix": "draw / 2147483647.0 + min(affinity,4) * (? - 50) / 100.0",
        }[mode]
        monthly = ("row_number() OVER (PARTITION BY period ORDER BY repeated, draw)"
                   if mode in ("older", "time") else "1")
        sql = f"""
            WITH seen(id,pos) AS MATERIALIZED ({values(history)}),
            prior(id,pos) AS MATERIALIZED ({values(previous)}),
            anchors(id) AS MATERIALIZED ({anchors}), sample AS (
                SELECT m.id, substr(m.imported_at,1,7) AS period, substr(m.imported_at,6,5)=? AS same_day,
                       COALESCE((SELECT 61-pos FROM prior WHERE prior.id=m.id),0) AS repeated,
                       COALESCE((SELECT pos FROM seen WHERE seen.id=m.id),999) AS last_seen,
                       {shuffle} AS draw, {fields}
                {source}
            ), ranked AS (SELECT *, {monthly} AS month_row FROM ({candidates}))
            SELECT id, affinity, distance FROM ranked ORDER BY repeated, {rank}, id LIMIT ?
        """
        params = [*history, *previous, *prefix, today[5:]]
        if mode != "random":
            params.extend((multiplier, rng.randrange(2147483647)))
        params.extend(args)
        if mode == "mix":
            params.append(explore)
        with self._lock:
            # Limit the sorted projection before fetching the full rows. get_media_many
            # restores the order supplied by the ranked query, including seeded ties.
            picked = {r["id"]: r for r in self.conn.execute(sql, (*params, limit))}
            rows = [dict(row, **dict(picked[row["id"]])) for row in self.get_media_many(picked)]
            covers = self.roam_group_covers([row["id"] for row in rows if row["media_type"] == "group"])
            for row in rows:
                if row["id"] in covers:
                    row["cover"] = covers[row["id"]]
            return rows

    def roam_page(self, scope, filters, offset, sort, month, timeline, seed, leading_ids=()):
        """Apply search within the saved scope; month counts cover the full filtered result."""
        source, params = self._roam_source(scope, filters, seed is not None)
        period = "COALESCE(strftime('%Y-%m',m.imported_at),'unknown')"
        order = {"name": "COALESCE(NULLIF(m.alias,''),m.original_name) COLLATE NOCASE,m.id",
                 "oldest": "m.imported_at,m.id", "size": "m.file_size DESC,m.id DESC"}.get(
                     sort, "m.imported_at DESC,m.id DESC")
        with self._lock:
            months = []
            if timeline:
                months = [dict(row) for row in self.conn.execute(
                    f"SELECT {period} AS month, COUNT(*) AS count {source} GROUP BY month "
                    "ORDER BY month='unknown', month DESC", params)]
                if month:
                    source += f" AND {period}=?"
                    params = [*params, month]
                order = f"({period}='unknown'), m.imported_at DESC, m.id DESC"
            columns = ("m.id,m.alias,m.original_name,m.file_name,m.media_type,m.width,m.height,"
                       "m.favorite,m.imported_at,m.missing")
            if not timeline and seed is None and self._combined_terms(filters.keyword, sort):
                rows, total = self._combined_page(source, params, filters.keyword, offset, 60, columns)
            else:
                total = self.conn.execute(f"SELECT COUNT(*) {source}", params).fetchone()[0]
                if not timeline and seed is None and filters.keyword and sort in ("", "newest", None):
                    order, params = _relevant_first(filters.keyword, order, params)
                if seed is not None:
                    order = "(((m.id % 2147483647) * ?) % 2147483647),m.id"
                    if leading_ids:
                        cases = " ".join(f"WHEN ? THEN {i}" for i in range(len(leading_ids)))
                        order = f"CASE m.id {cases} ELSE {len(leading_ids)} END, " + order
                    params = [*params, *leading_ids, 1 + seed % 2147483646]
                rows = self.conn.execute(
                    f"SELECT {columns} {source} ORDER BY {order} LIMIT 60 OFFSET ?",
                    (*params, offset)).fetchall()
            items = {r["id"]: {**dict(r), "tags": []} for r in rows}
            covers = self.roam_group_covers([r["id"] for r in rows if r["media_type"] == "group"])
            for gid, cover in covers.items():
                items[gid]["cover"] = cover
            if items:
                if filters.keyword:
                    for mid, hit in self._library_search_matches(list(items), filters.keyword).items():
                        items[mid]["search_match"] = hit
                marks = ",".join("?" * len(items))
                for r in self.conn.execute(
                    f"SELECT mt.media_id,t.id,t.name FROM media_tag mt JOIN tag t ON t.id=mt.tag_id "
                    f"WHERE mt.media_id IN ({marks}) ORDER BY t.name,t.id", tuple(items)):
                    tags = items[r["media_id"]]["tags"]
                    if len(tags) < 4:
                        tags.append({"id": r["id"], "name": r["name"]})
        return dict(items=list(items.values()), total=total, months=months, month=month)

    def web_roam_related(self, limit):
        """Rank by shared tags and authors from a bounded set of favorite works."""
        with self._lock:
            anchors = self.conn.execute(f"""
                SELECT id, alias, original_name FROM media m
                WHERE m.favorite = 1 AND {self._ROAM_AVAILABLE}
                ORDER BY m.imported_at DESC, m.id DESC
                LIMIT 8
            """).fetchall()
            if not anchors:
                return []
            anchor_ids = [row["id"] for row in anchors]
            marks = ",".join("?" * len(anchor_ids))
            _, visible, _ = self._where()
            rows = self.conn.execute(f"""
                WITH seed_tags AS (
                    SELECT tag_id, COUNT(*) AS votes, MAX(media_id) AS anchor_id
                    FROM media_tag WHERE media_id IN ({marks}) GROUP BY tag_id
                ), seed_authors AS (
                    SELECT author_id, COUNT(*) AS votes, MAX(media_id) AS anchor_id
                    FROM media_author WHERE media_id IN ({marks}) GROUP BY author_id
                ), shared AS (
                    SELECT candidate.media_id, seed.anchor_id, 3 AS weight,
                           3 * seed.votes AS points, tag.name AS reason
                    FROM seed_tags seed JOIN media_tag candidate USING (tag_id)
                    JOIN tag ON tag.id = seed.tag_id
                    UNION ALL
                    SELECT candidate.media_id, seed.anchor_id, 2, 2 * seed.votes, author.name
                    FROM seed_authors seed JOIN media_author candidate USING (author_id)
                    JOIN author ON author.id = seed.author_id
                ), ranked AS (
                    SELECT shared.*, SUM(points) OVER (PARTITION BY media_id) AS score,
                           ROW_NUMBER() OVER (
                               PARTITION BY media_id ORDER BY points DESC, weight DESC, anchor_id DESC, reason
                           ) AS choice
                    FROM shared JOIN media m ON m.id = shared.media_id
                    WHERE {visible} AND {self._ROAM_AVAILABLE} AND m.favorite = 0
                      AND (m.media_type != 'group' OR NOT EXISTS (
                          SELECT 1 FROM media member WHERE member.group_id = m.id AND member.favorite = 1
                      ))
                )
                SELECT m.*, ranked.reason, ranked.anchor_id, ranked.weight AS reason_weight
                FROM ranked JOIN media m ON m.id = ranked.media_id
                WHERE ranked.choice = 1
                ORDER BY ranked.score DESC, m.imported_at DESC, m.id DESC
                LIMIT ?
            """, (*anchor_ids, *anchor_ids, limit)).fetchall()
        names = {row["id"]: row["alias"] or row["original_name"] for row in anchors}
        return [{**dict(row), "anchor_name": names[row["anchor_id"]]} for row in rows]

    @staticmethod
    def _combined_terms(keyword, sort):
        # Broad single terms and explicit sorts often benefit from an indexed
        # LIMIT without materialization. Combine passes only for multi-term rank.
        if not keyword or sort not in ("", "newest", None):
            return False
        terms = _search_terms(keyword)
        return len(terms) > 1 and any(not negative for negative, _ in terms)

    def _combined_page(self, source, params, keyword, offset, limit, columns):
        """Count and rank the same filtered IDs. The caller holds the database lock."""
        order, values = _relevant_first(keyword, "m.imported_at DESC,m.id DESC", params)
        rows = [dict(row) for row in self.conn.execute(
            f"WITH hits AS MATERIALIZED (SELECT m.id {source}) "
            f"SELECT {columns}, (SELECT count(*) FROM hits) AS hit_count "
            f"FROM hits h JOIN media m ON m.id=h.id ORDER BY {order} LIMIT ? OFFSET ?",
            (*values, limit, offset))]
        total = 0
        if rows:
            for row in rows:
                total = row.pop("hit_count")
        elif offset or not limit:
            # A stale page still needs the true total so the UI can move back.
            total = self.conn.execute(f"SELECT COUNT(*) {source}", params).fetchone()[0]
        return rows, total

    def web_library_page(self, spec, offset, limit, sort):
        with self._lock:
            if self._combined_terms(spec.keyword, sort):
                joins, where, params = self._where(spec.media_type, spec.keyword, spec.tag_ids or None,
                                                   search_metadata=True, **spec.extra_filters())
                rows, total = self._combined_page(f"FROM media m{joins} WHERE {where}", params, spec.keyword,
                                                  offset, limit, "m.*")
            else:
                rows = self.web_media(spec, offset, limit, sort, search_metadata=True)
                total = self.count_media(spec.media_type, spec.keyword, spec.tag_ids or None,
                                         search_metadata=True, **spec.extra_filters())
            if spec.keyword and rows:
                matches = self._library_search_matches([row["id"] for row in rows], spec.keyword)
                rows = [dict(row, search_match=matches.get(row["id"])) for row in rows]
        return rows, total

    def _library_search_matches(self, media_ids, keyword):
        """Build one excerpt per visible result, preferring the work itself over its members."""
        keyword = _first_term(keyword)
        if not keyword or not media_ids:
            return {}
        pattern = _keyword_pattern(keyword)
        root_match, root_params = _media_keyword("root", keyword, True)
        member_match, member_params = _media_keyword("member", keyword, True)
        link_match = _like_fields("candidate", ("url", "alias"))
        marks = ",".join("?" for _ in media_ids)
        labels, label_params = "", []
        spelling = spelling_query(keyword)
        for field, kind, table, ref in _SEARCH_RELATIONS:
            match, values = _label_match(kind, pattern, spelling, "label.name")
            label_params.extend(values)
            priority = ""
            if kind == "tag" and spelling:
                priority = "label.name LIKE ? ESCAPE '\\' DESC, "
                label_params.append(pattern)
            labels += (f" (SELECT label.name FROM media_{kind} rel JOIN {table} label ON label.{ref}=rel.{kind}_id"
                       f" WHERE rel.media_id=hit.id AND {match}"
                       f" ORDER BY {priority}length(label.name), label.name LIMIT 1) AS {field},")
        rows = self.conn.execute(
            "SELECT root.id, hit.id AS hit_id, hit.alias, hit.original_name, hit.file_name, hit.notes, hit.description,"
            f"{labels}"
            " link.url, link.alias AS link_alias FROM media root JOIN media hit ON hit.id=COALESCE("
            f" CASE WHEN root.media_type='group' AND NOT COALESCE({root_match}, 0) THEN ("
            " SELECT member.id FROM media member LEFT JOIN media_group position"
            " ON position.group_id=root.id AND position.media_id=member.id"
            f" WHERE member.group_id=root.id AND {member_match}"
            " ORDER BY position.position, member.id LIMIT 1) END, root.id)"
            " LEFT JOIN media_link link ON link.rowid=("
            " SELECT candidate.rowid FROM media_link candidate"
            f" WHERE candidate.media_id=hit.id AND ({link_match}) ORDER BY candidate.rowid LIMIT 1)"
            f" WHERE root.id IN ({marks})",
            (*label_params, *root_params, *member_params, pattern, pattern, *media_ids),
        )
        # SQLite LIKE folds ASCII case only. Use the same rules when locating the highlight.
        needle = re.compile(re.escape(keyword), re.IGNORECASE | re.ASCII)
        matches = {}
        for row in rows:
            member = (row["alias"] or row["original_name"]) if row["hit_id"] != row["id"] else None
            fields = ("notes", "description", "url", "link_alias", *_MEDIA_NAME_FIELDS, "file_name",
                      *(rel[0] for rel in _SEARCH_RELATIONS))
            for field in sorted(fields, key=lambda k: len(row[k] or "") != len(keyword)):
                excerpt = _search_excerpt(row[field], needle)
                if excerpt is not None:
                    matches[row["id"]] = dict(excerpt, field=field, member=member)
                    break
            else:
                # A spelling match has no literal substring. Show the original label.
                for field in ("tag", "tag_alias"):
                    name = row[field]
                    if name:
                        matches[row["id"]] = dict(before="", match=name[:80], after="…" if len(name) > 80 else "",
                                                  field=field, member=member)
                        break
        return matches

    def group_page(self, group_id, offset=0, limit=60):
        with self._lock:
            return self.conn.execute(
                "SELECT m.* FROM media_group g JOIN media m ON m.id=g.media_id "
                "WHERE g.group_id=? ORDER BY g.position LIMIT ? OFFSET ?",
                (group_id, limit, offset)).fetchall()

    def group_member_index(self, group_id, media_id):
        """Find the ordered member offset without loading every group member."""
        with self._lock:
            row = self.conn.execute(
                "SELECT (SELECT COUNT(*) FROM media_group earlier "
                "WHERE earlier.group_id=g.group_id AND earlier.position<g.position) AS ordinal "
                "FROM media_group g WHERE g.group_id=? AND g.media_id=?",
                (group_id, media_id)).fetchone()
        return row['ordinal'] if row is not None else None

    def web_cover_candidates(self, keyword="", offset=0, images_only=False):
        clause = "m.media_type IN ('image','animation')" if images_only else "m.media_type IN ('image','animation','video')"
        pattern = "%" + keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where = f"{clause} AND m.missing=0 AND (m.original_name LIKE ? ESCAPE '\\' OR COALESCE(m.alias,'') LIKE ? ESCAPE '\\')"
        with self._lock:
            total = self.conn.execute(f"SELECT COUNT(*) FROM media m WHERE {where}", (pattern, pattern)).fetchone()[0]
            rows = self.conn.execute(f"SELECT m.* FROM media m WHERE {where} ORDER BY m.id DESC LIMIT 60 OFFSET ?",
                                     (pattern, pattern, offset)).fetchall()
        return rows, total

    def list_media(self, media_type=None, keyword=None, tag_ids=None,
                   offset=0, limit=60, **filters):
        joins, where, params = self._where(
            media_type, keyword, tag_ids, collapse=True, **filters
        )
        sql = (f"SELECT m.* FROM media m{joins} WHERE {where} "
               "ORDER BY m.imported_at DESC, m.id DESC LIMIT ? OFFSET ?")
        with self._lock:
            return self.conn.execute(sql, (*params, limit, offset)).fetchall()

    def count_media(self, media_type=None, keyword=None, tag_ids=None, **filters) -> int:
        joins, where, params = self._where(
            media_type, keyword, tag_ids, collapse=True, **filters
        )
        sql = f"SELECT COUNT(*) AS c FROM media m{joins} WHERE {where}"
        with self._lock:
            return self.conn.execute(sql, tuple(params)).fetchone()["c"]

    def list_individual_media(self, media_type=None, keyword=None,
                              tag_ids=None, offset=0, limit=2000):
        """列出单个媒体（不含组，也不受组影响），用于选择文件。"""
        joins, where, params = self._where(
            media_type, keyword, tag_ids, collapse=False
        )
        clauses = f"{where} AND m.media_type <> 'group'"
        sql = (f"SELECT m.* FROM media m{joins} WHERE {clauses} "
               "ORDER BY m.imported_at DESC, m.id DESC LIMIT ? OFFSET ?")
        with self._lock:
            return self.conn.execute(sql, (*params, limit, offset)).fetchall()

    def list_media_raw(self, media_type=None, keyword=None, tag_ids=None,
                       offset=0, limit=10 ** 9, *, tag_mode="all"):
        """列出所有记录（含组与组内媒体），用于导出/缩略图重建。"""
        joins, where, params = self._where(
            media_type, keyword, tag_ids, collapse=False, tag_mode=tag_mode
        )
        sql = (f"SELECT m.* FROM media m{joins} WHERE {where} "
               "ORDER BY m.imported_at DESC, m.id DESC LIMIT ? OFFSET ?")
        with self._lock:
            return self.conn.execute(sql, (*params, limit, offset)).fetchall()

    def list_browse_media(self, media_types=None, include_tag_ids=None,
                          exclude_tag_ids=None, keyword=None):
        """漫游页数据：按类型/标签筛选，排除组与隐藏封面，不排序（由调用方排序）。"""
        joins, where, params = self._where(
            None, keyword or None, include_tag_ids or None, collapse=True,
            exclude_tag_ids=exclude_tag_ids or None,
        )
        clauses = [where, "m.media_type <> 'group'"]
        params = list(params)
        if media_types:
            marks = ",".join("?" * len(media_types))
            clauses.append(f"m.media_type IN ({marks})")
            params.extend(media_types)
        sql = f"SELECT m.* FROM media m{joins} WHERE {' AND '.join(clauses)}"
        with self._lock:
            return self.conn.execute(sql, tuple(params)).fetchall()

    def tool_picker(self, kinds, keyword, offset):
        """Flat picker including members. Never send stored paths or source metadata."""
        joins, where, args = self._where(keyword=keyword, collapse=False, search_metadata=True)
        marks = ",".join("?" * len(kinds))
        clause = f"FROM media m{joins} WHERE {where} AND m.missing=0 AND m.media_type IN ({marks})"
        if "animation" in kinds and "image" not in kinds:
            clause += " AND (m.media_type!='animation' OR lower(m.rel_path) LIKE '%.mp4')"
        if "animation" in kinds and "video" not in kinds:
            # APNG may have been registered as a static PNG. Confirm the header only on submission.
            clause += """ AND (lower(m.rel_path) LIKE '%.gif' OR lower(m.rel_path) LIKE '%.webp'
                OR lower(m.rel_path) LIKE '%.png' OR lower(m.rel_path) LIKE '%.apng')"""
        with self._lock:
            total = self.conn.execute("SELECT COUNT(*) " + clause, (*args, *kinds)).fetchone()[0]
            rows = self.conn.execute(f"""SELECT m.id,m.alias,m.original_name,m.width,m.height,
                    m.file_size,m.media_type,m.duration {clause}
                    ORDER BY m.imported_at DESC, m.id DESC LIMIT 36 OFFSET ?""",
                    (*args, *kinds, offset)).fetchall()
        return dict(total=total, items=[dict(row) for row in rows])

    def tool_statistics(self):
        """Use physical entries for every count, including members, never their group twice."""
        with self._lock:
            def query(sql):
                return [list(row) for row in self.conn.execute(sql)]

            base = " FROM media m WHERE media_type!='group' "
            def ranking(table):
                return query(f"""SELECT t.name,COUNT(*) FROM {table} t
                    JOIN media_{table} a ON a.{table}_id=t.id JOIN media m ON m.id=a.media_id
                    WHERE m.media_type!='group' GROUP BY t.id ORDER BY 2 DESC,t.id LIMIT 10""")

            return dict(
                totals=query("SELECT COUNT(*),SUM(favorite),SUM(missing),SUM(file_size)" + base)[0],
                types=query("SELECT media_type,COUNT(*),SUM(file_size)" + base + "GROUP BY 1 ORDER BY 2 DESC"),
                months=query("SELECT substr(imported_at,1,7),COUNT(*)" + base + "GROUP BY 1 ORDER BY 1 DESC LIMIT 12"),
                authors=ranking("author"), tags=ranking("tag"),
                hosts=query("""SELECT host,COUNT(DISTINCT media_id) FROM media_link l
                    JOIN media m ON m.id=l.media_id WHERE media_type!='group' AND host!=''
                    GROUP BY host ORDER BY 2 DESC,host LIMIT 10"""))

    def exhibit_subject(self, kind, seed):
        table,link,key=("author","media_author","author_id") if kind=="author" else ("tag","media_tag","tag_id")
        with self._lock:
            query=f"""SELECT a.id,a.name FROM {table} a WHERE EXISTS(
                    SELECT 1 FROM {link} l JOIN media m ON m.id=l.media_id
                    WHERE l.{key}=a.id AND m.media_type='image' AND NOT m.missing)"""
            count=self.conn.execute("SELECT COUNT(*) FROM ("+query+")").fetchone()[0]
            if count:
                return self.conn.execute(query+" ORDER BY a.id LIMIT 1 OFFSET ?",(seed%count,)).fetchone()
            return None

    def visual_index_page(self, before, limit):
        with self._lock:
            return self.conn.execute(
                "SELECT id FROM media WHERE id < ? AND media_type='image' AND missing=0 ORDER BY id DESC LIMIT ?",
                (before, limit)).fetchall()

    def tool_scan(self, kind):
        # Fetch bounded pages under the lock. Yield only after releasing it for image IO.
        statements = {
            "visual": """SELECT m.id, m.imported_at,
                m.original_name || ' ' || COALESCE(m.alias,'') || ' ' || substr(COALESCE(m.description,''),1,500) name,
                (SELECT json_group_array(tag_id) FROM media_tag WHERE media_id=m.id) tag_ids,
                (SELECT json_group_array(author_id) FROM media_author WHERE media_id=m.id) author_ids,
                (SELECT json_group_array(t.name) FROM media_tag mt JOIN tag t ON t.id=mt.tag_id WHERE mt.media_id=m.id) tags,
                (SELECT json_group_array(ta.name) FROM media_tag mt JOIN tag_alias ta ON ta.tag_id=mt.tag_id WHERE mt.media_id=m.id) aliases,
                (SELECT group_concat(a.name||' '||COALESCE(aa.name,''),' ') FROM media_author ma
                 JOIN author a ON a.id=ma.author_id LEFT JOIN author_alias aa ON aa.author_id=a.id WHERE ma.media_id=m.id) authors
                FROM media m WHERE m.media_type='image' AND NOT m.missing ORDER BY m.id""",
            "lookup": """SELECT id,phash,sha256,lossy_sha256 FROM media
                         WHERE media_type='image' AND missing=0 ORDER BY id""",
            "colors": """SELECT id FROM media WHERE media_type='image' AND missing=0 ORDER BY id""",
            "audit": """SELECT m.id,m.missing,m.file_size,m.width,m.height,m.media_type,
                NOT EXISTS(SELECT 1 FROM media_link WHERE media_id=m.id) no_source,
                NOT EXISTS(SELECT 1 FROM media_tag WHERE media_id=m.id) no_tag,
                NOT EXISTS(SELECT 1 FROM media_author WHERE media_id=m.id) no_author
                FROM media m WHERE media_type!='group' ORDER BY m.id""",
            "capture": """SELECT work_key,position,total,media_id,group_id,missing
                FROM capture_member JOIN media ON media.id=media_id WHERE total>1
                ORDER BY work_key,position""",
            "series": """SELECT g.group_id,m.original_name FROM media_group g
                JOIN media m ON m.id=g.media_id WHERE m.media_type IN ('image','animation')
                ORDER BY g.group_id,g.position,g.media_id"""
        }
        sql = statements[kind]
        with self._lock:
            cursor = self.conn.execute(sql)
        try:
            while True:
                with self._lock:
                    batch = cursor.fetchmany(400)
                if not batch:
                    break
                yield from batch
        finally:
            with self._lock:
                cursor.close()

    def list_images_with_phash(self):
        with self._lock:
            return self.conn.execute(
                """SELECT id, phash, file_name, original_name, file_size,
                          width, height, rel_path
                   FROM media
                   WHERE media_type = 'image' AND missing = 0
                         AND phash IS NOT NULL AND phash <> ''"""
            ).fetchall()

    # ------------------------------------------------------------ 组
    @contextmanager
    def _group_file_write(self):
        with self._lock:
            if self._file_changes is not None:
                yield self._file_changes
                return
            changes = self._file_changes = group_files.GroupFileChanges()
            try:
                with self.conn:
                    yield changes
                    self._apply_group_folders(changes)
            except BaseException as error:
                changes.rollback()
                if isinstance(error, OSError):
                    raise group_files.GroupFolderBusy('无法整理媒体文件夹，本次更改已撤回。请关闭占用文件的程序，并检查目录权限和磁盘后重试。') from error
                raise
            finally:
                self._file_changes = None
            changes.cleanup(changes.obsolete)

    def registered_group_folders(self):
        with self._lock:
            return {group_files.folder_path(row['name'], row['nested'])
                    for row in self.conn.execute('SELECT name,nested FROM group_folder')}

    def group_folder_relative(self, group_id):
        with self._lock:
            row = self.conn.execute("SELECT name,nested FROM group_folder WHERE group_id=?", (group_id,)).fetchone()
            return group_files.folder_relative(row['name'], row['nested']) if row else None

    def group_folder_name(self, group_id):
        with self._lock:
            row = self.conn.execute("SELECT name FROM group_folder WHERE group_id=?", (group_id,)).fetchone()
            return row[0] if row else None

    def is_group_directory(self, name):
        if name == group_files.GROUPS_DIR_NAME:
            return True
        with self._lock:
            return self.conn.execute("SELECT 1 FROM group_folder WHERE name=? AND nested=0", (name,)).fetchone() is not None

    def check_media_parent(self, directory):
        directory.relative_to(paths.MEDIA_DIR)
        while directory != paths.MEDIA_DIR and not directory.is_dir():
            relative = directory.relative_to(paths.DATA_DIR).as_posix()
            with self._lock:
                if self.conn.execute("SELECT 1 FROM media WHERE rel_path=? COLLATE NOCASE", (relative,)).fetchone():
                    raise ValueError(f"不能创建目录：{relative} 已是一个媒体文件的保留路径。")
            directory = directory.parent

    def _prepare_group_folder(self, group_id, changes):
        row = self.get_media(group_id)
        prior = self.conn.execute("SELECT * FROM group_folder WHERE group_id=?", (group_id,)).fetchone()
        if not row:
            if prior:
                changes.obsolete.add(group_files.folder_path(prior['name'], prior['nested']))
                self.conn.execute("DELETE FROM group_folder WHERE group_id=?", (group_id,))
            return None
        if row['media_type'] != 'group':
            raise ValueError("请选择一个组")
        # Clearing a display title should keep the existing directory and its members in place.
        label = group_files.component(row['alias'] or row['original_name'] or (prior['label'] if prior else '未命名组'))
        same_label = prior is not None and prior['label'] == label
        if same_label and prior['nested']:
            folder = group_files.folder_path(prior['name'])
            changes.mkdir(folder)
            return folder
        container = group_files.folder_path(group_files.GROUPS_DIR_NAME, nested=False)
        if not container.is_dir() and (os.path.lexists(container) or self.conn.execute(
            "SELECT 1 FROM media WHERE rel_path=? COLLATE NOCASE", (container.relative_to(paths.DATA_DIR).as_posix(),)
        ).fetchone()):
            raise ValueError("媒体目录中的「组」名称已被文件占用，请先处理同名文件，再检索媒体路径。")
        first_name = prior['name'] if same_label else label
        index = 1
        while True:
            name = first_name if index == 1 else f"{label} ({index})"
            candidate = paths.from_rel(group_files.folder_relative(name))
            relative = candidate.relative_to(paths.DATA_DIR).as_posix()
            prefix = relative.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '/%'
            reserved = self.conn.execute("SELECT 1 FROM group_folder WHERE name=? AND group_id<>?", (name, group_id)).fetchone()
            if not reserved and candidate in changes.previous_folders and not self.conn.execute(
                "SELECT 1 FROM media WHERE (rel_path=? COLLATE NOCASE OR rel_path LIKE ? ESCAPE '!') "
                "AND group_id IS NOT ? LIMIT 1", (relative, prefix, group_id)
            ).fetchone():
                break
            if not reserved and not os.path.lexists(candidate) and not self.conn.execute(
                "SELECT 1 FROM media WHERE rel_path=? COLLATE NOCASE OR rel_path LIKE ? ESCAPE '!' LIMIT 1", (relative, prefix)
            ).fetchone():
                break
            index += 1
        if prior:
            changes.obsolete.add(group_files.folder_path(prior['name'], prior['nested']))
        folder = group_files.folder_path(name)
        changes.mkdir(folder)
        self.conn.execute("INSERT INTO group_folder(group_id,label,name,nested) VALUES(?,?,?,1) ON CONFLICT(group_id) DO UPDATE SET "
                          "label=excluded.label,name=excluded.name,nested=1", (group_id, label, name))
        return folder

    def _apply_group_folders(self, changes):
        folders = {}
        for group_id in sorted(changes.groups):
            folders[group_id] = self._prepare_group_folder(group_id, changes)
            changes.members.update(self.get_group_media_ids(group_id))
        members = sorted(changes.members)
        rows = (row for start in range(0, len(members), 200) for row in self.get_media_many(members[start:start + 200]))
        for row in rows:
            media_id = row['id']
            if row['media_type'] == 'group':
                continue
            group_id = row['group_id']
            home = row['ungrouped_path']
            if not group_id and not home and row['media_type'] not in group_files.STANDALONE_TYPES:
                continue
            if group_id:
                if group_id not in folders:
                    folders[group_id] = self._prepare_group_folder(group_id, changes)
                folder = folders[group_id]
                if home and paths.from_rel(row['rel_path']).parent == folder:
                    continue
                source = group_files.media_path(row['rel_path'])
                if not home:
                    home = row['rel_path'] if source.parent != folder else (paths.MEDIA_DIR / source.name).relative_to(paths.DATA_DIR).as_posix()
                    self.conn.execute("UPDATE media SET ungrouped_path=? WHERE id=?", (home, media_id))
                target = folder / source.name
            else:
                source = group_files.media_path(row['rel_path'])
                target = group_files.media_path(home) if home else source
                parts = target.relative_to(paths.MEDIA_DIR).parts
                if len(parts) > 1 and self.is_group_directory(parts[0]):
                    target = paths.MEDIA_DIR / target.name
                before_type = target.relative_to(paths.DATA_DIR).as_posix()
                after_type = group_files.standalone_relative(before_type, row['media_type'])
                target = group_files.media_path(after_type)
            if source != target:
                try:
                    mode = source.stat().st_mode
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(mode):
                    raise ValueError("只允许移动媒体文件")
                base = target
                index = 1
                while True:
                    relative = target.relative_to(paths.DATA_DIR).as_posix()
                    if not os.path.lexists(target) and not self.conn.execute(
                        "SELECT 1 FROM media WHERE rel_path=? COLLATE NOCASE AND id<>? LIMIT 1", (relative, media_id)
                    ).fetchone():
                        break
                    index += 1
                    target = base.with_name(f"{base.stem} ({index}){base.suffix}")
                self.check_media_parent(target.parent)
                changes.move(source, target)
                self.conn.execute("UPDATE media SET rel_path=?,file_name=? WHERE id=?", (relative, target.name, media_id))
                if not group_id and before_type != after_type:
                    self.conn.execute("UPDATE media SET layout_source_path=COALESCE(layout_source_path,?) WHERE id=?",
                                      (before_type, media_id))
            if not group_id and home:
                self.conn.execute("UPDATE media SET ungrouped_path=NULL WHERE id=?", (media_id,))

    def sync_member_folder(self, media_id):
        with self._group_file_write() as changes:
            changes.members.add(media_id)
            legacy = self.conn.execute("SELECT g.group_id FROM group_folder g JOIN media m ON m.group_id=g.group_id "
                                       "WHERE m.id=? AND g.nested=0", (media_id,)).fetchone()
            if legacy:
                changes.groups.add(legacy[0])

    def merge_group_members(self, group_id, members, directory=None, nested=True, folder_label=None):
        with self._group_file_write():
            incoming = self.get_media_many(members)
            eligible = [row for row in incoming if row['group_id'] in (None, group_id)]
            if directory and not self.group_folder_name(group_id):
                group = self.get_media(group_id)
                label = group_files.component(group['alias'] or group['original_name'] or folder_label or '未命名组')
                reserved = self.conn.execute("SELECT 1 FROM group_folder WHERE name=?", (directory,)).fetchone()
                if re.fullmatch(re.escape(label) + r'(?: \([0-9]+\))?', directory) and not reserved:
                    folder = group_files.folder_path(directory, nested)
                    expected = {paths.from_rel(row['rel_path']) for row in eligible}
                    if folder.is_dir() and any(path.parent == folder for path in expected) and all(
                            path in expected and path.is_file() and not path.is_symlink() for path in folder.iterdir()):
                        self.conn.execute("INSERT INTO group_folder(group_id,label,name,nested) VALUES (?,?,?,?)",
                                          (group_id, label, directory, int(bool(nested))))
            ordered = dict.fromkeys([*self.get_group_media_ids(group_id), *(row['id'] for row in eligible)])
            self._write_group_members(group_id, list(ordered), None)
        self.retry_group_cover(group_id)
        return len(incoming) - len(eligible)

    def sync_group_folders(self, cancel_event=None, previous_folders=(), progress_cb=None):
        after = 0
        processed = 0
        pending = 0
        first_error = None
        while True:
            with self._lock:
                rows = self.conn.execute("SELECT id,media_type FROM media WHERE id>? AND (media_type='group' OR "
                                         "(group_id IS NULL AND (ungrouped_path IS NOT NULL OR (missing=0 AND "
                                         f"media_type IN ({_STANDALONE_TYPE_PARAMS}) AND rel_path NOT LIKE "
                                         "('media/' || media_type || '/%'))))) ORDER BY id LIMIT 60",
                                         (after, *group_files.STANDALONE_TYPES)).fetchall()
            if not rows:
                break
            if progress_cb:
                progress_cb(processed, 0, f'正在整理库内媒体目录，已检查 {processed} 项')
            for row in rows:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("已取消媒体文件夹整理")
                after = row['id']
                processed += 1
                try:
                    with self._group_file_write() as changes:
                        changes.previous_folders = previous_folders
                        (changes.groups if row['media_type'] == 'group' else changes.members).add(after)
                except ValueError as error:
                    pending += 1
                    if first_error is None:
                        first_error = str(error)
        return {'folder_pending': pending, 'group_message': f'路径检索完成，{pending} 项文件夹整理待重试：{first_error}'} if pending else {}

    def create_group(self, name, media_ids) -> int:
        return self._save_group_members(None, media_ids, (name or "").strip() or "组")

    def set_group_items(self, group_id, media_ids, *, name=None) -> None:
        self._save_group_members(group_id, media_ids, name)

    def create_import_group(self, name, media_ids, *, new_ids, include_existing_ungrouped, metadata=None):
        ordered = list(dict.fromkeys(media_ids))
        if len(ordered) < 2:
            return {"group_message": "未创建组。去重后只剩 1 项媒体，组成一个组至少需要 2 项。"}
        with self._group_file_write():
            # Take the SQLite write lock before reading ownership. Another editor
            # must not be able to put a member in a group between the check and insert.
            self.conn.execute("BEGIN IMMEDIATE")
            marks = ",".join("?" * len(ordered))
            members = self.conn.execute(
                f"SELECT group_id, imported_at FROM media WHERE id IN ({marks}) AND media_type <> 'group'", ordered
            ).fetchall()
            if len(members) != len(ordered):
                raise ValueError("待分组的媒体已发生变化")
            group_ids = {row["group_id"] for row in members}
            if group_ids != {None}:
                if len(group_ids) == 1:
                    gid = next(iter(group_ids))
                    existing_name = self.get_media(gid)["original_name"]
                    caption = f"「{existing_name}」" if existing_name else ""
                    return {"existing_group_id": gid, "group_message": f"已沿用原组{caption}，保留原有成员和顺序。"}
                return {"group_message": "未创建组。部分媒体已有组归属，已保留各项的原有归属。"}
            if not include_existing_ungrouped and not new_ids.issuperset(ordered):
                return {"group_message": "未创建组。本批含库中已有的独立媒体，已保留为独立媒体。"}
            received_at = max(row["imported_at"] for row in members)
            gid, _ = self._write_group_members(None, ordered, name, received_at=received_at)
            if metadata:
                self.save_editor([dict(metadata, id=gid)])
        self.retry_group_cover(gid)
        caption = f"「{name}」" if name else ""
        return {"group_id": gid, "group_message": f"已创建组{caption}，共 {len(ordered)} 项媒体。"}

    def _save_group_members(self, group_id, media_ids, name, positions=None):
        ordered = list(dict.fromkeys(mid for mid in media_ids if mid and mid != group_id))
        with self._group_file_write():
            group_id, affected = self._write_group_members(group_id, ordered, name, positions)
        if self._file_changes is None:
            for gid in affected:
                self.retry_group_cover(gid)
        return group_id

    def _write_group_members(self, group_id, ordered, name, positions=None, *, received_at=None):
        """Update membership and inherited annotations in the caller's write transaction."""
        if group_id is None:
            group_id = self.conn.execute(
                """INSERT INTO media (file_name, rel_path, original_name, media_type, imported_at)
                   VALUES (?,?,?,'group',?)""",
                (name or "未命名组", f"__group__/{uuid.uuid4().hex}", name, received_at or self.now_iso()),
            ).lastrowid
        elif name is not None:
            self.conn.execute("UPDATE media SET alias=CASE WHEN alias=original_name THEN ? ELSE alias END, "
                              "original_name=?, file_name=? WHERE id=?", (name, name, name, group_id))
        affected = {group_id}
        self._file_changes.members.update(self.get_group_media_ids(group_id))
        self.conn.execute("UPDATE media SET group_id=NULL WHERE group_id=?", (group_id,))
        self.conn.execute("DELETE FROM media_group WHERE group_id=?", (group_id,))
        if ordered:
            marks = ",".join("?" * len(ordered))
            affected.update(row[0] for row in self.conn.execute(
                f"SELECT DISTINCT group_id FROM media_group WHERE media_id IN ({marks})", ordered
            ))
            self.conn.execute(f"DELETE FROM media_group WHERE media_id IN ({marks})", ordered)
            self.conn.executemany(
                "INSERT INTO media_group (group_id,media_id,position) VALUES (?,?,?)",
                ((group_id, mid, positions[mid] if positions else pos) for pos, mid in enumerate(ordered)),
            )
            self.conn.execute(f"UPDATE media SET group_id=? WHERE id IN ({marks})",
                              (group_id, *ordered))
        self._file_changes.groups.update(affected)
        for gid in affected:
            self._refresh_group_relation(gid, "media_tag", "tag_id")
            self._refresh_group_relation(gid, "media_author", "author_id")
            self.conn.execute("INSERT OR IGNORE INTO pending_group_cover VALUES (?)", (gid,))
        return group_id, affected

    def add_to_group(self, group_id, media_ids) -> None:
        with self._lock:
            self.set_group_items(group_id, [*self.get_group_media_ids(group_id), *media_ids])

    def remove_from_group(self, group_id, media_ids) -> None:
        removed = set(media_ids)
        with self._lock:
            order = [mid for mid in self.get_group_media_ids(group_id) if mid not in removed]
            self.set_group_items(group_id, order)

    def get_group_media_ids(self, group_id) -> list:
        with self._lock:
            rows = self.conn.execute(
                "SELECT media_id FROM media_group WHERE group_id = ? "
                "ORDER BY position, media_id",
                (group_id,),
            ).fetchall()
        return [row["media_id"] for row in rows]

    def get_group_items(self, group_id):
        return self.get_media_many(self.get_group_media_ids(group_id))

    def count_group_items(self, group_id) -> int:
        with self._lock:
            return self.conn.execute(
                "SELECT COUNT(*) AS c FROM media_group WHERE group_id = ?",
                (group_id,),
            ).fetchone()["c"]

    def get_group_id_for_media(self, media_id):
        row = self.get_media(media_id)
        return None if row is None else row["group_id"]

    def mobile_files(self, after, *, everything=False, favorites=False, tags=(), groups=(), items=()):
        """Cursor page for offline copies, including individual group members."""
        clauses, params = [], [after]
        if everything:
            clauses.append("1")
        if favorites:
            clauses.append("(m.favorite=1 OR g.favorite=1)")
        for values, condition in (
            (items, "m.id IN ({})"), (groups, "m.group_id IN ({})"),
            (tags, "EXISTS (SELECT 1 FROM media_tag t WHERE t.media_id IN (m.id,m.group_id) AND t.tag_id IN ({}))")
        ):
            if values:
                clauses.append(condition.format(",".join("?" for _ in values)))
                params.extend(values)
        if not clauses:
            return []
        with self._lock:
            return [dict(row) for row in self.conn.execute(f"""
                SELECT m.id, m.original_name, m.alias, m.media_type, m.file_name,
                       COALESCE(m.lossy_size,m.file_size) AS file_size,
                       COALESCE(m.lossy_sha256, m.sha256) AS digest, m.imported_at
                FROM media m LEFT JOIN media g ON g.id=m.group_id
                WHERE m.id>? AND m.missing=0 AND m.media_type NOT IN ('group','other')
                  AND ({" OR ".join(clauses)}) ORDER BY m.id LIMIT 60
            """, params)]

    def list_groups(self):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM media WHERE media_type = 'group' "
                "ORDER BY imported_at DESC, id DESC"
            ).fetchall()

    def rename_group(self, group_id, name) -> None:
        name = (name or "").strip() or "组"
        with self._group_file_write() as changes:
            changes.groups.add(group_id)
            self.conn.execute(
                "UPDATE media SET alias=CASE WHEN alias=original_name THEN ? ELSE alias END, "
                "original_name = ?, file_name = ? WHERE id = ?", (name, name, name, group_id),
            )

    def delete_group(self, group_id) -> None:
        """删除组本身，组内媒体保留并解除指向。"""
        with self._group_file_write() as changes:
            changes.groups.add(group_id)
            changes.members.update(self.get_group_media_ids(group_id))
            self.conn.execute(
                "UPDATE media SET group_id = NULL WHERE group_id = ?",
                (group_id,),
            )
            self.conn.execute("DELETE FROM media WHERE id = ?", (group_id,))

    def retry_group_cover(self, group_id):
        with self._lock:
            if self.conn.execute("SELECT 1 FROM pending_group_cover WHERE group_id=?",
                                 (group_id,)).fetchone():
                self.refresh_group_cover(group_id)

    def refresh_group_cover(self, group_id) -> None:
        """Refresh the small cached JPEG, retrying Windows file-sharing conflicts on next use."""
        from .importer import thumbnail_path
        target = thumbnail_path(group_id)
        with self._lock, self.conn:
            try:
                self._write_group_cover(group_id, target)
            except PermissionError as exc:
                failed_path = exc.filename2 or exc.filename
                if (getattr(exc, "winerror", None) not in (5, 32, 33)
                        or not failed_path or Path(failed_path) != target):
                    raise
                self.conn.execute("INSERT OR IGNORE INTO pending_group_cover VALUES (?)", (group_id,))
                return
            self.conn.execute("DELETE FROM pending_group_cover WHERE group_id=?", (group_id,))

    def _write_group_cover(self, group_id, target):
        from .config_io import thumbnail_state
        from .importer import thumbnail_path
        if thumbnail_state(target) == "blocked":
            return
        for row in self.get_group_items(group_id):
            source = thumbnail_path(row["id"])
            if row["media_type"] in ("image", "animation", "video") and thumbnail_state(source) == "ready":
                target.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as tmp:
                    staged = Path(tmp.name)
                try:
                    shutil.copyfile(source, staged)
                    staged.replace(target)
                    return
                finally:
                    staged.unlink(missing_ok=True)
        target.unlink(missing_ok=True)

    def _refresh_group_relation(self, group_id, table, field):
        """Recalculate inherited rows in the caller's transaction, preserving manual rows."""
        self.conn.execute(f"DELETE FROM {table} WHERE media_id=? AND auto=1", (group_id,))
        self.conn.execute(
            f"INSERT OR IGNORE INTO {table}(media_id,{field},auto) "
            f"SELECT DISTINCT ?,m.{field},1 FROM media_group g "
            f"JOIN {table} m ON m.media_id=g.media_id WHERE g.group_id=?",
            (group_id, group_id),
        )

    def refresh_group_tags(self, group_id) -> None:
        with self._lock, self.conn:
            self._refresh_group_relation(group_id, "media_tag", "tag_id")

    def refresh_group_authors(self, group_id) -> None:
        with self._lock, self.conn:
            self._refresh_group_relation(group_id, "media_author", "author_id")

    # ------------------------------------------------------------ 分类
    def list_categories(self):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM category ORDER BY name COLLATE NOCASE"
            ).fetchall()

    def get_category(self, category_id):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM category WHERE id = ?", (category_id,)
            ).fetchone()

    def add_category(self, name) -> int:
        name = (name or "").strip()
        if not name:
            raise ValueError("分类名不能为空")
        with self._lock:
            if self.conn.execute(
                "SELECT 1 FROM category WHERE name = ?", (name,)
            ).fetchone():
                raise ValueError(f"分类“{name}”已存在")
            cur = self.conn.execute(
                "INSERT INTO category (name) VALUES (?)", (name,)
            )
            self.conn.commit()
            return cur.lastrowid

    def rename_category(self, category_id, name) -> None:
        name = (name or "").strip()
        if not name:
            raise ValueError("分类名不能为空")
        with self._lock:
            row = self.conn.execute(
                "SELECT id FROM category WHERE name = ? AND id <> ?",
                (name, category_id),
            ).fetchone()
            if row:
                raise ValueError(f"分类“{name}”已存在")
            self.conn.execute(
                "UPDATE category SET name = ? WHERE id = ?", (name, category_id)
            )
            self.conn.commit()

    def delete_category(self, category_id) -> None:
        with self._lock, self.conn:
            # Merge same-name tags before ON DELETE SET NULL can collide.
            duplicates = self.conn.execute(
                "SELECT t.id AS source, u.id AS target FROM tag t "
                "JOIN tag u ON u.name = t.name AND u.category_id IS NULL "
                "WHERE t.category_id = ?", (category_id,),
            ).fetchall()
            for row in duplicates:
                self._merge_tag(row["source"], row["target"])
            self._remap_tag_references({r["source"]: r["target"] for r in duplicates})
            self.conn.execute(
                "DELETE FROM category WHERE id = ?", (category_id,)
            )

    def count_category_tags(self, category_id) -> int:
        with self._lock:
            return self.conn.execute(
                "SELECT COUNT(*) AS c FROM tag WHERE category_id = ?",
                (category_id,),
            ).fetchone()["c"]

    def set_category_color(self, category_id, color) -> None:
        color = (color or "").strip() or None
        with self._lock:
            self.conn.execute(
                "UPDATE category SET color = ? WHERE id = ?",
                (color, category_id),
            )
            self.conn.commit()

    def get_category_color(self, category_id):
        category = self.get_category(category_id)
        if category is None:
            return None
        return category["color"]

    # ------------------------------------------------------------ 标签
    def list_tags(self, category_id="__all__"):
        with self._lock:
            if category_id == "__all__":
                return self.conn.execute(
                    "SELECT * FROM tag ORDER BY name COLLATE NOCASE"
                ).fetchall()
            if category_id is None:
                return self.conn.execute(
                    "SELECT * FROM tag WHERE category_id IS NULL "
                    "ORDER BY name COLLATE NOCASE"
                ).fetchall()
            return self.conn.execute(
                "SELECT * FROM tag WHERE category_id = ? "
                "ORDER BY name COLLATE NOCASE",
                (category_id,),
            ).fetchall()

    def list_tags_with_category(self):
        with self._lock:
            return self.conn.execute(
                """SELECT t.id, t.name, t.category_id, c.name AS category_name,
                          c.color AS category_color
                   FROM tag t LEFT JOIN category c ON c.id = t.category_id
                   ORDER BY c.name COLLATE NOCASE, t.name COLLATE NOCASE"""
            ).fetchall()

    def get_tag(self, tag_id):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM tag WHERE id = ?", (tag_id,)
            ).fetchone()

    def tag_editor_state(self, tid):
        with self._lock:
            tag = self.get_tag(tid)
            if not tag:
                return {}
            category = self.get_category(tag["category_id"])
            aliases = [r[0] for r in self.conn.execute(
                "SELECT name FROM tag_alias WHERE tag_id=? AND name_key<>? ORDER BY name_key",
                (tid, tag["name"].casefold()))]
            return dict(name=tag["name"], category_name=category["name"] if category else "", aliases=aliases)

    def changed_import_tags(self, versions):
        """A null baseline only checks that a media attachment still exists."""
        if not isinstance(versions, dict):
            raise ValueError("导入标签快照无效")
        ids = []
        for key, baseline in versions.items():
            if (not isinstance(key, str) or not key.isascii() or not key.isdecimal()
                    or key.startswith("0") or len(key) > 18):
                raise ValueError("导入标签编号无效")
            if baseline is not None and (not isinstance(baseline, dict)
                    or set(baseline) != {"name", "category_name", "aliases"}):
                raise ValueError("导入标签快照无效")
            ids.append(int(key))
        changed = {}
        with self._lock:
            for offset in range(0, len(ids), 500):
                chunk = ids[offset:offset + 500]
                marks = ",".join("?" for _ in chunk)
                present = {r[0]: dict(name=r[1], category_name=r[2] or "", aliases=[])
                           for r in self.conn.execute(
                               "SELECT t.id,t.name,c.name FROM tag t LEFT JOIN category c ON c.id=t.category_id "
                               f"WHERE t.id IN ({marks})", chunk)}
                checked = [tid for tid in present if versions[str(tid)] is not None]
                if checked:
                    alias_marks = ",".join("?" for _ in checked)
                    for tid, name, folded in self.conn.execute(
                            f"SELECT tag_id,name,name_key FROM tag_alias WHERE tag_id IN ({alias_marks}) ORDER BY name_key", checked):
                        if folded != present[tid]["name"].casefold():
                            present[tid]["aliases"].append(name)
                    changed.update((tid, present[tid]) for tid in checked if present[tid] != versions[str(tid)])
                changed.update((tid, None) for tid in chunk if tid not in present)
        return changed

    def find_tag(self, name, category_id):
        name = (name or "").strip()
        with self._lock:
            alias = self._find_tag_alias(name)
            if alias:
                return alias
            if category_id is None:
                return self.conn.execute(
                    "SELECT * FROM tag WHERE name = ? AND category_id IS NULL",
                    (name,),
                ).fetchone()
            return self.conn.execute(
                "SELECT * FROM tag WHERE name = ? AND category_id = ?",
                (name, category_id),
            ).fetchone()

    def add_tag(self, name, category_id=None) -> int:
        name = (name or "").strip()
        if not name:
            raise ValueError("标签名不能为空")
        if self.find_tag(name, category_id):
            raise ValueError(f"标签“{name}”已存在")
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO tag (name, category_id) VALUES (?, ?)",
                (name, category_id),
            )
            self.conn.commit()
            return cur.lastrowid

    def get_or_create_tag(self, name, category_id=None) -> int:
        with self._lock:
            tag = self.find_tag(name, category_id)
            if tag:
                return tag["id"]
            return self.add_tag(name, category_id)

    def _find_tag_alias(self, name):
        return self.conn.execute(
            "SELECT t.* FROM tag_alias a JOIN tag t ON t.id=a.tag_id WHERE a.name_key=?",
            (name.strip().casefold(),)).fetchone()

    def _tag_aliases(self):
        result = {}
        for row in self.conn.execute("SELECT tag_id,name FROM tag_alias ORDER BY name_key"):
            result.setdefault(row["tag_id"], []).append(row["name"])
        return result

    def _update_tag_rule_name(self, tid, name):
        if not self.conn.execute("SELECT 1 FROM tag_alias WHERE tag_id=? LIMIT 1", (tid,)).fetchone():
            return
        owner = self._find_tag_alias(name)
        if (owner and owner["id"] != tid) or any(
                r["id"] != tid and r["name"].casefold() == name.casefold()
                for r in self.conn.execute("SELECT id,name FROM tag")):
            raise ValueError("此名称已被其它标签使用")
        self.conn.execute("INSERT OR IGNORE INTO tag_alias(name_key,name,tag_id) VALUES(?,?,?)", (name.casefold(), name, tid))
        if self.conn.execute("SELECT COUNT(*) FROM tag_alias WHERE tag_id=?", (tid,)).fetchone()[0] > 1001:
            raise ValueError("改名后同类名称超过1000项，请先移除部分名称")

    @staticmethod
    def _alias_names(values):
        if not isinstance(values, list) or len(values) > 1000:
            raise ValueError("同类名称必须是列表，且不能超过1000项")
        names = {}
        for name in values:
            if not isinstance(name, str) or not name.strip() or len(name) > 300:
                raise ValueError("同类名称不能为空且不能超过300字符")
            names.setdefault(name.strip().casefold(), name.strip())
        return names

    @staticmethod
    def _mapped_tag(tid, mapping):
        while tid in mapping:
            tid = mapping[tid]
        return tid

    def _merge_tag(self, source, target):
        """Caller owns the lock/transaction; manual annotations win collisions."""
        self.conn.execute(
            "INSERT INTO media_tag(media_id,tag_id,auto) "
            "SELECT media_id,?,auto FROM media_tag WHERE tag_id=? "
            "ON CONFLICT(media_id,tag_id) DO UPDATE SET auto=MIN(media_tag.auto,excluded.auto)",
            (target, source))
        self.conn.execute("UPDATE tag_alias SET tag_id=? WHERE tag_id=?", (target, source))
        self.conn.execute("DELETE FROM tag WHERE id=?", (source,))

    def _set_tag_aliases(self, tid, values, mapping, *, renamed=False):
        names = self._alias_names(values)
        tag = self.get_tag(tid)
        if tag is None:
            raise ValueError("标签已删除或合并，请重新进入编辑页")
        # Include the canonical spelling in the rule, so future imports in other
        # categories also reuse this tag. An empty list removes the rule.
        if names:
            names.setdefault(tag["name"].casefold(), tag["name"])
        all_tags = {r["id"]: dict(r) for r in self.conn.execute("SELECT * FROM tag")}
        aliases = self._tag_aliases()
        owners = {r["name_key"]: r["tag_id"] for r in self.conn.execute("SELECT * FROM tag_alias")}
        candidates = {}
        for row in all_tags.values():
            candidates.setdefault(row["name"].casefold(), set()).add(row["id"])
        if renamed:
            main_key = tag["name"].casefold()
            # Explicit merge sources are already accounted for by the caller.
            if owners.get(main_key, tid) != tid or (names and candidates[main_key] - {tid}):
                raise ValueError("新名称已被其它标签使用，请重新核对；需要合并时请使用「合并标签」。")
        pending = list(names)
        sources = set()
        while pending:
            key = pending.pop()
            matches = candidates.get(key, set()) | ({owners[key]} if key in owners else set())
            for source in matches - sources - {tid}:
                sources.add(source)
                for name in [all_tags[source]["name"], *aliases.get(source, [])]:
                    if name.casefold() not in names:
                        names[name.casefold()] = name
                        pending.append(name.casefold())
        if len(names) > 1001:
            raise ValueError("合并后的同类名称超过1000项")
        for source in sources:
            self._merge_tag(source, tid)
            mapping[source] = tid
        self.conn.execute("DELETE FROM tag_alias WHERE tag_id=?", (tid,))
        self.conn.executemany("INSERT INTO tag_alias(name_key,name,tag_id) VALUES(?,?,?)",
                              [(key, name, tid) for key, name in names.items()])

    def _remap_tag_references(self, mapping, kind='tag'):
        if not mapping:
            return

        def remap(values):
            return list(dict.fromkeys(self._mapped_tag(v, mapping) for v in values))


        def batches(table, field):
            last = 0
            while True:
                chunk = self.conn.execute(f"SELECT id,{field} FROM {table} WHERE id>? ORDER BY id LIMIT 60", (last,)).fetchall()
                if not chunk:
                    return
                yield from chunk
                last = chunk[-1]["id"]

        for row in batches("smart_collection", "spec"):
            spec = json.loads(row["spec"])
            for key in ("tag_ids", "exclude_tag_ids"):
                if kind == 'tag' and key in spec:
                    spec[key] = remap(spec[key])
            if kind == 'author' and spec.get('author_id') in mapping:
                spec['author_id'] = self._mapped_tag(spec['author_id'], mapping)
            self.conn.execute("UPDATE smart_collection SET spec=? WHERE id=?", (json.dumps(spec), row["id"]))
        for row in batches("record_archive", "payload"):
            payload = json.loads(row["payload"])
            tags = {}
            field = 'tags' if kind == 'tag' else 'authors'
            for tid, auto in payload["annotations"][field]:
                tid = self._mapped_tag(tid, mapping)
                tags[tid] = min(auto, tags.get(tid, 1))
            payload["annotations"][field] = list(tags.items())
            if kind == 'author' and 'author_covers' in payload:
                payload['author_covers'] = remap(payload['author_covers'])
            self.conn.execute("UPDATE record_archive SET payload=? WHERE id=?", (json.dumps(payload), row["id"]))

    def merge_tag_aliases(self, incoming, tag_map):
        """Configuration merge is additive; an existing local rule wins."""
        with self._lock, self.conn:
            mapping = {}
            grouped = {}
            for row in incoming:
                tid = tag_map.get(row["tag_id"])
                if tid is None:
                    continue
                owner = self._find_tag_alias(row["name"])
                if owner and owner["id"] != tid:
                    continue
                grouped.setdefault(tid, []).append(row["name"])
            for tid, names in grouped.items():
                target = self._mapped_tag(tid, mapping)
                existing = self._tag_aliases().get(target, [])
                main_key = self.get_tag(target)["name"].casefold()
                values = {n.casefold(): n for n in existing + names if n.casefold() != main_key}
                self._set_tag_aliases(target, list(values.values()), mapping)
            self._remap_tag_references(mapping)
            return {old: self._mapped_tag(new, mapping) for old, new in tag_map.items()}

    def rename_tag(self, tag_id, name) -> None:
        name = (name or "").strip()
        if not name:
            raise ValueError("标签名不能为空")
        tag = self.get_tag(tag_id)
        if tag is None:
            raise ValueError("标签不存在")
        if self.find_tag(name, tag["category_id"]):
            raise ValueError(f"标签“{name}”已存在")
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE tag SET name = ? WHERE id = ?", (name, tag_id)
            )
            self._update_tag_rule_name(tag_id, name)

    def move_tag(self, tag_id, category_id) -> None:
        tag = self.get_tag(tag_id)
        if tag is None:
            raise ValueError("标签不存在")
        existing = self.find_tag(tag["name"], category_id)
        if existing and existing["id"] != tag_id:
            raise ValueError("目标分类下已存在同名标签")
        with self._lock:
            self.conn.execute(
                "UPDATE tag SET category_id = ? WHERE id = ?",
                (category_id, tag_id),
            )
            self.conn.commit()

    def delete_tag(self, tag_id) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM tag WHERE id = ?", (tag_id,))
            self.conn.commit()

    def count_tag_usage(self, tag_id) -> int:
        with self._lock:
            return self.conn.execute(
                "SELECT COUNT(*) AS c FROM media_tag WHERE tag_id = ?",
                (tag_id,),
            ).fetchone()["c"]

    # ------------------------------------------------------ 媒体↔标签
    def get_tags_for_media(self, media_id):
        with self._lock:
            return self.conn.execute(
                """SELECT t.id, t.name, t.category_id, c.name AS category_name,
                          c.color AS category_color
                   FROM media_tag mt
                   JOIN tag t ON t.id = mt.tag_id
                   LEFT JOIN category c ON c.id = t.category_id
                   WHERE mt.media_id = ?
                   ORDER BY c.name COLLATE NOCASE, t.name COLLATE NOCASE""",
                (media_id,),
            ).fetchall()

    def get_tag_ids_for_media(self, media_id) -> set:
        with self._lock:
            rows = self.conn.execute(
                "SELECT tag_id FROM media_tag WHERE media_id = ?", (media_id,)
            ).fetchall()
        return {r["tag_id"] for r in rows}

    def get_tag_counts_for_media(self, media_ids) -> dict:
        """返回 {tag_id: 拥有该标签的媒体数量}，用于半选状态计算。"""
        result = {}
        if not media_ids:
            return result
        marks = ",".join("?" * len(media_ids))
        with self._lock:
            rows = self.conn.execute(
                f"""SELECT tag_id, COUNT(*) AS c FROM media_tag
                    WHERE media_id IN ({marks}) GROUP BY tag_id""",
                tuple(media_ids),
            ).fetchall()
        for r in rows:
            result[r["tag_id"]] = r["c"]
        return result

    def add_tags_to_medias(self, media_ids, tag_ids, auto=False) -> None:
        if not media_ids or not tag_ids:
            return
        with self._lock:
            self.conn.executemany(
                "INSERT INTO media_tag (media_id, tag_id, auto) "
                "VALUES (?, ?, ?) ON CONFLICT(media_id, tag_id) DO UPDATE "
                "SET auto = MIN(media_tag.auto, excluded.auto)",
                [(m, t, 1 if auto else 0)
                 for m in media_ids for t in tag_ids],
            )
            self.conn.commit()
        self._sync_groups_for_media(media_ids)

    def remove_tags_from_medias(self, media_ids, tag_ids) -> None:
        if not media_ids or not tag_ids:
            return
        mm = ",".join("?" * len(media_ids))
        tt = ",".join("?" * len(tag_ids))
        with self._lock:
            self.conn.execute(
                f"DELETE FROM media_tag WHERE media_id IN ({mm}) "
                f"AND tag_id IN ({tt})",
                (*media_ids, *tag_ids),
            )
            self.conn.commit()
        self._sync_groups_for_media(media_ids)

    def _sync_groups_for_media(self, media_ids) -> None:
        """成员标签变化后，让所属组的标签跟随更新。"""
        if not media_ids:
            return
        marks = ",".join("?" * len(media_ids))
        with self._lock:
            rows = self.conn.execute(
                f"SELECT DISTINCT group_id FROM media "
                f"WHERE id IN ({marks}) AND group_id IS NOT NULL",
                tuple(media_ids),
            ).fetchall()
        for row in rows:
            self.refresh_group_tags(row["group_id"])
            self.refresh_group_authors(row["group_id"])

    # ------------------------------------------------------------ 发布者
    _NO_AUTHOR_WORKS = "NOT EXISTS (SELECT 1 FROM media_author ma WHERE ma.author_id=a.id)"

    _AUTHOR_COVER_SQL = f"""
        SELECT a.id, a.name, a.cover_media_id, a.introduction,
               ({_NO_AUTHOR_WORKS}) AS has_no_works,
               COALESCE(a.cover_media_id, (
                   SELECT ma2.media_id FROM media_author ma2
                   JOIN media m2 ON m2.id = ma2.media_id
                   WHERE ma2.author_id = a.id
                     AND m2.media_type IN ('image', 'animation', 'video')
                     AND m2.missing = 0
                   ORDER BY {_published_first_order_sql("m2")} LIMIT 1
               )) AS cover_id
        FROM author a
    """

    def list_authors(self):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM author ORDER BY name COLLATE NOCASE"
            ).fetchall()

    def author_aliases(self, author_id):
        with self._lock:
            author = self.get_author(author_id)
            return [r['name'] for r in self.conn.execute('SELECT name FROM author_alias WHERE author_id=? ORDER BY name_key', (author_id,)) if author and r['name'].casefold() != author['name_key']]

    def web_authors(self):
        with self._lock:
            aliases = {}
            for row in self.conn.execute('SELECT * FROM author_alias ORDER BY name_key'):
                aliases.setdefault(row['author_id'], []).append(row['name'])
            return [{**dict(r), 'aliases': [n for n in aliases.get(r['id'], []) if n.casefold() != r['name_key']]} for r in self.list_authors()]

    def _author_filter(self, keyword, empty_only):
        where = []
        params = []
        if keyword:
            pattern = _keyword_pattern(keyword.casefold())
            where.append("(a.name_key LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM author_alias aa "
                         "WHERE aa.author_id=a.id AND aa.name_key LIKE ? ESCAPE '\\'))")
            params.extend([pattern, pattern])
        if empty_only:
            where.append(self._NO_AUTHOR_WORKS)
        return " AND ".join(where) or "1=1", params

    def count_authors(self, keyword="", *, empty_only=False):
        where, params = self._author_filter(keyword, empty_only)
        with self._lock:
            return self.conn.execute("SELECT COUNT(*) FROM author a WHERE " + where, params).fetchone()[0]

    def list_authors_with_cover(self, keyword="", offset=0, limit=None, author_id=None, *,
                                empty_only=False, with_works=False):
        """返回 [{id, name, cover_media_id, cover_id, cover_type}, ...]。"""
        with self._lock:
            where, params = self._author_filter(keyword, empty_only)
            if with_works:
                where += f" AND NOT ({self._NO_AUTHOR_WORKS})"
            sql = self._AUTHOR_COVER_SQL + " WHERE " + where
            if author_id is not None:
                sql += " AND a.id=?"
                params.append(author_id)
            sql += " ORDER BY a.name COLLATE NOCASE"
            if limit is not None:
                sql += " LIMIT ? OFFSET ?"
                params.extend([limit, offset])
            rows = self.conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            cover_id = row["cover_id"]
            cover_type = None
            if cover_id is not None:
                media = self.get_media(cover_id)
                cover_type = media["media_type"] if media else None
            result.append({
                "id": row["id"],
                "name": row["name"],
                "introduction": row["introduction"],
                "cover_media_id": row["cover_media_id"],
                "cover_id": cover_id,
                "cover_type": cover_type,
                "has_no_works": bool(row["has_no_works"]),
            })
        return result

    def get_author(self, author_id):
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM author WHERE id = ?", (author_id,)
            ).fetchone()

    def find_author(self, name):
        name = (name or "").strip()
        with self._lock:
            direct = self.conn.execute(
                "SELECT * FROM author WHERE name_key = ?", (name.casefold(),)
            ).fetchone()
            return direct or self.conn.execute('SELECT a.* FROM author_alias aa JOIN author a ON a.id=aa.author_id WHERE aa.name_key=?', (name.casefold(),)).fetchone()

    def _merge_author(self, source, target):
        old = self.get_author(source)
        self.conn.execute('INSERT INTO media_author(media_id,author_id,auto) SELECT media_id,?,auto FROM media_author WHERE author_id=? ON CONFLICT(media_id,author_id) DO UPDATE SET auto=MIN(media_author.auto,excluded.auto)', (target, source))
        self.conn.execute('INSERT OR IGNORE INTO author_platform SELECT ?,platform_id FROM author_platform WHERE author_id=?', (target, source))
        self.conn.execute('INSERT OR IGNORE INTO author_link(author_id,url,alias,host) SELECT ?,url,alias,host FROM author_link WHERE author_id=?', (target, source))
        self.conn.execute('INSERT OR IGNORE INTO author_avatar SELECT ?,content,mime FROM author_avatar WHERE author_id=?', (target, source))
        self.conn.execute("UPDATE author SET cover_media_id=COALESCE(cover_media_id,?),introduction=CASE WHEN introduction='' THEN ? ELSE introduction END WHERE id=?", (old['cover_media_id'], old['introduction'], target))
        self.conn.execute('UPDATE author_alias SET author_id=? WHERE author_id=?', (target, source))
        self.conn.execute('DELETE FROM author WHERE id=?', (source,))

    def _set_author_aliases(self, aid, values):
        names = self._alias_names(values)
        main = self.get_author(aid)
        if names:
            names.setdefault(main['name_key'], main['name'])
        sources = set()
        candidates = {r['name_key']: r['id'] for r in self.conn.execute('SELECT id,name_key FROM author')}
        owners = {r['name_key']: r['author_id'] for r in self.conn.execute('SELECT * FROM author_alias')}
        pending = list(names)
        while pending:
            key = pending.pop()
            for source in {candidates.get(key), owners.get(key)}-{None, aid}-sources:
                sources.add(source)
                old = self.get_author(source)
                extras = [old['name'], *[r[0] for r in self.conn.execute('SELECT name FROM author_alias WHERE author_id=?', (source,))]]
                for name in extras:
                    if name.casefold() not in names:
                        names[name.casefold()] = name
                        pending.append(name.casefold())
        if len(names)>1001:
            raise ValueError('合并后发布者别名超过1000项')
        for source in sources:
            self._merge_author(source, aid)
        self.conn.execute('DELETE FROM author_alias WHERE author_id=?', (aid,))
        self.conn.executemany('INSERT INTO author_alias VALUES(?,?,?)', [(key, name, aid) for key, name in names.items()])
        mapping = {source: aid for source in sources}
        self._remap_tag_references(mapping, 'author')
        return mapping

    def merge_author_aliases(self, rows, author_map):
        with self._lock, self.conn:
            mapping = {}
            grouped = {}
            for row in rows:
                aid = author_map.get(row['author_id'])
                if aid is None:
                    continue
                owner = self.find_author(row['name'])
                if owner and owner['id'] != aid:
                    continue
                grouped.setdefault(aid, []).append(row['name'])
            for aid, values in grouped.items():
                aid = self._mapped_tag(aid, mapping)
                key = self.get_author(aid)['name_key']
                names = {n.casefold(): n for n in self.author_aliases(aid)+values if n.casefold() != key}
                mapping.update(self._set_author_aliases(aid, list(names.values())))
            return {old: self._mapped_tag(new, mapping) for old, new in author_map.items()}

    def _reserve_author_name(self, aid, name):
        if self.conn.execute('SELECT 1 FROM author_alias WHERE author_id=? LIMIT 1', (aid,)).fetchone():
            self.conn.execute('INSERT OR IGNORE INTO author_alias VALUES(?,?,?)', (name.casefold(), name, aid))
            if self.conn.execute('SELECT COUNT(*) FROM author_alias WHERE author_id=?', (aid,)).fetchone()[0]>1001:
                raise ValueError('发布者别名超过1000项')

    def add_author(self, name, cover_media_id=None) -> int:
        name = (name or "").strip()
        if not name:
            raise ValueError("发布者名不能为空")
        with self._lock, self.conn:
            author = self.find_author(name)
            if author:
                return author["id"]
            return self.conn.execute(
                "INSERT INTO author (name, name_key, cover_media_id, created_at) VALUES (?, ?, ?, ?)",
                (name, name.casefold(), cover_media_id, self.now_iso()),
            ).lastrowid

    def get_or_create_author(self, name) -> int:
        return self.add_author(name)

    def list_platforms(self):
        with self._lock:
            return self.conn.execute("SELECT * FROM platform ORDER BY name_key").fetchall()

    def get_author_platforms(self, author_id):
        with self._lock:
            return self.conn.execute(
                "SELECT p.* FROM platform p JOIN author_platform ap ON p.id = ap.platform_id "
                "WHERE ap.author_id = ? ORDER BY p.name_key", (author_id,),
            ).fetchall()

    def set_author_profile(self, author_id, introduction, platforms, append=False):
        with self._lock, self.conn:
            if not self.get_author(author_id):
                raise ValueError("发布者不存在")
            if introduction is not None:
                self.conn.execute("UPDATE author SET introduction = ? WHERE id = ?",
                                  (str(introduction).strip(), author_id))
            if not append:
                self.conn.execute("DELETE FROM author_platform WHERE author_id = ?", (author_id,))
            for name in platforms:
                name = name.strip()
                if not name:
                    continue
                self.conn.execute("INSERT OR IGNORE INTO platform (name, name_key) VALUES (?, ?)",
                                  (name, name.casefold()))
                platform_id = self.conn.execute("SELECT id FROM platform WHERE name_key = ?",
                                                (name.casefold(),)).fetchone()[0]
                self.conn.execute("INSERT OR IGNORE INTO author_platform VALUES (?, ?)", (author_id, platform_id))

    def rename_author(self, author_id, name) -> None:
        name = (name or "").strip()
        if not name:
            raise ValueError("发布者名不能为空")
        existing = self.find_author(name)
        if existing and existing["id"] != author_id:
            raise ValueError(f"发布者“{name}”已存在")
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE author SET name = ?, name_key = ? WHERE id = ?", (name, name.casefold(), author_id)
            )
            self._reserve_author_name(author_id, name)

    def set_author_cover(self, author_id, cover_media_id) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE author SET cover_media_id = ? WHERE id = ?",
                (cover_media_id, author_id),
            )
            self.conn.commit()

    def delete_author(self, author_id) -> None:
        with self._lock:
            self.conn.execute(
                "DELETE FROM author WHERE id = ?", (author_id,)
            )
            self.conn.commit()

    def delete_empty_author(self, author_id, expected_name):
        with self._lock, self.conn:
            deleted = self.conn.execute(
                "DELETE FROM author AS a WHERE a.id=? AND a.name=? AND " + self._NO_AUTHOR_WORKS,
                (author_id, expected_name))
            if deleted.rowcount != 1:
                raise ValueError("发布者资料或作品关联已变化，删除已取消。请刷新后重新核对。")

    def count_author_usage(self, author_id) -> int:
        with self._lock:
            return self.conn.execute(
                "SELECT COUNT(*) AS c FROM media_author WHERE author_id = ?",
                (author_id,),
            ).fetchone()["c"]

    def list_media_ids_for_author(self, author_id) -> list:
        with self._lock:
            rows = self.conn.execute(
                "SELECT media_id FROM media_author WHERE author_id = ?",
                (author_id,),
            ).fetchall()
        return [row["media_id"] for row in rows]

    def list_author_works(self, author_id, keyword=None, media_type=None, offset=0, limit=None):
        joins, where, params = self._where(media_type=media_type, keyword=keyword, collapse=False)
        sql = (f"SELECT m.* FROM media m JOIN media_author ma ON ma.media_id = m.id {joins} "
               f"WHERE ma.author_id = ? AND m.media_type <> 'group' AND {where} "
               f"ORDER BY {_published_first_order_sql('m')}")
        parameters = (author_id, *params)
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            parameters += (limit, offset)
        with self._lock:
            return self.conn.execute(sql, parameters).fetchall()

    def count_author_works(self, author_id, keyword=None, media_type=None):
        joins, where, params = self._where(media_type=media_type, keyword=keyword, collapse=False)
        with self._lock:
            return self.conn.execute(
                f"SELECT COUNT(*) FROM media m JOIN media_author ma ON ma.media_id=m.id {joins} "
                f"WHERE ma.author_id=? AND m.media_type <> 'group' AND {where}",
                (author_id, *params)).fetchone()[0]

    def author_tag_counts(self, author_id):
        """该发布者所有作品用到的标签及次数，按次数从多到少排序。"""
        with self._lock:
            return self.conn.execute(
                """SELECT t.id AS id, t.name AS name,
                          c.name AS category_name,
                          c.color AS category_color,
                          COUNT(*) AS count
                   FROM media_author ma
                   JOIN media_tag mt ON mt.media_id = ma.media_id
                   JOIN tag t ON t.id = mt.tag_id
                   LEFT JOIN category c ON c.id = t.category_id
                   WHERE ma.author_id = ?
                   GROUP BY t.id
                   ORDER BY count DESC, t.name COLLATE NOCASE""",
                (author_id,),
            ).fetchall()

    def list_cover_candidates(self, author_id=None, keyword=None,
                              restrict=True):
        """可作为发布者缩略图的媒体（图片/动图/视频，未失效）。

        restrict=True 且发布者已有作品时，仅列出该发布者的图片/动图/视频。
        """
        clauses = ["m.media_type IN ('image', 'animation', 'video')", "m.missing = 0"]
        params = []
        if author_id is not None and restrict:
            clauses.append(
                "EXISTS (SELECT 1 FROM media_author ma WHERE ma.media_id = m.id "
                "AND ma.author_id = ?)"
            )
            params.append(author_id)
        if keyword:
            escaped = (keyword.replace("\\", "\\\\")
                       .replace("%", "\\%").replace("_", "\\_"))
            pattern = f"%{escaped}%"
            clauses.append(
                "(m.original_name LIKE ? ESCAPE '\\' "
                "OR IFNULL(m.alias, '') LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern, pattern])
        sql = (f"SELECT m.* FROM media m WHERE {' AND '.join(clauses)} "
               "ORDER BY m.imported_at DESC, m.id DESC")
        with self._lock:
            return self.conn.execute(sql, tuple(params)).fetchall()

    # ------------------------------------------------------ 媒体↔发布者
    def get_authors_for_media(self, media_id):
        with self._lock:
            rows = self.conn.execute(
                self._AUTHOR_COVER_SQL.replace(
                    "FROM author a",
                    "FROM media_author ma JOIN author a ON a.id = ma.author_id",
                ) + " WHERE ma.media_id = ? ORDER BY a.name COLLATE NOCASE",
                (media_id,),
            ).fetchall()
        result = []
        for row in rows:
            cover_id = row["cover_id"]
            cover_type = None
            if cover_id is not None:
                media = self.get_media(cover_id)
                cover_type = media["media_type"] if media else None
            result.append({
                "id": row["id"],
                "name": row["name"],
                "introduction": self.get_author(row["id"])["introduction"],
                "cover_media_id": row["cover_media_id"],
                "cover_id": cover_id,
                "cover_type": cover_type,
            })
        return result

    def get_author_ids_for_media(self, media_id) -> set:
        with self._lock:
            rows = self.conn.execute(
                "SELECT author_id FROM media_author WHERE media_id = ?",
                (media_id,),
            ).fetchall()
        return {row["author_id"] for row in rows}

    def authors_by_media(self, media_ids) -> dict:
        """返回 {media_id: [{"id","name","cover_id","cover_type"}, ...]}。"""
        result = {}
        if not media_ids:
            return result
        marks = ",".join("?" * len(media_ids))
        with self._lock:
            rows = self.conn.execute(
                f"""SELECT ma.media_id AS media_id,
                           a.id AS id, a.name AS name,
                           a.cover_media_id AS cover_media_id
                    FROM media_author ma
                    JOIN author a ON a.id = ma.author_id
                    WHERE ma.media_id IN ({marks})
                    ORDER BY a.name COLLATE NOCASE""",
                tuple(media_ids),
            ).fetchall()
        for row in rows:
            result.setdefault(row["media_id"], []).append({
                "id": row["id"],
                "name": row["name"],
                "cover_id": row["cover_media_id"],
                "cover_type": None,
            })
        return result

    def get_author_counts_for_media(self, media_ids) -> dict:
        result = {}
        if not media_ids:
            return result
        marks = ",".join("?" * len(media_ids))
        with self._lock:
            rows = self.conn.execute(
                f"""SELECT author_id, COUNT(*) AS c FROM media_author
                    WHERE media_id IN ({marks}) GROUP BY author_id""",
                tuple(media_ids),
            ).fetchall()
        for row in rows:
            result[row["author_id"]] = row["c"]
        return result

    def add_authors_to_medias(self, media_ids, author_ids, auto=False) -> None:
        if not media_ids or not author_ids:
            return
        with self._lock:
            self.conn.executemany(
                "INSERT INTO media_author (media_id, author_id, auto) "
                "VALUES (?, ?, ?) ON CONFLICT(media_id, author_id) DO UPDATE "
                "SET auto = MIN(media_author.auto, excluded.auto)",
                [(m, a, 1 if auto else 0)
                 for m in media_ids for a in author_ids],
            )
            self.conn.commit()
        self._sync_groups_for_media(media_ids)

    def remove_authors_from_medias(self, media_ids, author_ids) -> None:
        if not media_ids or not author_ids:
            return
        mm = ",".join("?" * len(media_ids))
        aa = ",".join("?" * len(author_ids))
        with self._lock:
            self.conn.execute(
                f"DELETE FROM media_author WHERE media_id IN ({mm}) "
                f"AND author_id IN ({aa})",
                (*media_ids, *author_ids),
            )
            self.conn.commit()
        self._sync_groups_for_media(media_ids)


    def annotation_snapshot(self, media_ids, *, member_groups=()):
        result = {}
        with self._lock:
            for mid in dict.fromkeys(media_ids):
                row = self.get_media(mid)
                if row is None:
                    continue
                result[mid] = {
                    "tags": [tuple(r) for r in self.conn.execute("SELECT tag_id, auto FROM media_tag WHERE media_id = ?", (mid,))],
                    "authors": [tuple(r) for r in self.conn.execute("SELECT author_id, auto FROM media_author WHERE media_id = ?", (mid,))],
                    "favorite": row["favorite"], "notes": row["notes"],
                    "alias": row["alias"], "description": row["description"],
                    "source_context": row["source_context"], "published_at": row["published_at"],
                    "original_name": row["original_name"], "cover_media_id": row["cover_media_id"], "cover_hidden": row["cover_hidden"],
                    "links": self.get_links("media", mid),
                }
                if mid in member_groups:
                    result[mid]["members"] = self.get_group_media_ids(mid)
        return result

    def restore_annotations(self, snapshot, *, group_changes=None):
        cover_changes = []
        with self._group_file_write() as changes:
            for mid, values in snapshot.items():
                prior = self.get_media(mid)
                if prior and prior['media_type'] == 'group' and any(key in values and values[key] != prior[key] for key in ('alias', 'original_name')):
                    changes.groups.add(mid)
                if self.get_media(mid) is None:
                    raise ValueError("媒体已移除，无法应用历史操作")
                self.conn.execute("DELETE FROM media_tag WHERE media_id = ?", (mid,))
                self.conn.execute("DELETE FROM media_author WHERE media_id = ?", (mid,))
                self.conn.executemany("INSERT INTO media_tag VALUES (?, ?, ?)", [(mid, *v) for v in values["tags"]])
                self.conn.executemany("INSERT INTO media_author VALUES (?, ?, ?)", [(mid, *v) for v in values["authors"]])
                self.conn.execute("UPDATE media SET favorite = ?, notes = ? WHERE id = ?",
                                  (values["favorite"], values["notes"], mid))
                if "cover_media_id" in values and self.get_media(mid)["cover_media_id"] != values["cover_media_id"]:
                    cover_changes.append(mid)
                for field in ("alias", "description", "original_name", "cover_media_id", "cover_hidden", "source_context", "published_at"):
                    if field in values:
                        self.conn.execute(f"UPDATE media SET {field}=? WHERE id=?", (values[field], mid))
                if "links" in values:
                    self._put_links("media", mid, values["links"])
            for gid, (expected, members) in (group_changes or {}).items():
                if self.get_group_media_ids(gid) != expected:
                    raise ValueError("组成员已变化，无法应用这条历史记录")
                returning = set(members).difference(expected)
                if returning:
                    marks = ",".join("?" * len(returning))
                    available = self.conn.execute(
                        f"SELECT COUNT(*) FROM media WHERE id IN ({marks}) "
                        "AND group_id IS NULL AND media_type <> 'group'", tuple(returning)
                    ).fetchone()[0]
                    if available != len(returning):
                        raise ValueError("组成员已变化，无法应用这条历史记录")
                self._write_group_members(gid, members, None)

        self._sync_groups_for_media(list(snapshot))
        for gid in group_changes or ():
            self.retry_group_cover(gid)
        for mid in cover_changes:
            self.refresh_media_cover(mid)

    def boards(self, board_id=None):
        with self._lock:
            rows=[dict(r) for r in self.conn.execute(
                "SELECT id,name,revision FROM inspiration_board ORDER BY updated DESC,id DESC LIMIT 40")]
            if not rows and not board_id:
                return dict(boards=[],board=None)
            target=board_id or rows[0]["id"]
            row=self.conn.execute("SELECT * FROM inspiration_board WHERE id=?",(target,)).fetchone()
            if not row:
                raise ValueError("画板已被移除，请重新选择。")
            board=dict(row)
            board["cards"]=self._board_cards(json.loads(row["cards"]))
            return dict(boards=rows,board=board)

    @staticmethod
    def _board_cards(cards):
        if not isinstance(cards,list) or len(cards)>100:
            raise ValueError("每张画板最多放 100 个元素。")
        result=[]
        for data in cards:
            if not isinstance(data,dict) or data.get("type") not in ("media","note","color"):
                raise ValueError("画板元素无效。")
            card=dict(type=data["type"])
            for field,low,high,default in (("w",80,800,240),("h",60,800,180),
                    ("x",0,2400,0),("y",0,1600,0),("zoom",100,500,100),("cx",0,100,50),("cy",0,100,50)):
                value=data.get(field,default)
                if type(value) is not int or not low<=value<=high:
                    raise ValueError("画板位置或尺寸无效。")
                card[field]=value
            if card["x"]+card["w"]>2400 or card["y"]+card["h"]>1600:
                raise ValueError("元素超出画板。")
            if card["type"]=="media":
                mid=data.get("id")
                if type(mid) is not int or not 0<mid<2**63:
                    raise ValueError("作品编号无效。")
                card["id"]=mid
            else:
                color=data.get("color","#ffecaf")
                text=data.get("text","")
                if (not isinstance(color,str) or not re.fullmatch("#[a-fA-F0-9]{6}",color) or
                        not isinstance(text,str) or len(text)>1000):
                    raise ValueError("色卡或便签无效。")
                card.update(color=color,text=text)
            result.append(card)
        return result

    def edit_board(self, body):
        bid=body.get("id")
        with self._lock,self.conn:
            old=set()
            if bid is not None:
                if type(bid) is not int or not 0<bid<2**63:
                    raise ValueError("画板编号无效。")
                row=self.conn.execute("SELECT revision,cards FROM inspiration_board WHERE id=?",(bid,)).fetchone()
                if not row or type(body.get("revision")) is not int or row["revision"]!=body["revision"]:
                    raise ValueError("画板在其他设备上已变化。请另存为新画板或刷新。")
                old={c["id"] for c in self._board_cards(json.loads(row["cards"])) if "id" in c}
            if body.get("delete") is True:
                if not bid:
                    raise ValueError("请选择已保存的画板。")
                self.conn.execute("DELETE FROM inspiration_board WHERE id=?",(bid,))
                return self.boards()
            name=body.get("name")
            if not isinstance(name,str) or not 1<=len(name.strip())<=80:
                raise ValueError("画板名称请填写 1 至 80 个字。")
            name=name.strip()
            cards=self._board_cards(body.get("cards"))
            new={c["id"] for c in cards if "id" in c}-old
            if len(self.get_media_many(list(new)))!=len(new):
                raise ValueError("新加入的作品已移除，请先从画板移出。")
            if self.conn.execute("SELECT 1 FROM inspiration_board WHERE name=? AND id<>?",(name,bid or 0)).fetchone():
                raise ValueError("已有同名画板，请换个名称。")
            args=(name,json.dumps(cards,ensure_ascii=False),self.now_iso())
            if bid:
                self.conn.execute("UPDATE inspiration_board SET name=?,cards=?,updated=?,revision=revision+1 WHERE id=?",(*args,bid))
            else:
                if self.conn.execute("SELECT COUNT(*) FROM inspiration_board").fetchone()[0]>=40:
                    raise ValueError("最多保存 40 张画板。")
                bid=self.conn.execute("INSERT INTO inspiration_board(name,cards,updated) VALUES(?,?,?)",args).lastrowid
            return self.boards(bid)

    def reading_position(self):
        with self._lock:
            saved=self.conn.execute("""SELECT p.media_id id,p.member,p.mode,p.seconds,
                COALESCE(NULLIF(m.alias,''),m.original_name) name FROM reading_position p
                JOIN media m ON m.id=p.media_id WHERE slot=1 AND NOT m.missing""").fetchone()
            if not saved:
                return None
            point=dict(saved)
            if point["member"]:
                index=self.group_member_index(point["id"],point["member"])
                if index is None:
                    return None
                point["offset"]=index
            return point

    @staticmethod
    def _play_time(row, seconds):
        if type(seconds) not in (int,float) or not 0<=seconds<=1e7 or (
                row["duration"] and seconds>row["duration"]+.5):
            raise ValueError("播放位置不在有效范围内。")
        return round(seconds,3)

    def save_position(self, body):
        with self._lock, self.conn:
            if body.get("clear") is True:
                self.conn.execute("DELETE FROM reading_position")
                return
            mid=body.get("id")
            row=self.get_media(mid) if type(mid) is int and 0<mid<2**63 else None
            if not row or row["missing"]:
                raise ValueError("接续作品不存在或文件失效。")
            member,mode,seconds=None,"detail",0
            if row["media_type"]=="group":
                member,mode=body.get("member"),body.get("mode")
                if (mode not in ("vertical","double","list") or type(member) is not int or
                        not 0<member<2**63 or self.group_member_index(mid,member) is None):
                    raise ValueError("该成员不在当前组中。")
            elif row["media_type"] in ("video","audio"):
                seconds=self._play_time(row,body.get("seconds",0))
            self.conn.execute("INSERT OR REPLACE INTO reading_position VALUES(1,?,?,?,?)",(mid,member,mode,seconds))

    def video_marks(self, mid):
        with self._lock:
            return [dict(row) for row in self.conn.execute(
                "SELECT id,seconds,label,notes,favorite FROM video_mark WHERE media_id=? ORDER BY seconds LIMIT 200",(mid,))]

    def _mark_values(self, row, body):
        label,notes=body.get("label",""),body.get("notes","")
        if (not isinstance(label,str) or len(label)>150 or not isinstance(notes,str) or len(notes)>1000
                or body.get("favorite",False) not in (0,1)):
            raise ValueError("标签限 150 字，备注限 1000 字。")
        return row["id"],self._play_time(row,body.get("seconds")),label.strip(),notes.strip(),int(body.get("favorite",False))

    def edit_video_mark(self, body):
        with self._lock, self.conn:
            mid=body.get("media_id")
            row=self.get_media(mid) if type(mid) is int and 0<mid<2**63 else None
            if not row or row["media_type"]!="video":
                raise ValueError("请选择视频。")
            mark=body.get("id")
            if mark is not None:
                if type(mark) is not int or not 0<mark<2**63 or not self.conn.execute(
                        "SELECT 1 FROM video_mark WHERE media_id=? AND id=?",(mid,mark)).fetchone():
                    raise ValueError("时间点已变化，请重新打开。")
            if body.get("delete") is True and mark:
                self.conn.execute("DELETE FROM video_mark WHERE media_id=? AND id=?",(mid,mark))
            elif body.get("delete") is True:
                raise ValueError("请选择时间点。")
            else:
                values=self._mark_values(row,body)
                if self.conn.execute("SELECT 1 FROM video_mark WHERE media_id=? AND seconds=? AND id<>?",
                                     (mid,values[1],mark or 0)).fetchone():
                    raise ValueError("这个位置已有标记，请编辑原标记。")
                if mark:
                    self.conn.execute("UPDATE video_mark SET seconds=?,label=?,notes=?,favorite=? WHERE id=?",(*values[1:],mark))
                elif len(self.video_marks(mid))>=200:
                    raise ValueError("每个视频最多保留 200 个标记。")
                else:
                    self.conn.execute("INSERT INTO video_mark(media_id,seconds,label,notes,favorite) VALUES(?,?,?,?,?)",values)
            return self.video_marks(mid)

    def queue_media(self, mids, add=True):
        if not 1<=len(mids)<=60 or any(type(m) is not int or not 0<m<2**63 for m in mids):
            raise ValueError("请选择 1 至 60 件作品。")
        with self._lock, self.conn:
            if len(self.get_media_many(mids))!=len(mids):
                raise ValueError("记录已变化，请刷新。")
            if add:
                self.conn.executemany("INSERT OR IGNORE INTO organize_later VALUES(?,?)",
                                      [(mid,self.now_iso()) for mid in mids])
            else:
                self.conn.executemany("DELETE FROM organize_later WHERE media_id=?",[(mid,) for mid in mids])

    def organize_page(self, focus, offset):
        checks = {
            "later":"EXISTS(SELECT 1 FROM organize_later WHERE media_id=m.id)",
            "missing":"m.missing=1",
            "tags":"m.media_type!='group' AND NOT EXISTS(SELECT 1 FROM media_tag WHERE media_id=m.id)",
            "authors":"m.media_type!='group' AND NOT EXISTS(SELECT 1 FROM media_author WHERE media_id=m.id)",
            "source":"m.media_type!='group' AND NOT EXISTS(SELECT 1 FROM media_link WHERE media_id=m.id)",
            "copies":"EXISTS(SELECT 1 FROM tool_history WHERE media_id=m.id)",
            "marked":"EXISTS(SELECT 1 FROM video_mark WHERE media_id=m.id)",
        }
        if focus not in checks:
            raise ValueError("未知的整理范围。")
        with self._lock:
            counts={key:self.conn.execute(f"SELECT COUNT(*) FROM media m WHERE {where}").fetchone()[0]
                    for key,where in checks.items()}
            rows=self.conn.execute(f"""
                SELECT m.id,m.media_type,m.original_name,m.alias,m.missing,l.added,h.steps
                FROM media m LEFT JOIN organize_later l ON l.media_id=m.id
                LEFT JOIN tool_history h ON h.media_id=m.id
                WHERE {checks[focus]} ORDER BY l.added DESC,m.id DESC LIMIT 24 OFFSET ?""",(offset,)).fetchall()
            return dict(counts=counts,items=[dict(r) for r in rows])

    def media_history(self, mid):
        with self._lock:
            row=self.conn.execute("SELECT steps FROM tool_history WHERE media_id=?",(mid,)).fetchone()
            later=self.conn.execute("SELECT 1 FROM organize_later WHERE media_id=?",(mid,)).fetchone()
            def linked(column, other):
                return [dict(r) for r in self.conn.execute(f"""
                    SELECT m.id,COALESCE(NULLIF(m.alias,''),m.original_name) AS name
                    FROM tool_origin o JOIN media m ON m.id=o.{other}
                    WHERE o.{column}=? ORDER BY o.rowid DESC LIMIT 120""",(mid,))]
            return dict(steps=row[0] if row else "",later=bool(later),
                        sources=linked("result_id","source_id"),copies=linked("source_id","result_id"))

    def record_output(self, mid, steps, source_ids):
        with self._lock, self.conn:
            self.conn.execute("INSERT OR IGNORE INTO tool_history VALUES(?,?)",(mid,steps[:1000]))
            self.conn.executemany("""INSERT OR IGNORE INTO tool_origin(result_id,source_id)
                SELECT ?,id FROM media WHERE id=? AND id<>?""",[(mid,s,mid) for s in source_ids[:120]])

    def version_members(self, mid):
        with self._lock:
            return [r[0] for r in self.conn.execute("""
                SELECT media_id FROM image_version
                WHERE family=(SELECT family FROM image_version WHERE media_id=?)
                ORDER BY preferred DESC,media_id LIMIT 60""", (mid,))]

    def version_lists(self, ignored, offset):
        with self._lock:
            if ignored:
                return [list(row) for row in self.conn.execute(
                    "SELECT first_id,second_id FROM different_image ORDER BY rowid DESC LIMIT 13 OFFSET ?", (offset,))]
            return [self.version_members(row[0]) for row in self.conn.execute("""
                SELECT MAX(media_id) FROM image_version GROUP BY family HAVING COUNT(*)>1
                ORDER BY MAX(media_id) DESC LIMIT 13 OFFSET ?""", (offset,))]

    def different_images(self):
        with self._lock:
            return [tuple(row) for row in self.conn.execute("SELECT first_id,second_id FROM different_image")]

    def edit_image_versions(self, operation, mids, preferred=None):
        with self._lock, self.conn:
            if not mids or len(mids)>60 or len(set(mids))!=len(mids) or any(
                    type(mid) is not int or not 0<mid<2**63 for mid in mids):
                raise ValueError("请选择当前页不同的图片")
            if sum(r["media_type"]=="image" for r in self.get_media_many(mids))!=len(mids):
                raise ValueError("图片已移除或类型不符")
            if operation in ("ignore","restore") and len(mids)==2:
                if operation=="ignore":
                    if mids[1] in self.version_members(mids[0]):
                        raise ValueError("这两张图已标为同一作品，请先解除版本关联。")
                    self.conn.execute("INSERT OR IGNORE INTO different_image VALUES(?,?)", sorted(mids))
                else:
                    self.conn.execute("DELETE FROM different_image WHERE first_id=? AND second_id=?", sorted(mids))
                return
            if operation=="detach" and len(mids)==1:
                self.conn.execute("DELETE FROM image_version WHERE media_id=?", mids)
                return
            if operation not in ("join","primary") or len(mids)<2 or type(preferred) is not int or preferred not in mids:
                raise ValueError("请选择至少两张图及其中一张主版本。")
            marks=",".join("?"*len(mids))
            rows=self.conn.execute(f"SELECT DISTINCT family FROM image_version WHERE media_id IN ({marks})",mids).fetchall()
            existing=[r[0] for r in rows]
            for key in existing:
                current={r[0] for r in self.conn.execute("SELECT media_id FROM image_version WHERE family=?", (key,))}
                if len(current)>1 and not current.issubset(mids):
                    raise ValueError("已有版本未选中，请先核对全部版本或解除原关联。")
                if operation=="primary" and current!=set(mids):
                    raise ValueError("版本关系已变化，请刷新。")
            if operation=="primary" and len(existing)!=1:
                raise ValueError("版本关系已变化，请刷新。")
            if self.conn.execute(f"""SELECT 1 FROM different_image WHERE first_id IN ({marks})
                    AND second_id IN ({marks}) LIMIT 1""",mids+mids).fetchone():
                raise ValueError("所选图片存在已忽略的组合，请先恢复。")
            family=existing[0] if existing else uuid.uuid4().hex
            self.conn.execute(f"DELETE FROM image_version WHERE media_id IN ({marks})",mids)
            self.conn.executemany("INSERT INTO image_version VALUES(?,?,?)",
                                  [(mid,family,int(mid==preferred)) for mid in mids])

    def _restore_versions(self, mid, data):
        version=data.get("image_version")
        if version:
            key,preferred=version
            count,has_primary=self.conn.execute("SELECT COUNT(*),MAX(preferred) FROM image_version WHERE family=?",(key,)).fetchone()
            if count<60:
                self.conn.execute("INSERT INTO image_version VALUES(?,?,?)",(mid,key,int(preferred and not has_primary)))
        for peer in data.get("different",[]):
            if self.get_media(peer):
                self.conn.execute("INSERT OR IGNORE INTO different_image VALUES(?,?)",sorted((peer,mid)))

    def prepare_archive(self, media_id, file_trashed=False, *, trash_identity=None):
        with self._lock, self.conn:
            row = self.get_media(media_id)
            if row is None:
                raise ValueError("媒体不存在")
            payload = {"media": dict(row), "annotations": self.annotation_snapshot([media_id])[media_id],
                       "members": self.get_group_media_ids(media_id) if row["media_type"] == "group" else [],
                       "group_id": row["group_id"],
                       "capture_members": [list(r) for r in self.conn.execute(
                           "SELECT work_key,position,total FROM capture_member WHERE media_id=?", (media_id,))],
                       "group_position": None,
                       "cover_users": [dict(r) for r in self.conn.execute("SELECT id, cover_hidden FROM media WHERE cover_media_id = ?", (media_id,))],
                       "author_covers": [r[0] for r in self.conn.execute("SELECT id FROM author WHERE cover_media_id = ?", (media_id,))]}
            if row["media_type"] == "group":
                payload["member_positions"] = dict(self.conn.execute(
                    "SELECT media_id,position FROM media_group WHERE group_id=?", (media_id,)))
            elif row["group_id"]:
                position = self.conn.execute("SELECT position FROM media_group WHERE group_id=? AND media_id=?",
                                             (row["group_id"], media_id)).fetchone()
                payload["group_position"] = position[0] if position else 0
            elif row["media_type"] != "group":
                # The group may have been archived before this member.
                prior = self.conn.execute("""
                    SELECT payload FROM record_archive WHERE json_extract(payload,'$.media.media_type')='group'
                    AND EXISTS (SELECT 1 FROM json_each(payload,'$.members') WHERE value=?)
                    ORDER BY id DESC LIMIT 1""", (media_id,)).fetchone()
                if prior:
                    group = json.loads(prior[0])
                    payload.update(group_id=group["media"]["id"], group_position=group.get(
                        "member_positions", {}).get(str(media_id), group["members"].index(media_id)))
            if row["media_type"]=="video":
                payload["marks"]=self.video_marks(media_id)
            payload["history"]=self.media_history(media_id)
            payload["tool_edges"]=[list(r) for r in self.conn.execute(
                "SELECT result_id,source_id FROM tool_origin WHERE source_id=? OR result_id=?",(media_id,media_id))]
            version=self.conn.execute("SELECT family,preferred FROM image_version WHERE media_id=?",(media_id,)).fetchone()
            if version:
                payload["image_version"]=list(version)
            payload["different"]=[r[0] for r in self.conn.execute("""
                SELECT first_id FROM different_image WHERE second_id=?
                UNION SELECT second_id FROM different_image WHERE first_id=?""",(media_id,media_id))]
            if trash_identity:
                payload["trash_identity"] = trash_identity
            return self.conn.execute("INSERT INTO record_archive(created_at,payload,file_trashed) VALUES(?,?,?)",
                                     (self.now_iso(), json.dumps(payload, ensure_ascii=False), int(file_trashed))).lastrowid

    def discard_archive(self, archive_id):
        with self._lock, self.conn:
            self.conn.execute("DELETE FROM record_archive WHERE id = ?", (archive_id,))

    def list_archives(self):
        with self._lock:
            rows = self.conn.execute("SELECT * FROM record_archive ORDER BY id DESC").fetchall()
        return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]

    def web_archives(self, offset=0):
        with self._lock:
            total = self.conn.execute("SELECT COUNT(*) FROM record_archive").fetchone()[0]
            rows = self.conn.execute(
                "SELECT id,created_at,file_trashed,json_extract(payload,'$.media.original_name') AS name "
                "FROM record_archive ORDER BY id DESC LIMIT 60 OFFSET ?", (offset,)).fetchall()
        return [dict(row) for row in rows], total

    def trash_candidates(self, after_id, limit):
        with self._lock:
            return self.conn.execute("""
                SELECT id, json_extract(payload,'$.media.rel_path') AS rel_path,
                       json_extract(payload,'$.trash_identity') AS identity,
                       coalesce(json_extract(payload,'$.media.lossy_sha256'),json_extract(payload,'$.media.sha256')) AS digest,
                       coalesce(json_extract(payload,'$.media.lossy_size'),json_extract(payload,'$.media.file_size')) AS size
                FROM record_archive WHERE file_trashed=1 AND id>? ORDER BY id LIMIT ?
            """, (after_id, limit)).fetchall()

    def restore_archive(self, archive_id):
        with self._lock:
            archive = self.conn.execute("SELECT file_trashed,payload FROM record_archive WHERE id=?", (archive_id,)).fetchone()
        if archive is None:
            raise ValueError("恢复记录不存在")
        data = json.loads(archive["payload"])
        media = dict(data["media"])
        if archive["file_trashed"]:
            source = paths.from_rel(media["rel_path"]).resolve()
            if not source.is_relative_to(paths.MEDIA_DIR.resolve()) or not source.is_file():
                raise ValueError("请先在系统回收站将文件还原到原位置；恢复记录已保留")
        if media["media_type"] == "image" and media["rel_path"].lower().endswith(".webp"):
            from .importer import media_type_for
            source = paths.from_rel(media["rel_path"]).resolve()
            if source.is_relative_to(paths.MEDIA_DIR.resolve()) and source.is_file():
                media["media_type"] = media_type_for(source)
        with self._group_file_write() as changes:
            if self.get_media(media["id"]) or self.get_media_by_rel_path(media["rel_path"]):
                raise ValueError("当前库已存在该 ID 或路径，请先检查现有记录；恢复信息已保留")
            media["group_id"] = None
            media["webp_static_stamp"] = None
            media["missing"] = int(media["media_type"] != "group" and not paths.from_rel(media["rel_path"]).is_file())
            columns = list(media)
            self.conn.execute(f"INSERT INTO media ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})", tuple(media.values()))
            values = data["annotations"]
            for table, key, field, source in (("media_tag", "tag_id", "tags", "tag"),
                                               ("media_author", "author_id", "authors", "author")):
                for item_id, auto in values[field]:
                    self.conn.execute(f"INSERT INTO {table}(media_id,{key},auto) SELECT ?,?,? WHERE EXISTS(SELECT 1 FROM {source} WHERE id=?)",
                                      (media["id"], item_id, auto, item_id))
            self._put_links("media", media["id"], values.get("links", []))
            self.conn.executemany("INSERT OR IGNORE INTO capture_member VALUES(?,?,?,?)",
                                  [(*entry, media["id"]) for entry in data.get("capture_members", [])])
            self._restore_versions(media["id"],data)
            for mark in data.get("marks",[]):
                self.conn.execute("INSERT INTO video_mark(media_id,seconds,label,notes,favorite) VALUES(?,?,?,?,?)",
                                  self._mark_values(media,mark))
            history=data.get("history") or {}
            if history.get("later"):
                self.conn.execute("INSERT INTO organize_later VALUES(?,?)",(media["id"],self.now_iso()))
            if history.get("steps"):
                self.conn.execute("INSERT INTO tool_history VALUES(?,?)",(media["id"],history["steps"]))
            for child,source in data.get("tool_edges",[]):
                if self.get_media(child) and self.get_media(source):
                    self.conn.execute("INSERT OR IGNORE INTO tool_origin VALUES(?,?)",(child,source))
            self._upgrade_animation_records(media["id"])
            changes.members.add(media['id'])
            self._restore_archive_members(media, data)
            self.conn.execute("DELETE FROM record_archive WHERE id = ?", (archive_id,))
        if media['media_type'] == 'group' or data['group_id']:
            self.retry_group_cover(media['id'] if media['media_type'] == 'group' else data['group_id'])
        for user in data["cover_users"]:
            if self.get_media(user["id"]) and not self.get_media(user["id"])["cover_media_id"]:
                self.set_media_cover(user["id"], media["id"], user["cover_hidden"])
        for aid in data["author_covers"]:
            if self.get_author(aid) and not self.get_author(aid)["cover_media_id"]:
                self.set_author_cover(aid, media["id"])
        return media["id"]

    def _restore_archive_members(self, media, data):
        if media["media_type"] == "group":
            members = [mid for mid in data["members"] if self.get_media(mid) and not self.get_media(mid)["group_id"]]
            positions = {m: data.get("member_positions", {}).get(str(m), i) for i, m in enumerate(data["members"])}
            self._save_group_members(media["id"], members, None, positions)
            # Old archives did not record the group when a member was removed later.
            with self._group_file_write():
                self.conn.executemany("""UPDATE record_archive SET payload=json_set(payload,'$.group_id',?,
                    '$.group_position',?) WHERE json_extract(payload,'$.media.id')=?
                    AND json_extract(payload,'$.group_id') IS NULL""",
                    [(media["id"], positions[m], m) for m in positions.keys()-set(members)])
        elif data["group_id"]:
            gid = data["group_id"]
            active = self.get_media(gid)
            with self._group_file_write():
                pending = None if active else self.conn.execute(
                    "SELECT id,payload FROM record_archive WHERE json_extract(payload,'$.media.id')=?",
                    (gid,)).fetchone()
                if active or pending:
                    archived = json.loads(pending["payload"]) if pending else {}
                    if active:
                        positions = dict(self.conn.execute("SELECT media_id,position FROM media_group WHERE group_id=?", (gid,)))
                    else:
                        positions = {m: archived.get("member_positions", {}).get(str(m), i)
                                     for i, m in enumerate(archived["members"])}
                    mid = media["id"]
                    if mid not in positions:
                        pos = data["group_position"] or 0
                        if pos in positions.values():
                            positions = {m: p + (p >= pos) for m, p in positions.items()}
                        positions[mid] = pos
                        members = sorted(positions, key=positions.get)
                        if active:
                            self._save_group_members(gid, members, None, positions)
                        else:
                            archived.update(members=members, member_positions=positions)
                            self.conn.execute("UPDATE record_archive SET payload=? WHERE id=?",
                                              (json.dumps(archived, ensure_ascii=False), pending["id"]))

    def save_collection(self, name, spec):
        name = name.strip()
        if not name:
            raise ValueError("集合名称不能为空")
        with self._lock, self.conn:
            self.conn.execute("INSERT INTO smart_collection(name,spec) VALUES(?,?) ON CONFLICT(name) DO UPDATE SET spec=excluded.spec",
                              (name, json.dumps(spec, ensure_ascii=False)))

    def list_collections(self):
        with self._lock:
            return [dict(r) for r in self.conn.execute("SELECT * FROM smart_collection ORDER BY name")]

    def delete_collection(self, collection_id):
        with self._lock, self.conn:
            self.conn.execute("DELETE FROM smart_collection WHERE id = ?", (collection_id,))

    def begin_import_batch(self):
        batch_id = uuid.uuid4().hex
        with self._lock, self.conn:
            self.conn.execute("INSERT INTO import_batch(id,created_at,status) VALUES(?,?,?)", (batch_id, self.now_iso(), "running"))
        return batch_id

    def import_batch_members(self, batch_id):
        """Only rows still owned by this batch can be resumed after a restart."""
        with self._lock:
            if not self.conn.execute("SELECT 1 FROM import_batch WHERE id=?", (batch_id,)).fetchone():
                raise ValueError("原导入记录不存在，请核对当前媒体库。")
            return [dict(r) for r in self.conn.execute(
                "SELECT id,sha256,group_id FROM media WHERE import_batch_id=? ORDER BY id", (batch_id,))]

    def cancel_running_import(self, batch_id):
        with self._lock, self.conn:
            self.conn.execute("UPDATE import_batch SET status='cancelled' WHERE id=? AND status='running'",
                              (batch_id,))

    def finish_import_batch(self, batch_id, stats):
        with self._lock, self.conn:
            ids = stats.get("imported", [])
            self.conn.executemany("UPDATE media SET import_batch_id = ? WHERE id = ?", [(batch_id, mid) for mid in ids])
            self.conn.execute("UPDATE import_batch SET status=?,result=? WHERE id=?",
                              ("cancelled" if stats.get("cancelled") else "finished", json.dumps(stats, ensure_ascii=False), batch_id))

    def list_import_batches(self, *, summary=False):
        fields = "id, created_at, status" if summary else "*"
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                f"SELECT {fields} FROM import_batch ORDER BY created_at DESC LIMIT 30")]


    def group_snapshot(self):
        with self._lock:
            return {r["id"]: {"media": dict(r), "members": self.get_group_media_ids(r["id"]),
                              "annotations": self.annotation_snapshot([r["id"]])[r["id"]]}
                    for r in self.list_groups()}

    def restore_groups(self, snapshot):
        with self._group_file_write() as changes:
            changes.groups.update(snapshot)
            for gid in snapshot:
                changes.members.update(self.get_group_media_ids(gid))
                self.conn.execute("UPDATE media SET group_id = NULL WHERE group_id = ?", (gid,))
                self.conn.execute("DELETE FROM media_group WHERE group_id = ?", (gid,))
            for gid, state in snapshot.items():
                if state is None:
                    self.conn.execute("DELETE FROM media WHERE id = ? AND media_type = 'group'", (gid,))
                    continue
                values = state["media"]
                if not self.get_media(gid):
                    columns = list(values)
                    self.conn.execute(f"INSERT INTO media ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})", tuple(values.values()))
                else:
                    self.conn.execute("UPDATE media SET original_name=?,file_name=?,alias=? WHERE id=?",
                                      (values['original_name'], values['file_name'], values.get('alias'), gid))
                self.conn.executemany("INSERT INTO media_group(group_id,media_id,position) VALUES(?,?,?)", [(gid, mid, pos) for pos, mid in enumerate(state["members"])])
                self.conn.executemany("UPDATE media SET group_id = ? WHERE id = ?", [(gid, mid) for mid in state["members"]])
        for gid, state in snapshot.items():
            if state is not None:
                self.restore_annotations({gid: state["annotations"]})
                self.refresh_group_cover(gid)
                self.refresh_group_tags(gid)
                self.refresh_group_authors(gid)

    def existing_content_hashes(self, digests):
        """Look up only the staged hashes, using both indexed forms of stored media."""
        unique = list(set(digests))
        found = set()
        with self._lock:
            for start in range(0, len(unique), 400):
                chunk = unique[start:start + 400]
                marks = ",".join("?" for _ in chunk)
                for column in ("sha256", "lossy_sha256"):
                    found.update(row[0] for row in self.conn.execute(
                        f"SELECT {column} FROM media WHERE {column} IN ({marks})", chunk))
        return found

    def get_media_by_sha256(self, digest):
        with self._lock:
            original = self.conn.execute("SELECT * FROM media WHERE sha256=? ORDER BY id LIMIT 1",
                                         (digest,)).fetchone()
            if original is not None:
                return original
            return self.conn.execute("SELECT * FROM media WHERE lossy_sha256=? ORDER BY id LIMIT 1",
                                     (digest,)).fetchone()

    def metadata_snapshot(self):
        tables = ("media", "category", "tag", "media_tag", "author", "platform", "author_platform", "media_author", "media_group", "smart_collection", "media_link", "author_link")
        with self._lock:
            return {"format": 1, "exported_at": self.now_iso(),
                    "tables": {table: [dict(row) for row in self.conn.execute(f"SELECT * FROM {table}")] for table in tables}}

    def set_content_hash(self, media_id, digest):
        with self._lock, self.conn:
            self.conn.execute("UPDATE media SET sha256 = ? WHERE id = ? AND lossy_sha256 IS NULL", (digest, media_id))

    def get_or_create_platform(self, name):
        name = name.strip()
        if not name:
            raise ValueError("平台名称不能为空")
        with self._lock, self.conn:
            self.conn.execute("INSERT OR IGNORE INTO platform(name,name_key) VALUES(?,?)", (name, name.casefold()))
            return self.conn.execute("SELECT id FROM platform WHERE name_key = ?", (name.casefold(),)).fetchone()[0]

    def merge_import_batches(self, rows):
        with self._lock, self.conn:
            for row in rows:
                self.conn.execute("INSERT OR IGNORE INTO import_batch(id,created_at,status,result) VALUES(?,?,?,?)",
                                  (row["id"], row["created_at"], row["status"], row["result"]))


    def capture_members(self, key, source):
        with self._lock:
            return [dict(row) for row in self.conn.execute("""
                SELECT position,total,media_id FROM capture_member WHERE work_key=?
                UNION ALL SELECT 0,0,l.media_id FROM media_link l JOIN media m ON m.id=l.media_id
                WHERE l.url=? AND m.media_type!='group' LIMIT 2000""", (key, source))]

    def record_capture_members(self, key, total, members):
        with self._lock, self.conn:
            self.conn.executemany("INSERT OR REPLACE INTO capture_member(work_key,position,total,media_id) VALUES(?,?,?,?)",
                                  [(key, position, total, mid) for position, mid in members])

    def get_links(self, kind, owner_id):
        if kind not in ("media", "author"):
            raise ValueError("链接类型无效")
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                f"SELECT url,alias FROM {kind}_link WHERE {kind}_id=? ORDER BY rowid", (owner_id,))]

    def _put_links(self, kind, owner_id, links):
        from .web.links import normalize_links
        links = normalize_links(links)
        self.conn.execute(f"DELETE FROM {kind}_link WHERE {kind}_id=?", (owner_id,))
        entries = [(owner_id, r["url"], r["alias"], _link_host(r["url"])) for r in links]
        self.conn.executemany(f"INSERT INTO {kind}_link({kind}_id,url,alias,host) VALUES(?,?,?,?)", entries)
        self.conn.executemany("INSERT OR IGNORE INTO site_icon(host) VALUES(?)",
                              [(host,) for _, _, _, host in entries])

    def put_links(self, kind, owner_id, links):
        with self._lock, self.conn:
            self._put_links(kind, owner_id, links)

    _linked_icons = """FROM site_icon i WHERE
        (EXISTS (SELECT 1 FROM media_link m WHERE m.host=i.host)
        OR EXISTS (SELECT 1 FROM author_link a WHERE a.host=i.host))"""

    def icon_hosts(self, all_icons=False, *, failed_only=False):
        condition = "" if all_icons else (" AND status='failed'" if failed_only else " AND status!='ok'")
        with self._lock:
            return [r[0] for r in self.conn.execute("SELECT i.host " + self._linked_icons + condition)]

    def icon_counts(self):
        with self._lock:
            return dict(self.conn.execute("SELECT i.status, COUNT(*) " + self._linked_icons + " GROUP BY i.status"))

    def available_image_ids(self):
        """Recheck a comparison snapshot without loading image metadata."""
        with self._lock:
            return {row[0] for row in self.conn.execute(
                "SELECT id FROM media WHERE media_type='image' AND missing=0"
            )}

    def comparable_image_count(self):
        with self._lock:
            return self.conn.execute(
                "SELECT COUNT(*) FROM media WHERE media_type='image' AND missing=0 AND phash IS NOT NULL AND phash<>''"
            ).fetchone()[0]

    # Both the settings counter and the repair task use the same eligible records.
    _thumbnail_sources = """FROM media m WHERE m.missing=0 AND (
        m.media_type IN ('image','animation','video') OR m.cover_media_id IS NOT NULL OR
        (m.media_type='group' AND EXISTS (SELECT 1 FROM media child
            WHERE child.group_id=m.id AND child.missing=0 AND child.media_type IN ('image','animation','video'))))"""

    def thumbnail_candidate_count(self, media_ids=None):
        query = "SELECT COUNT(*) " + self._thumbnail_sources
        if media_ids is not None:
            query += " AND m.id IN (" + ",".join("?" for _ in media_ids) + ")"
        with self._lock:
            return self.conn.execute(query, media_ids or ()).fetchone()[0]

    def thumbnail_candidates(self, after_id, groups):
        kind = "m.media_type='group'" if groups else "m.media_type<>'group'"
        query = ("SELECT m.id, m.cover_media_id, m.media_type, m.rel_path, m.original_name "
                 + self._thumbnail_sources + f" AND {kind} AND m.id>? ORDER BY m.id LIMIT 256")
        with self._lock:
            return self.conn.execute(query, (after_id,)).fetchall()

    def icon_data(self, host):
        with self._lock:
            return self.conn.execute("SELECT * FROM site_icon WHERE host=?", (host,)).fetchone()

    def put_icon(self, host, content, mime):
        with self._lock, self.conn:
            self.conn.execute("INSERT INTO site_icon(host,content,mime,status) VALUES(?,?,?,?) "
                              "ON CONFLICT(host) DO UPDATE SET content=excluded.content,mime=excluded.mime,status=excluded.status",
                              (host, content, mime, "ok" if content else "failed"))

    def avatar_data(self, aid):
        with self._lock:
            return self.conn.execute("SELECT content,mime FROM author_avatar WHERE author_id=?", (aid,)).fetchone()

    def put_avatar(self, aid, content, mime):
        with self._lock, self.conn:
            self.conn.execute("INSERT OR IGNORE INTO author_avatar VALUES(?,?,?)", (aid, content, mime))

    def merge_source_context(self, mid, context):
        from .web.source_context import normalize_source_context
        context = normalize_source_context(context)
        if not context:
            return
        with self._lock, self.conn:
            row = self.get_media(mid)
            if row is None:
                raise ValueError('媒体已移除')
            existing = json.loads(row['source_context'])
            if not existing or (existing.get('url') == context['url'] and context['comments']):
                self.conn.execute('UPDATE media SET source_context=? WHERE id=?', (json.dumps(context, ensure_ascii=False), mid))

    def tag_review_snapshot(self, tag_ids=None):
        wanted = set(tag_ids) if tag_ids is not None else None
        query = """SELECT t.id, t.name, c.name AS category, a.name AS alias, a.name_key
                   FROM tag t LEFT JOIN category c ON c.id=t.category_id
                   LEFT JOIN tag_alias a ON a.tag_id=t.id"""
        params = ()
        if wanted is not None:
            query += " WHERE t.id IN (SELECT value FROM json_each(?))"
            params = (json.dumps(list(wanted)),)
        with self._lock:
            states = {}
            for tid, name, category, alias, alias_key in self.conn.execute(query + " ORDER BY t.id,a.name_key", params):
                if tid not in states:
                    states[tid] = dict(name=name, category_name=category or "", aliases=[])
                if alias is not None and alias_key != name.casefold():
                    states[tid]["aliases"].append(alias)
            if not states or (wanted is not None and states.keys() != wanted):
                raise ValueError("标签已变化，请重新选择")
            versions = {str(tid): hashlib.sha256(json.dumps(state, ensure_ascii=False).encode()).hexdigest()
                        for tid, state in states.items()}
            return states, versions

    def apply_tag_review(self, proposals, expected):
        """Commit only reviewed shared-tag changes, without a placeholder media record."""
        if not isinstance(proposals, list) or not proposals or not isinstance(expected, dict):
            raise ValueError("请选择要保存的整理建议")
        sources, targets, operations, changes, splits = {}, set(), set(), {}, {}
        for p in proposals:
            if not isinstance(p, dict) or type(p.get("id")) is not int or p.get("action") not in ("merge", "move", "rename", "split"):
                raise ValueError("整理建议无效")
            tid, action = p["id"], p["action"]
            if (tid, action) in operations:
                raise ValueError("同一标签有重复建议")
            operations.add((tid, action))
            if action == "merge":
                target = p.get("target_id")
                if type(target) is not int or target == tid:
                    raise ValueError("合并目标无效")
                sources[tid] = target
                targets.add(target)
            elif action == "split":
                parts = p.get("parts")
                if not isinstance(parts, list) or not 2 <= len(parts) <= 6:
                    raise ValueError("拆分需要 2 至 6 个新标签")
                for part in parts:
                    if not isinstance(part, dict) or any(not isinstance(part.get(k), str) or
                            not 0 < len(part[k].strip()) <= 300 or any(ord(c)<32 for c in part[k]) for k in ("name", "category")):
                        raise ValueError("拆出的标签需要有效的名称和分类")
                splits[tid] = parts
            else:
                field = "name" if action == "rename" else "category"
                value = p.get(field)
                if not isinstance(value, str) or not 0 < len(value.strip()) <= 300 or any(ord(c)<32 for c in value):
                    raise ValueError("名称或分类无效")
                changes.setdefault(tid, {"id": tid})["name" if action == "rename" else "category_name"] = value.strip()
        if sources.keys() & (changes.keys() | targets | splits.keys()) or splits.keys() & changes.keys():
            raise ValueError("同一标签有互相冲突的整理建议，请分别核对拆分、合并和其它修改后保存")
        with self._lock, self.conn:
            states, versions = self.tag_review_snapshot(sources.keys() | targets | changes.keys() | splits.keys())
            if any(expected.get(k) != v for k, v in versions.items()):
                raise ValueError("标签在审核期间已变化，请重新生成建议")
            merged_by_target = {}
            for source, target in sources.items():
                merged_by_target.setdefault(target, []).append(source)
            for target in targets | {tid for tid, c in changes.items() if "name" in c}:
                change = changes.setdefault(target, {"id": target})
                merged = merged_by_target.get(target, [])
                names = {}
                for tid in [target, *merged]:
                    for n in [states[tid]["name"], *states[tid]["aliases"]]:
                        names[n.casefold()] = n
                main = change.get("name", states[target]["name"])
                names.pop(main.casefold(), None)
                change.update(aliases=list(names.values()) or [main], merge_ids=merged)
            mapping, _ = self._prepare_editor_tags([], list(changes.values()))
            if mapping != sources:
                raise ValueError("同类名称还涉及未确认的标签，已取消本次修改。请在标签页核对并手动合并。")
            for tid, parts in splits.items():
                names = {states[tid]["name"].casefold()}
                for part in parts:
                    name, category = part["name"].strip(), part["category"].strip()
                    self.conn.execute("INSERT OR IGNORE INTO category(name) VALUES(?)", (category,))
                    cid = self.conn.execute("SELECT id FROM category WHERE name=?", (category,)).fetchone()[0]
                    if name.casefold() in names or self.find_tag(name, cid):
                        raise ValueError("拆出的标签名称重复或已存在，请重新核对")
                    names.add(name.casefold())
                    self.conn.execute("INSERT INTO tag(name,category_id) VALUES(?,?)", (name, cid))
            return mapping

    def _prepare_editor_tags(self, items, taxonomy):
        """Resolve draft tag operations without committing; used by preflight too."""
        mapping, named, seen = {}, {}, set()
        for change in taxonomy:
            if not isinstance(change, dict) or type(change.get("id")) is not int or change["id"] in seen:
                raise ValueError("标签修改无效或重复")
            seen.add(change["id"])
            if not self.get_tag(change["id"]):
                raise ValueError("标签已删除，请重新进入编辑页")
            if "delete" in change and type(change["delete"]) is not bool:
                raise ValueError("删除标签参数无效")
            if "merge_ids" in change and "aliases" not in change:
                raise ValueError("合并标签必须指定同类名称")
            if "name" in change and (not isinstance(change["name"], str) or not 0 < len(change["name"].strip()) <= 300):
                raise ValueError("标签名称不能为空且不能超过300字符")
            if change.get("delete") and any(k in change for k in ("name", "aliases", "category_name", "merge_ids")):
                raise ValueError("不能同时删除和修改同一个标签")

        def category(value):
            if not isinstance(value, str) or len(value) > 300:
                raise ValueError("分类名称无效")
            value = value.strip()
            if not value:
                return None
            self.conn.execute("INSERT OR IGNORE INTO category(name) VALUES(?)", (value,))
            return self.conn.execute("SELECT id FROM category WHERE name=?", (value,)).fetchone()[0]

        # Free the previous spelling before resolving any new draft tag that uses it.
        for change in taxonomy:
            if "name" in change and "aliases" not in change:
                tid = change["id"]
                cid = category(change["category_name"]) if "category_name" in change else self.get_tag(tid)["category_id"]
                self._update_web_tag(tid, change["name"].strip(), cid)
        drafts = [v for r in items for v in r.get("tags", []) if isinstance(v, dict)]
        for entry in drafts:
            name = entry.get("name")
            if not isinstance(name, str) or not name.strip() or len(name) > 300:
                raise ValueError("标签名称无效")
            name = name.strip()
            cat = entry.get("category_name", "")
            if not isinstance(cat, str):
                raise ValueError("分类名称无效")
            key = (name, cat.strip())
            if key not in named:
                found = self._find_tag_alias(name)
                if not found:
                    cid = category(cat)
                    found = self.find_tag(name, cid)
                    if not found:
                        tid = self.conn.execute("INSERT INTO tag(name,category_id) VALUES(?,?)", (name, cid)).lastrowid
                    else:
                        tid = found["id"]
                else:
                    tid = found["id"]
                named[key] = tid

        def aliases(tid, entry, new_name=None):
            sources = entry.get("merge_ids", [])
            if not isinstance(sources, list) or len(sources) > 2000 or any(type(v) is not int for v in sources):
                raise ValueError("合并标签列表无效")
            if tid in mapping:
                raise ValueError("同一标签不能同时被合并和修改")
            for source in sources:
                if source == tid or source in mapping or not self.get_tag(source):
                    raise ValueError("合并标签已改变，请重新进入编辑页")
                self._merge_tag(source, tid)
                mapping[source] = tid
            renamed = new_name is not None and new_name.strip() != self.get_tag(tid)["name"]
            if renamed:
                self.conn.execute("UPDATE tag SET name=? WHERE id=?", (new_name.strip(), tid))
            self._set_tag_aliases(tid, entry["aliases"], mapping, renamed=renamed)

        for change in taxonomy:
            if "aliases" in change:
                aliases(change["id"], change, change.get("name"))
        alias_drafts = {}
        for entry in drafts:
            if "aliases" in entry:
                key = (entry["name"].strip(), entry.get("category_name", "").strip())
                # The same draft tag may be attached to multiple media.
                sources = entry.get("merge_ids", [])
                if not isinstance(sources, list) or len(sources) > 2000 or any(type(v) is not int for v in sources):
                    raise ValueError("合并标签列表无效")
                signature = (self._alias_names(entry["aliases"]), set(sources))
                if key in alias_drafts:
                    if signature != alias_drafts[key]:
                        raise ValueError("同一草稿标签的同类名称设置不一致")
                    continue
                alias_drafts[key] = signature
                tid = self._mapped_tag(named[key], mapping)
                entry = {**entry, "merge_ids": [v for v in entry.get("merge_ids", []) if v not in mapping]}
                aliases(tid, entry)
        for change in taxonomy:
            tid = change["id"]
            if tid in mapping:
                raise ValueError("同一标签不能同时被合并和修改")
            if change.get("delete"):
                self.conn.execute("DELETE FROM tag WHERE id=?", (tid,))
            elif "category_name" in change:
                self.conn.execute("UPDATE tag SET category_id=? WHERE id=?", (category(change["category_name"]), tid))
        for item in items:
            for entry in item.get("tags", []):
                tid = entry if type(entry) is int else named[(entry["name"].strip(), entry.get("category_name", "").strip())]
                if self.get_tag(self._mapped_tag(tid, mapping)) is None:
                    raise ValueError("已删除标签仍被草稿引用，请重新选择")
        self._remap_tag_references(mapping)
        return mapping, named

    def save_editor(self, items, taxonomy=()):
        """Save draft-created tags/authors, classification and media fields atomically.

        Group inheritance is recomputed after the transaction, preserving manual marks.
        Existing author metadata is reused; capture never replaces a profile.
        """

        def label(value):
            if not isinstance(value, str) or not value.strip() or len(value) > 300:
                raise ValueError("名称不能为空且不能超过300字符")
            return value.strip()

        if not isinstance(items, list) or not 1 <= len(items) <= 20000 or len(taxonomy) > 2000:
            raise ValueError("编辑内容过多或为空")
        covers = []
        removals = {}
        with self._group_file_write() as changes:
            mapping, named = self._prepare_editor_tags(items, taxonomy)
            for item in items:
                mid = int(item["id"])
                old = self.get_media(mid)
                if old is None:
                    raise ValueError("媒体已移除")
                if "expected_group_id" in item and old["group_id"] != item["expected_group_id"]:
                    raise ValueError("组成员归属已变化，请重新核对")
                if old['media_type'] == 'group' and any(key in item and item[key] != old[key] for key in ('alias', 'original_name')):
                    changes.groups.add(mid)
                if "remove_from_group" in item:
                    gid = item["remove_from_group"]
                    if type(gid) is not int or gid <= 0:
                        raise ValueError("待移出的组无效")
                    # Take the write lock and check the original group in the same statement.
                    matched = self.conn.execute("UPDATE media SET group_id=NULL WHERE id=? AND group_id=?", (mid, gid))
                    if matched.rowcount != 1:
                        raise ValueError("成员的组归属已变化，请重新核对后再移出。")
                    removals.setdefault(gid, set()).add(mid)
                updates = {}
                if 'published_at' in item:
                    updates['published_at'] = normalize_published_at(item['published_at'])
                if 'source_context' in item:
                    from .web.source_context import normalize_source_context
                    updates['source_context'] = json.dumps(normalize_source_context(item['source_context']), ensure_ascii=False)
                for field, limit in (("alias", 300), ("description", 100000), ("notes", 100000), ("original_name", 300)):
                    if field in item:
                        value = item[field]
                        if not isinstance(value, str) or len(value) > limit:
                            raise ValueError("文字内容无效或过长")
                        if field == "original_name" or (field == "alias" and not value.strip()):
                            value = value.strip()
                        updates[field] = value
                if "favorite" in item:
                    updates["favorite"] = int(bool(item["favorite"]))
                if "cover_media_id" in item:
                    cover = item["cover_media_id"]
                    if cover is not None:
                        row = self.get_media(cover)
                        if row is None or row["media_type"] not in ("image", "animation"):
                            raise ValueError("封面必须是已有图片或动图")
                    updates["cover_media_id"] = cover
                    if cover != old["cover_media_id"]:
                        covers.append(mid)
                if "cover_hidden" in item:
                    updates["cover_hidden"] = int(bool(item["cover_hidden"]))
                if updates:
                    self.conn.execute("UPDATE media SET "+",".join(f"{key}=?" for key in updates)+" WHERE id=?", (*updates.values(), mid))
                if "links" in item:
                    self._put_links("media", mid, item["links"])
                for field, table, key in (("tags", "tag", "tag_id"), ("authors", "author", "author_id")):
                    # Missing field means unchanged; delta mode preserves mixed bulk values.
                    values = item.get(field)
                    if values is None:
                        continue
                    if not isinstance(values, list) or len(values)>2000:
                        raise ValueError("标记过多")
                    resolved = []
                    for entry in values:
                        if isinstance(entry, int):
                            if field == "tags":
                                entry = self._mapped_tag(entry, mapping)
                            if not self.conn.execute(f"SELECT 1 FROM {table} WHERE id=?", (entry,)).fetchone():
                                raise ValueError("标记已删除")
                            resolved.append(entry)
                            continue
                        text = label(entry["name"])
                        if field == "tags":
                            resolved.append(self._mapped_tag(named[(text, entry.get("category_name", "").strip())], mapping))
                        else:
                            found = self.find_author(text)
                            aid = found[0] if found else self.conn.execute("INSERT INTO author(name,name_key,created_at,introduction) VALUES(?,?,?,?)", (text, text.casefold(), self.now_iso(), "")).lastrowid
                            resolved.append(aid)
                            existing = self.get_links("author", aid)
                            extra = entry.get("links", [])
                            if extra:
                                self._put_links("author", aid, existing + [v for v in extra if v["url"] not in {r["url"] for r in existing}])
                            for platform in entry.get("platforms", []):
                                platform = label(platform)
                                self.conn.execute("INSERT OR IGNORE INTO platform(name,name_key) VALUES(?,?)", (platform, platform.casefold()))
                                pid = self.conn.execute("SELECT id FROM platform WHERE name_key=?", (platform.casefold(),)).fetchone()[0]
                                self.conn.execute("INSERT OR IGNORE INTO author_platform VALUES(?,?)", (aid, pid))
                    relation = "media_" + table
                    if item.get("delta"):
                        for remove in item.get("remove_"+field, []):
                            if field == "tags":
                                remove = self._mapped_tag(int(remove), mapping)
                            self.conn.execute(f"DELETE FROM {relation} WHERE media_id=? AND {key}=?", (mid, int(remove)))
                    else:
                        # Preserve inherited flags for entries which have not been changed.
                        marks = ",".join("?" for _ in resolved)
                        self.conn.execute(f"DELETE FROM {relation} WHERE media_id=?" + (f" AND {key} NOT IN ({marks})" if marks else ""), (mid, *resolved))
                    self.conn.executemany(f"INSERT OR IGNORE INTO {relation}(media_id,{key},auto) VALUES(?,?,0)", [(mid, v) for v in resolved])
            for gid, removed in removals.items():
                members = self.get_group_media_ids(gid)
                if not removed.issubset(members):
                    raise ValueError("组成员列表已变化，请重新核对。")
                self._write_group_members(gid, [mid for mid in members if mid not in removed], None)
        self._sync_groups_for_media([int(r["id"]) for r in items])
        for gid in removals:
            self.retry_group_cover(gid)
        for mid in covers:
            self.refresh_media_cover(mid)
        return {**{tid: self._mapped_tag(tid, mapping) for tid in mapping},
                **{change["id"]: None for change in taxonomy if change.get("delete")}}

    def merge_web_metadata(self, source_path, media_map, author_map):
        """Import additive web metadata from a validated configuration snapshot."""
        import sqlite3
        source = sqlite3.connect(source_path)
        source.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            with self._lock, self.conn:
                if 'capture_member' in tables:
                    members = ((r['work_key'], r['position'], r['total'], media_map[r['media_id']])
                               for r in source.execute("SELECT * FROM capture_member") if r['media_id'] in media_map)
                    self.conn.executemany("INSERT OR IGNORE INTO capture_member VALUES(?,?,?,?)", members)
                for kind, mapping in (("media", media_map), ("author", author_map)):
                    if kind+"_link" not in tables:
                        continue
                    for old, new in mapping.items():
                        incoming = [dict(r) for r in source.execute(f"SELECT url,alias FROM {kind}_link WHERE {kind}_id=?", (old,))]
                        current = self.get_links(kind, new)
                        self._put_links(kind, new, current+[r for r in incoming if r["url"] not in {v["url"] for v in current}])
                columns = {r[1] for r in source.execute("PRAGMA table_info(media)")}
                if "published_at" in columns:
                    for old, new in media_map.items():
                        row = source.execute("SELECT published_at FROM media WHERE id=?", (old,)).fetchone()
                        if row:
                            self.conn.execute("UPDATE media SET published_at=COALESCE(published_at,?) WHERE id=?", (normalize_published_at(row[0]), new))
                if "description" in columns:
                    for old, new in media_map.items():
                        row = source.execute("SELECT description FROM media WHERE id=?", (old,)).fetchone()
                        if row:
                            self.conn.execute("UPDATE media SET description=? WHERE id=? AND description=''", (row[0], new))
                if 'source_context' in columns:
                    from .web.source_context import normalize_source_context
                    for old, new in media_map.items():
                        row = source.execute('SELECT source_context FROM media WHERE id=?', (old,)).fetchone()
                        if row:
                            context = normalize_source_context(json.loads(row[0]))
                            self.conn.execute("UPDATE media SET source_context=? WHERE id=? AND source_context='{}'", (json.dumps(context), new))
                if "author_avatar" in tables:
                    for r in source.execute("SELECT * FROM author_avatar"):
                        if r["author_id"] in author_map:
                            self.conn.execute("INSERT OR IGNORE INTO author_avatar VALUES(?,?,?)", (author_map[r["author_id"]], r["content"], r["mime"]))
                if "site_icon" in tables:
                    for r in source.execute("SELECT * FROM site_icon WHERE status='ok'"):
                        self.conn.execute("UPDATE site_icon SET content=?,mime=?,status='ok' WHERE host=? AND status!='ok'", (r["content"], r["mime"], r["host"]))
                self._upgrade_animation_records()
        finally: source.close()


    def save_author_editor(self, body, return_mapping=False):
        from .web.links import normalize_links
        label = str(body.get("name", "")).strip()
        introduction = body.get("introduction", "")
        if not label or len(label)>300 or not isinstance(introduction, str) or len(introduction)>100000:
            raise ValueError("发布者名称或介绍无效")
        links = normalize_links(body.get("links", []))
        platforms = body.get("platforms", [])
        if not isinstance(platforms, list) or len(platforms)>100:
            raise ValueError("活跃平台过多")
        with self._lock, self.conn:
            aid = body.get("id")
            found = self.find_author(label)
            if found and found[0] != aid:
                raise ValueError("已有同名发布者，请直接编辑该发布者")
            cover = body.get("cover_media_id")
            if cover is not None:
                candidate = self.get_media(cover)
                if not candidate or candidate["media_type"] not in ("image", "animation"):
                    raise ValueError("请选择有效图片或动图作为封面")
            if aid:
                if not self.get_author(aid):
                    raise ValueError("发布者已删除")
                self.conn.execute("UPDATE author SET name=?,name_key=?,introduction=?,cover_media_id=? WHERE id=?", (label, label.casefold(), introduction, cover, aid))
            else:
                aid = self.conn.execute("INSERT INTO author(name,name_key,introduction,cover_media_id,created_at) VALUES(?,?,?,?,?)", (label, label.casefold(), introduction, cover, self.now_iso())).lastrowid
            self._put_links("author", aid, links)
            self.conn.execute("DELETE FROM author_platform WHERE author_id=?", (aid,))
            for platform in platforms:
                if not isinstance(platform, str) or not platform.strip() or len(platform)>300:
                    raise ValueError("平台名称无效")
                platform = platform.strip()
                self.conn.execute("INSERT OR IGNORE INTO platform(name,name_key) VALUES(?,?)", (platform, platform.casefold()))
                pid = self.conn.execute("SELECT id FROM platform WHERE name_key=?", (platform.casefold(),)).fetchone()[0]
                self.conn.execute("INSERT OR IGNORE INTO author_platform VALUES(?,?)", (aid, pid))
            self._reserve_author_name(aid, label)
            mapping = self._set_author_aliases(aid, body['aliases']) if 'aliases' in body else {}
        return (aid, mapping) if return_mapping else aid


    def merge_published_at(self, media_id, value, source_url):
        value = normalize_published_at(value)
        if not value:
            return
        with self._lock, self.conn:
            self.conn.execute("UPDATE media SET published_at=? WHERE id=? AND (published_at IS NULL OR published_at='') "
                              "AND EXISTS(SELECT 1 FROM media_link WHERE media_id=media.id AND url=?)", (value, media_id, source_url))

    def _occupied_import_name(self, taxonomy):
        for change in taxonomy:
            if (not isinstance(change, dict) or type(change.get("id")) is not int
                    or not isinstance(change.get("merge_ids", []), list)
                    or not ("name" in change or "category_name" in change)):
                continue
            old = self.tag_editor_state(change.get("id"))
            if not old:
                continue
            name = change.get("name", old["name"])
            category = change.get("category_name", old["category_name"])
            if not isinstance(name, str) or not isinstance(category, str):
                continue
            owner = self.conn.execute(
                "SELECT t.id FROM tag t LEFT JOIN category c ON c.id=t.category_id "
                "WHERE t.name=? AND COALESCE(c.name,'')=? AND t.id<>?",
                (name.strip(), category.strip(), change["id"])).fetchone()
            alias = self._find_tag_alias(name) if "name" in change else None
            other = owner[0] if owner else None
            if other is None and alias:
                other = alias["id"]
            if other and other != change["id"] and other not in change.get("merge_ids", []):
                return dict(kind="occupied", target=change["id"], other=other, current=self.tag_editor_state(other))

    def validate_editor_draft(self, items, taxonomy, *, review_import=False):
        """Validate an import before copying files; final save still validates transactionally."""
        from .web.links import normalize_links
        if not isinstance(items, list) or not 1 <= len(items) <= 20000 or not isinstance(taxonomy, list) or len(taxonomy)>2000:
            raise ValueError("编辑内容过多或为空")

        def label(value, empty=False):
            if not isinstance(value, str) or len(value)>300 or (not empty and not value.strip()):
                raise ValueError("名称无效")

        for row in items:
            if 'published_at' in row:
                normalize_published_at(row['published_at'])
            if 'source_context' in row:
                from .web.source_context import normalize_source_context
                normalize_source_context(row['source_context'])
            for field, limit in (("alias", 300), ("original_name", 300), ("description", 100000), ("notes", 100000)):
                if field in row and (not isinstance(row[field], str) or len(row[field])>limit):
                    raise ValueError("文字内容无效或过长")
            if "links" in row:
                normalize_links(row["links"])
            for field, getter in (("tags", self.get_tag), ("authors", self.get_author)):
                values = row.get(field, [])
                if not isinstance(values, list) or len(values)>2000:
                    raise ValueError("标记过多")
                for value in values:
                    if type(value) is int:
                        if getter(value) is None:
                            raise ValueError("标记已删除，请重新进入编辑页")
                    elif isinstance(value, dict):
                        label(value.get("name"))
                        label(value.get("category_name", ""), True)
                        if field == "authors":
                            normalize_links(value.get("links", []))
                            platforms = value.get("platforms", [])
                            if not isinstance(platforms, list) or len(platforms)>100:
                                raise ValueError("平台过多")
                            for platform in platforms:
                                label(platform)
                    else:raise ValueError("标记无效")
        with self._lock:
            try:
                self.conn.execute("SAVEPOINT editor_tag_preflight")
                try:
                    mapping, named = self._prepare_editor_tags(items, taxonomy)
                finally:
                    self.conn.execute("ROLLBACK TO editor_tag_preflight")
                    self.conn.execute("RELEASE editor_tag_preflight")
            except (ValueError, sqlite3.IntegrityError):
                if review_import and (overlap := self._occupied_import_name(taxonomy)):
                    return overlap
                raise
            if review_import:
                alias_drafts = {(tag["name"].strip(), tag.get("category_name", "").strip()): tag
                                for row in items for tag in row.get("tags", []) if isinstance(tag, dict) and "aliases" in tag}
                for key, draft in alias_drafts.items():
                    # Another batch may have created this draft-only tag in the meantime.
                    # A subsequent alias write must not replace its newly saved rule silently.
                    target = named[key]
                    current = self.tag_editor_state(target)
                    if current and (set(current["aliases"]) != set(draft["aliases"]) or draft.get("merge_ids")):
                        return dict(kind="draft_tag", target=target, draft_names=[list(key)], other=target, current=current)
                confirmed = {source for entry in [*taxonomy, *alias_drafts.values()] for source in entry.get("merge_ids", [])}
                for source in mapping.keys() - confirmed:
                    current = self.tag_editor_state(source)
                    if not current:
                        continue  # A tag created inside this preflight has no library references.
                    target = self._mapped_tag(mapping[source], mapping)
                    draft_names = [list(key) for key in alias_drafts if self._mapped_tag(named[key], mapping) == target]
                    return dict(kind="merge", target=target, draft_names=draft_names, other=source, current=current)
