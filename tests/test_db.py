"""Tests for db.Database using :memory: SQLite."""
from fme.db import Database
from fme.tiktok import VideoMeta


def _make_video(id: str = "abc123") -> VideoMeta:
    return VideoMeta(
        id=id,
        url=f"https://tiktok.com/{id}",
        uploader="testuser",
        channel="testuser",
        duration=30,
        track=None,
        artists=[],
        description="test video",
    )


def test_unseen_videos_returns_all_on_first_call():
    """On a fresh database, every video counts as new."""
    db = Database(":memory:")
    ids = ["vid001", "vid002", "vid003"]
    unseen = db.unseen_videos(ids)
    assert unseen == ids


def test_unseen_videos_returns_empty_after_done():
    """Videos marked done are not processed again on the next run."""
    db = Database(":memory:")
    videos = [_make_video(f"vid{i:03d}") for i in range(3)]
    ids = [v.id for v in videos]

    for v in videos:
        db.mark_seen(v)
        db.update_status(v.id, "done")

    unseen = db.unseen_videos(ids)
    assert unseen == []


def test_unseen_videos_returns_only_new_and_pending():
    """Only videos not yet finished are returned; a done video is left out."""
    db = Database(":memory:")
    v1 = _make_video("vid001")
    db.mark_seen(v1)
    db.update_status("vid001", "done")

    unseen = db.unseen_videos(["vid001", "vid002"])
    assert unseen == ["vid002"]


def test_mark_seen_is_idempotent():
    """Marking the same video seen twice doesn't crash or create a duplicate."""
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.mark_seen(v)  # should not raise
    # pending videos are retried; mark as done to confirm idempotence
    db.update_status("abc", "done")
    assert db.unseen_videos(["abc"]) == []


def test_update_status_changes_video_status():
    """update_status saves the new status (e.g. done)."""
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "done")
    cur = db._conn.execute("SELECT status FROM videos WHERE id = ?", ("abc",))
    assert cur.fetchone()[0] == "done"


def test_update_status_stores_error():
    """An error status keeps its message, so you can see why a video failed."""
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "error", error="something went wrong")
    cur = db._conn.execute("SELECT status, error FROM videos WHERE id = ?", ("abc",))
    row = cur.fetchone()
    assert row[0] == "error"
    assert row[1] == "something went wrong"


def test_save_findings_inserts_rows():
    """What the LLM extracted (title, artist) is saved for the video."""
    from fme.extract import ExtractionItem, EvidenceItem
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    items = [
        ExtractionItem(
            kind="song", artist="Mazzy Star", title="Fade Into You",
            evidence=[EvidenceItem(source="caption", quote="fade into you")],
            confidence=0.95,
        )
    ]
    db.save_findings("abc", items)
    cur = db._conn.execute("SELECT title, artist FROM findings WHERE video_id = ?", ("abc",))
    row = cur.fetchone()
    assert row == ("Fade Into You", "Mazzy Star")


def test_save_added_inserts_rows():
    """The Spotify track IDs a video produced are saved, linked to that video."""
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.save_added("abc", ["track_001", "track_002"])
    cur = db._conn.execute("SELECT spotify_track_id FROM added WHERE video_id = ? ORDER BY spotify_track_id", ("abc",))
    rows = [r[0] for r in cur.fetchall()]
    assert rows == ["track_001", "track_002"]


def test_tables_created_on_init():
    """Opening the database creates all four tables."""
    db = Database(":memory:")
    cur = db._conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    )
    tables = {row[0] for row in cur.fetchall()}
    assert {"videos", "findings", "added", "evidence"}.issubset(tables)


# ---------------------------------------------------------------------------
# M2: evidence cache round-trip
# ---------------------------------------------------------------------------

def test_evidence_round_trips():
    """Cached evidence (transcript, on-screen text) comes back exactly as saved."""
    from fme.evidence import Evidence
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)

    ev = Evidence(transcript="hello", onscreen="world", provider="groq", errors=[])
    db.save_evidence("abc", ev)

    retrieved = db.get_evidence("abc")
    assert retrieved is not None
    assert retrieved.transcript == "hello"
    assert retrieved.onscreen == "world"
    assert retrieved.provider == "groq"
    assert retrieved.errors == []


