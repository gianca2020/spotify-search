"""SQLite state management for fme."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from fme.tiktok import VideoMeta

_DDL = """
CREATE TABLE IF NOT EXISTS videos (
    id          TEXT PRIMARY KEY,
    url         TEXT NOT NULL,
    first_seen  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',
    error       TEXT
);

CREATE TABLE IF NOT EXISTS findings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id    TEXT NOT NULL REFERENCES videos(id),
    kind        TEXT NOT NULL,
    artist      TEXT,
    title       TEXT,
    album       TEXT,
    source      TEXT,
    quote       TEXT,
    confidence  REAL
);

CREATE TABLE IF NOT EXISTS added (
    spotify_track_id TEXT PRIMARY KEY,
    video_id         TEXT NOT NULL REFERENCES videos(id),
    added_at         TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: str) -> None:
        self._conn = sqlite3.connect(path)
        self._conn.executescript(_DDL)
        self._conn.commit()

    def unseen_videos(self, ids: list[str]) -> list[str]:
        """Return ids not yet in the videos table, preserving input order."""
        if not ids:
            return []
        placeholders = ",".join("?" * len(ids))
        cur = self._conn.execute(
            f"SELECT id FROM videos WHERE id IN ({placeholders})", ids
        )
        seen = {row[0] for row in cur.fetchall()}
        return [i for i in ids if i not in seen]

    def mark_seen(self, video: VideoMeta, status: str = "pending") -> None:
        """Insert a video record (ignore if already present)."""
        self._conn.execute(
            "INSERT OR IGNORE INTO videos (id, url, first_seen, status) VALUES (?, ?, ?, ?)",
            (video.id, video.url, _now(), status),
        )
        self._conn.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
