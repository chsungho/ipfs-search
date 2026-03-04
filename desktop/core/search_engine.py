"""SQLite FTS5 full-text search engine for IPFS file index."""
import sqlite3
import os
import time
from typing import Optional
import config


DB_PATH = os.path.join(config.DATA_DIR, "search.db")

# Canonical file type buckets
FILE_TYPES = ("video", "audio", "image", "document", "archive", "other")


def mime_to_file_type(mime: str) -> str:
    """Map a MIME type string to a FILE_TYPES bucket."""
    if not mime:
        return "other"
    m = mime.lower()
    if m.startswith("video/"):
        return "video"
    if m.startswith("audio/"):
        return "audio"
    if m.startswith("image/"):
        return "image"
    if m.startswith("text/") or m in (
        "application/pdf", "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-powerpoint",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/rtf", "application/epub+zip",
    ):
        return "document"
    if m in (
        "application/zip", "application/x-tar", "application/x-7z-compressed",
        "application/x-rar-compressed", "application/gzip", "application/x-bzip2",
        "application/x-xz",
    ):
        return "archive"
    return "other"


def ext_to_file_type(ext: str) -> str:
    """Guess file type from extension (fallback when MIME unknown)."""
    e = ext.lower().lstrip(".")
    if e in ("mp4", "mkv", "avi", "mov", "webm", "flv", "wmv", "m4v", "ts", "vob"):
        return "video"
    if e in ("mp3", "flac", "ogg", "wav", "aac", "m4a", "opus", "wma"):
        return "audio"
    if e in ("jpg", "jpeg", "png", "gif", "webp", "bmp", "tiff", "svg", "heic", "avif"):
        return "image"
    if e in ("pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "md",
             "rtf", "epub", "odt", "ods", "odp", "csv"):
        return "document"
    if e in ("zip", "tar", "gz", "bz2", "xz", "7z", "rar", "tar.gz", "tgz"):
        return "archive"
    return "other"