def test_evidence_missing_returns_none():
    """A video with no cached evidence returns None, not an empty result."""
    db = Database(":memory:")
    assert db.get_evidence("nonexistent") is None


def test_evidence_errors_round_trip():
    """Evidence errors are cached too, so a failed video can be spotted and retried."""
    from fme.evidence import Evidence
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)

    ev = Evidence(provider="groq", errors=["transcript: boom", "onscreen: crash"])
    db.save_evidence("abc", ev)

    retrieved = db.get_evidence("abc")
    assert retrieved.errors == ["transcript: boom", "onscreen: crash"]


def test_evidence_save_overwrites_on_refetch():
    """Re-fetching evidence replaces the old cached copy."""
    from fme.evidence import Evidence
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)

    db.save_evidence("abc", Evidence(transcript="old", provider="groq"))
    db.save_evidence("abc", Evidence(transcript="new", provider="groq"))

    retrieved = db.get_evidence("abc")
    assert retrieved.transcript == "new"


# ---------------------------------------------------------------------------
# F4 fixes: unseen_videos retries pending/error; reset_video
# ---------------------------------------------------------------------------

def test_unseen_videos_returns_error_video_for_retry():
    """Videos that errored are retried on the next run."""
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "error", error="something failed")
    unseen = db.unseen_videos(["abc"])
    assert "abc" in unseen


def test_unseen_videos_returns_pending_video_for_retry():
    """Videos left pending (e.g. a crash mid-run) are retried on the next run."""
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    # status is 'pending' by default after mark_seen
    unseen = db.unseen_videos(["abc"])
    assert "abc" in unseen


def test_unseen_videos_excludes_done():
    """Done videos are not retried."""
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "done")
    unseen = db.unseen_videos(["abc"])
    assert "abc" not in unseen


def test_unseen_videos_excludes_review():
    """Videos sent to review are not retried automatically."""
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "review")
    unseen = db.unseen_videos(["abc"])
    assert "abc" not in unseen


def test_unseen_videos_excludes_skipped():
    """Skipped (not music) videos are not retried."""
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "skipped")
    unseen = db.unseen_videos(["abc"])
    assert "abc" not in unseen


def test_reset_video_sets_status_to_pending():
    """--redo puts a finished video back to pending so it runs again."""
    from fme.extract import ExtractionItem, EvidenceItem
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "review")
    db.save_findings("abc", [
        ExtractionItem(
            kind="song", artist="A", title="B",
            evidence=[EvidenceItem(source="caption", quote="q")],
            confidence=0.9,
        )
    ])
    db.reset_video("abc")
    cur = db._conn.execute("SELECT status FROM videos WHERE id = ?", ("abc",))
    assert cur.fetchone()[0] == "pending"


def test_reset_video_clears_findings():
    """--redo deletes the video's old findings so they aren't mixed with the new ones."""
    from fme.extract import ExtractionItem, EvidenceItem
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.save_findings("abc", [
        ExtractionItem(
            kind="song", artist="A", title="B",
            evidence=[EvidenceItem(source="caption", quote="q")],
            confidence=0.9,
        )
    ])
    db.reset_video("abc")
    cur = db._conn.execute("SELECT COUNT(*) FROM findings WHERE video_id = ?", ("abc",))
    assert cur.fetchone()[0] == 0


def test_save_findings_replaces_existing_rows_for_video():
    """Saving findings twice (a retry) replaces them instead of duplicating rows."""
    from fme.extract import ExtractionItem, EvidenceItem

    db = Database(":memory:")
    db.mark_seen(_make_video("v1"))
    item = ExtractionItem(
        kind="song", artist="A", title="T", confidence=0.9,
        evidence=[EvidenceItem(source="caption", quote="q")],
    )

    db.save_findings("v1", [item])
    db.save_findings("v1", [item])  # a retry must not duplicate rows

    n = db._conn.execute("SELECT COUNT(*) FROM findings WHERE video_id='v1'").fetchone()[0]
    assert n == 1


def test_added_track_ids_returns_every_recorded_track():
    """added_track_ids returns every track any video accounts for (used for "no source" list)."""
    db = Database(":memory:")
    db.mark_seen(_make_video("v1"))
    db.mark_seen(_make_video("v2"))
    db.save_added("v1", ["t1", "t2"])
    db.save_added("v2", ["t3"])

    assert db.added_track_ids() == {"t1", "t2", "t3"}
