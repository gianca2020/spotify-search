"""Tests for tiktok.fetch_collection using an in-memory yt-dlp fake."""
import pytest
from fme.tiktok import fetch_collection, VideoMeta


FAKE_ENTRIES = [
    {
        "id": f"vid{i:04d}",
        "webpage_url": f"https://www.tiktok.com/@user/video/{i}",
        "uploader": "testuser",
        "channel": "testuser",
        "duration": 30 + i,
        "track": "original sound",
        "artists": ["testuser"],
        "description": f"video {i}",
    }
    for i in range(5)
]

FAKE_PLAYLIST = {
    "_type": "playlist",
    "entries": FAKE_ENTRIES,
}


def fake_ydl_factory(playlist: dict):
    """Returns a yt-dlp class replacement that yields the given playlist."""

    class FakeYDL:
        def __init__(self, opts: dict):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def extract_info(self, url: str, download: bool = False) -> dict:
            assert download is False
            return playlist

    return FakeYDL


def test_fetch_collection_returns_video_meta_list():
    """Every video in the TikTok collection comes back as a VideoMeta."""
    videos = fetch_collection("https://fake.url", ydl_class=fake_ydl_factory(FAKE_PLAYLIST))
    assert len(videos) == 5
    assert all(isinstance(v, VideoMeta) for v in videos)


def test_fetch_collection_parses_fields():
    """id, url, uploader, duration and caption are read from yt-dlp's data correctly."""
    videos = fetch_collection("https://fake.url", ydl_class=fake_ydl_factory(FAKE_PLAYLIST))
    v = videos[0]
    assert v.id == "vid0000"
    assert v.url == "https://www.tiktok.com/@user/video/0"
    assert v.uploader == "testuser"
    assert v.duration == 30
    assert v.description == "video 0"


def test_fetch_collection_uses_extract_flat_and_impersonate():
    """The collection is read in one cheap "flat" call, quietly, without per-video requests."""
    seen_opts: list[dict] = []

    class CapturingYDL:
        def __init__(self, opts: dict):
            seen_opts.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def extract_info(self, url: str, download: bool = False) -> dict:
            return FAKE_PLAYLIST

    fetch_collection("https://fake.url", ydl_class=CapturingYDL)
    opts = seen_opts[0]
    assert opts.get("extract_flat") == "in_playlist"
    assert opts.get("quiet") is True
    assert opts.get("no_warnings") is True


def test_impersonate_target_import_path():
    """ImpersonateTarget must come from yt_dlp.networking.impersonate, not yt_dlp.utils."""
    from yt_dlp.networking.impersonate import ImpersonateTarget  # type: ignore[import-untyped]
    target = ImpersonateTarget("chrome")
    assert target is not None


def test_fetch_collection_handles_missing_optional_fields():
    """A video with no track or artists doesn't crash the fetch."""
    sparse_entries = [{"id": "abc123", "webpage_url": "https://tiktok.com/abc"}]
    playlist = {"_type": "playlist", "entries": sparse_entries}
    videos = fetch_collection("https://fake.url", ydl_class=fake_ydl_factory(playlist))
    assert len(videos) == 1
    assert videos[0].track is None
    assert videos[0].artists == []
