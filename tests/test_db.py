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
    db = Database(":memory:")
    ids = ["vid001", "vid002", "vid003"]
    unseen = db.unseen_videos(ids)
    assert unseen == ids


def test_unseen_videos_returns_empty_after_mark_seen():
    db = Database(":memory:")
    videos = [_make_video(f"vid{i:03d}") for i in range(3)]
    ids = [v.id for v in videos]

    for v in videos:
        db.mark_seen(v)

    unseen = db.unseen_videos(ids)
    assert unseen == []


def test_unseen_videos_returns_only_new_ones():
    db = Database(":memory:")
    v1 = _make_video("vid001")
    db.mark_seen(v1)

    unseen = db.unseen_videos(["vid001", "vid002"])
    assert unseen == ["vid002"]


def test_mark_seen_is_idempotent():
    db = Database(":memory:")
    v = _make_video("abc")
    db.mark_seen(v)
    db.mark_seen(v)  # should not raise
    assert db.unseen_videos(["abc"]) == []


def test_tables_created_on_init():
    db = Database(":memory:")
    cur = db._conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    )
    tables = {row[0] for row in cur.fetchall()}
    assert {"videos", "findings", "added"}.issubset(tables)