class SearchEngine:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
        return self._conn

    def _init_db(self):
        conn = self._get_conn()
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS files (
                cid          TEXT PRIMARY KEY,
                peer_id      TEXT NOT NULL,
                title        TEXT NOT NULL,
                description  TEXT DEFAULT '',
                tags         TEXT DEFAULT '',
                file_type    TEXT DEFAULT 'other',
                mime_type    TEXT DEFAULT '',
                duration_sec INTEGER DEFAULT 0,
                resolution   TEXT DEFAULT '',
                file_size    INTEGER DEFAULT 0,
                thumbnail_cid TEXT DEFAULT '',
                added_at     TEXT DEFAULT '',
                provider_count INTEGER DEFAULT 0,
                last_seen    REAL DEFAULT 0
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
                cid UNINDEXED,
                title,
                description,
                tags,
                content='files',
                content_rowid='rowid',
                tokenize='unicode61 remove_diacritics 1'
            );

            CREATE TRIGGER IF NOT EXISTS files_ai AFTER INSERT ON files BEGIN
                INSERT INTO files_fts(rowid, cid, title, description, tags)
                VALUES (new.rowid, new.cid, new.title, new.description, new.tags);
            END;

            CREATE TRIGGER IF NOT EXISTS files_ad AFTER DELETE ON files BEGIN
                INSERT INTO files_fts(files_fts, rowid, cid, title, description, tags)
                VALUES ('delete', old.rowid, old.cid, old.title, old.description, old.tags);
            END;

            CREATE TRIGGER IF NOT EXISTS files_au AFTER UPDATE ON files BEGIN
                INSERT INTO files_fts(files_fts, rowid, cid, title, description, tags)
                VALUES ('delete', old.rowid, old.cid, old.title, old.description, old.tags);
                INSERT INTO files_fts(rowid, cid, title, description, tags)
                VALUES (new.rowid, new.cid, new.title, new.description, new.tags);
            END;
        """)
        # Migrate legacy 'videos' table if it exists
        try:
            conn.execute("SELECT 1 FROM videos LIMIT 1")
            conn.execute("""
                INSERT OR IGNORE INTO files
                    (cid, peer_id, title, description, tags, file_type,
                     duration_sec, resolution, file_size, thumbnail_cid,
                     added_at, provider_count, last_seen)
                SELECT cid, peer_id, title, description, tags, 'video',
                       duration_sec, resolution, file_size, thumbnail_cid,
                       added_at, provider_count, last_seen
                FROM videos
            """)
            conn.commit()
        except sqlite3.OperationalError:
            pass  # no legacy table
        conn.commit()

    def upsert(self, cid: str, peer_id: str, title: str,
               description: str = "", tags: list = None,
               file_type: str = "other", mime_type: str = "",
               duration_sec: int = 0, resolution: str = "",
               file_size: int = 0, thumbnail_cid: str = "",
               added_at: str = "", provider_count: int = 0):
        tags_str = " ".join(tags) if tags else ""
        conn = self._get_conn()
        now = time.time()
        conn.execute("""
            INSERT INTO files
                (cid, peer_id, title, description, tags, file_type, mime_type,
                 duration_sec, resolution, file_size, thumbnail_cid,
                 added_at, provider_count, last_seen)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(cid) DO UPDATE SET
                peer_id=excluded.peer_id,
                title=excluded.title,
                description=excluded.description,
                tags=excluded.tags,
                file_type=excluded.file_type,
                mime_type=excluded.mime_type,
                duration_sec=excluded.duration_sec,
                resolution=excluded.resolution,
                file_size=excluded.file_size,
                thumbnail_cid=excluded.thumbnail_cid,
                added_at=excluded.added_at,
                provider_count=CASE WHEN excluded.provider_count > 0
                                    THEN excluded.provider_count
                                    ELSE files.provider_count END,
                last_seen=?
        """, (cid, peer_id, title, description, tags_str, file_type, mime_type,
              duration_sec, resolution, file_size, thumbnail_cid,
              added_at, provider_count, now))
        conn.commit()

    def upsert_bulk(self, peer_id: str, files: list):
        """Bulk upsert from manifest file list."""
        for f in files:
            self.upsert(
                cid=f.get("cid", ""),
                peer_id=peer_id,
                title=f.get("title", ""),
                description=f.get("description", ""),
                tags=f.get("tags", []),
                file_type=f.get("file_type", "other"),
                mime_type=f.get("mime_type", ""),
                duration_sec=f.get("duration_sec", 0),
                resolution=f.get("resolution", ""),
                file_size=f.get("file_size", 0),
                thumbnail_cid=f.get("thumbnail_cid", ""),
                added_at=f.get("added_at", ""),
            )

    def search(self, query: str, limit: int = 50,
               file_type: str = "") -> list:
        """Full-text search with BM25 + provider_count boost.
        file_type: optional filter e.g. 'video', 'audio', 'image', ''=all
        """
        if not query or not query.strip():
            return self.recent(limit, file_type=file_type)

        conn = self._get_conn()
        tokens = query.strip().split()
        fts_query = " ".join(f'"{t}"*' for t in tokens)

        type_filter = "AND v.file_type = ?" if file_type else ""
        params = [fts_query]
        if file_type:
            params.append(file_type)
        params.append(limit)

        try:
            rows = conn.execute(f"""
                SELECT v.cid, v.peer_id, v.title, v.description, v.tags,
                       v.file_type, v.mime_type, v.duration_sec, v.resolution,
                       v.file_size, v.thumbnail_cid, v.added_at, v.provider_count,
                       bm25(files_fts) AS rank
                FROM files_fts
                JOIN files v ON v.cid = files_fts.cid
                WHERE files_fts MATCH ? {type_filter}
                ORDER BY (rank - v.provider_count * 0.1) ASC
                LIMIT ?
            """, params).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.OperationalError:
            pattern = f"%{query}%"
            type_clause = "AND file_type = ?" if file_type else ""
            p2 = [pattern, pattern, pattern]
            if file_type:
                p2.append(file_type)
            p2.append(limit)
            rows = conn.execute(f"""
                SELECT cid, peer_id, title, description, tags,
                       file_type, mime_type, duration_sec, resolution,
                       file_size, thumbnail_cid, added_at, provider_count,
                       0 AS rank
                FROM files
                WHERE (title LIKE ? OR description LIKE ? OR tags LIKE ?)
                {type_clause}
                ORDER BY provider_count DESC
                LIMIT ?
            """, p2).fetchall()
            return [dict(r) for r in rows]

    def recent(self, limit: int = 50, file_type: str = "") -> list:
        conn = self._get_conn()
        type_clause = "WHERE file_type = ?" if file_type else ""
        params = [file_type, limit] if file_type else [limit]
        rows = conn.execute(f"""
            SELECT cid, peer_id, title, description, tags,
                   file_type, mime_type, duration_sec, resolution,
                   file_size, thumbnail_cid, added_at, provider_count,
                   0 AS rank
            FROM files
            {type_clause}
            ORDER BY last_seen DESC
            LIMIT ?
        """, params).fetchall()
        return [dict(r) for r in rows]

    def update_provider_count(self, cid: str, count: int):
        conn = self._get_conn()
        conn.execute("UPDATE files SET provider_count=? WHERE cid=?", (count, cid))
        conn.commit()

    def get(self, cid: str) -> Optional[dict]:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM files WHERE cid=?", (cid,)).fetchone()
        return dict(row) if row else None

    def all_cids(self) -> list:
        conn = self._get_conn()
        rows = conn.execute("SELECT cid FROM files").fetchall()
        return [r[0] for r in rows]

    def remove_peer(self, peer_id: str):
        conn = self._get_conn()
        conn.execute("DELETE FROM files WHERE peer_id=?", (peer_id,))
        conn.commit()

    def count(self) -> int:
        conn = self._get_conn()
        return conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]

    def close(self):
        if self._conn:
            self._conn.close()
            self._conn = None
