"""SQLite state management for fme."""
from __future__ import annotations

import json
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

CREATE TABLE IF NOT EXISTS evidence (
    video_id   TEXT PRIMARY KEY REFERENCES videos(id),
    provider   TEXT NOT NULL,
    transcript TEXT,
    onscreen   TEXT,
    errors     TEXT,
    fetched_at TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: str) -> None:
        self._conn = sqlite3.connect(path)
        self._conn.executescript(_DDL)
        self._conn.commit()

    def unseen_videos(self, ids: list[str]) -> list[str]:
        """Return ids to process: not in the table, or with status pending/error."""
        if not ids:
            return []
        placeholders = ",".join("?" * len(ids))
        cur = self._conn.execute(
            f"SELECT id FROM videos WHERE id IN ({placeholders})"
            " AND status IN ('done', 'review', 'skipped')",
            ids,
        )
        finished = {row[0] for row in cur.fetchall()}
        return [i for i in ids if i not in finished]

    def mark_seen(self, video: VideoMeta, status: str = "pending") -> None:
        """Insert a video record (ignore if already present)."""
        self._conn.execute(
            "INSERT OR IGNORE INTO videos (id, url, first_seen, status) VALUES (?, ?, ?, ?)",
            (video.id, video.url, _now(), status),
        )
        self._conn.commit()

    def update_status(self, video_id: str, status: str, error: str | None = None) -> None:
        """Update the status (and optional error) of an existing video record."""
        self._conn.execute(
            "UPDATE videos SET status = ?, error = ? WHERE id = ?",
            (status, error, video_id),
        )
        self._conn.commit()

    def save_findings(self, video_id: str, items: list) -> None:
        """Persist ExtractionItem instances to the findings table, replacing any earlier rows."""
        self._conn.execute("DELETE FROM findings WHERE video_id = ?", (video_id,))
        for item in items:
            source = item.evidence[0].source if item.evidence else "unknown"
            quote = item.evidence[0].quote if item.evidence else ""
            self._conn.execute(
                "INSERT INTO findings (video_id, kind, artist, title, source, quote, confidence) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (video_id, item.kind, item.artist, item.title, source, quote, item.confidence),
            )
        self._conn.commit()

    def save_added(self, video_id: str, track_ids: list[str]) -> None:
        """Record Spotify track IDs accounted for by a video (newly added or already in the playlist)."""
        for tid in track_ids:
            self._conn.execute(
                "INSERT OR IGNORE INTO added (spotify_track_id, video_id, added_at) VALUES (?, ?, ?)",
                (tid, video_id, _now()),
            )
        self._conn.commit()


    def added_track_ids(self) -> set[str]:
        """Every Spotify track ID accounted for by some video."""
        return {row[0] for row in self._conn.execute("SELECT spotify_track_id FROM added")}

    def reset_video(self, video_id: str) -> None:
        """Delete findings and reset status to pending so the video is retried."""
        self._conn.execute("DELETE FROM findings WHERE video_id = ?", (video_id,))
        self._conn.execute(
            "UPDATE videos SET status = 'pending', error = NULL WHERE id = ?",
            (video_id,),
        )
        self._conn.commit()

    def get_evidence(self, video_id: str):
        """Return cached Evidence for video_id, or None if not cached."""
        from fme.evidence import Evidence
        cur = self._conn.execute(
            "SELECT provider, transcript, onscreen, errors FROM evidence WHERE video_id = ?",
            (video_id,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        provider, transcript, onscreen, errors_json = row
        return Evidence(
            provider=provider,
            transcript=transcript or "",
            onscreen=onscreen or "",
            errors=json.loads(errors_json) if errors_json else [],
        )

    def save_evidence(self, video_id: str, evidence) -> None:
        """Cache Evidence for video_id (upsert)."""
        self._conn.execute(
            "INSERT INTO evidence (video_id, provider, transcript, onscreen, errors, fetched_at)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(video_id) DO UPDATE SET"
            "   provider=excluded.provider,"
            "   transcript=excluded.transcript,"
            "   onscreen=excluded.onscreen,"
            "   errors=excluded.errors,"
            "   fetched_at=excluded.fetched_at",
            (
                video_id,
                evidence.provider,
                evidence.transcript,
                evidence.onscreen,
                json.dumps(evidence.errors),
                _now(),
            ),
        )
        self._conn.commit()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
