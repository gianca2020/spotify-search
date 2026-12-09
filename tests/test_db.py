"""Tests for db.Database using :memory: SQLite."""
import json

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
    db = Database(":memory:")
    ids = ["vid001", "vid002", "vid003"]
    unseen = db.unseen_videos(ids)
    assert unseen == ids


def test_unseen_videos_returns_empty_after_done():
    db = Database(":memory:")
    videos = [_make_video(f"vid{i:03d}") for i in range(3)]
    ids = [v.id for v in videos]

    for v in videos:
        db.mark_seen(v)
        db.update_status(v.id, "done")

    unseen = db.unseen_videos(ids)
    assert unseen == []


def test_unseen_videos_returns_only_new_and_pending():
    db = Database(":memory:")
    v1 = _make_video("vid001")
    db.mark_seen(v1)
    db.update_status("vid001", "done")

    unseen = db.unseen_videos(["vid001", "vid002"])
    assert unseen == ["vid002"]


def test_mark_seen_is_idempotent():
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.mark_seen(v)  # should not raise
    # pending videos are retried; mark as done to confirm idempotence
    db.update_status("abc", "done")
    assert db.unseen_videos(["abc"]) == []


def test_update_status_changes_video_status():
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "done")
    cur = db._conn.execute("SELECT status FROM videos WHERE id = ?", ("abc",))
    assert cur.fetchone()[0] == "done"


def test_update_status_stores_error():
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "error", error="something went wrong")
    cur = db._conn.execute("SELECT status, error FROM videos WHERE id = ?", ("abc",))
    row = cur.fetchone()
    assert row[0] == "error"
    assert row[1] == "something went wrong"


def test_save_findings_inserts_rows():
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
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.save_added("abc", ["track_001", "track_002"])
    cur = db._conn.execute("SELECT spotify_track_id FROM added WHERE video_id = ? ORDER BY spotify_track_id", ("abc",))
    rows = [r[0] for r in cur.fetchall()]
    assert rows == ["track_001", "track_002"]


def test_tables_created_on_init():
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
    db = Database(":memory:")
    assert db.get_evidence("nonexistent") is None


def test_evidence_errors_round_trip():
    from fme.evidence import Evidence
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)

    ev = Evidence(provider="groq", errors=["transcript: boom", "onscreen: crash"])
    db.save_evidence("abc", ev)

    retrieved = db.get_evidence("abc")
    assert retrieved.errors == ["transcript: boom", "onscreen: crash"]


def test_evidence_save_overwrites_on_refetch():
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
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "error", error="something failed")
    unseen = db.unseen_videos(["abc"])
    assert "abc" in unseen


def test_unseen_videos_returns_pending_video_for_retry():
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    # status is 'pending' by default after mark_seen
    unseen = db.unseen_videos(["abc"])
    assert "abc" in unseen


def test_unseen_videos_excludes_done():
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "done")
    unseen = db.unseen_videos(["abc"])
    assert "abc" not in unseen


def test_unseen_videos_excludes_review():
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "review")
    unseen = db.unseen_videos(["abc"])
    assert "abc" not in unseen


def test_unseen_videos_excludes_skipped():
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.update_status("abc", "skipped")
    unseen = db.unseen_videos(["abc"])
    assert "abc" not in unseen


def test_reset_video_sets_status_to_pending():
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
    db = Database(":memory:")
    db.mark_seen(_make_video("v1"))
    db.mark_seen(_make_video("v2"))
    db.save_added("v1", ["t1", "t2"])
    db.save_added("v2", ["t3"])

    assert db.added_track_ids() == {"t1", "t2", "t3"}


def test_dry_run_history_survives_reopen_without_overwriting_real_findings(tmp_path):
    from fme.extract import ExtractionItem, ExtractionResult, EvidenceItem

    path = str(tmp_path / "audit.db")
    db = Database(path)
    video = _make_video()
    db.mark_seen(video)
    real_item = ExtractionItem(kind="song", artist="Real", title="Existing")
    db.save_findings(video.id, [real_item])
    db.update_status(video.id, "done")
    result = ExtractionResult(video_type="song_list", items=[
        ExtractionItem(kind=kind, artist="Artist", title=title, confidence=0.82,
                       evidence=[EvidenceItem(source="caption", quote="first quote"),
                                 EvidenceItem(source="onscreen", quote="second quote")])
        for kind, title in [("song", "Song"), ("album", "Album"), ("artist", "")]
    ])
    for _ in range(2):
        run_id = db.start_dry_run({"llm": {"model": "test"}}, {"redo": video.id})
        db.start_dry_run_video(run_id, video)
        db.save_dry_run_result(run_id, video.id, result)
        db.finish_dry_run(run_id, "completed")
    db._conn.close()

    db = Database(path)
    rows = db._conn.execute(
        "SELECT f.run_id, v.video_id, v.url, f.kind, f.artist, f.title, "
        "f.evidence_json, f.confidence FROM dry_run_findings f "
        "JOIN dry_run_videos v USING (run_id, video_id) ORDER BY f.id"
    ).fetchall()
    assert len(rows) == 6
    assert {row[0] for row in rows} == {1, 2}
    assert rows[0][:6] == (1, video.id, video.url, "song", "Artist", "Song")
    assert json.loads(rows[0][6]) == [ev.model_dump() for ev in result.items[0].evidence]
    assert rows[0][7] == 0.82
    assert db._conn.execute("SELECT artist, title FROM findings").fetchall() == [("Real", "Existing")]
    assert db._conn.execute("SELECT status FROM videos").fetchone() == ("done",)
    assert db._conn.execute("SELECT COUNT(*) FROM added").fetchone() == (0,)
    runs = db._conn.execute("SELECT started_at, finished_at, status, config_json, options_json FROM dry_run_runs").fetchall()
    assert all(start and finish and status == "completed" for start, finish, status, _, _ in runs)
    assert json.loads(runs[0][3]) == {"llm": {"model": "test"}}
    assert json.loads(runs[0][4]) == {"redo": video.id}
