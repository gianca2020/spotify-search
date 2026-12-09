"""Tests for the sync CLI command using Click's test runner and in-memory fakes."""
import os
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock, call

import pytest
from click.testing import CliRunner

from fme.cli import main
from fme.db import Database
from fme.tiktok import VideoMeta
from fme.report import TrackAdded


@pytest.fixture(autouse=True)
def _isolate_cli(tmp_path, monkeypatch):
    """Keep CLI artifacts out of the workspace and never call a model service."""
    config = Path(__file__).resolve().parents[1] / "config.toml"
    (tmp_path / "config.toml").write_text(config.read_text())
    monkeypatch.chdir(tmp_path)
    from fme.extract import ExtractionResult
    with patch("fme.cli.extract", return_value=ExtractionResult(video_type="not_music_rec")):
        yield


@pytest.fixture(autouse=True)
def _fake_evidence_provider():
    """Never run the real agy or download anything; tests override as needed."""
    from fme.evidence import Evidence

    fake = MagicMock()
    fake.return_value.gather.return_value = Evidence(provider="agy")
    with patch("fme.cli.AgyProvider", fake), patch("fme.cli.download_video"):
        yield fake


def _make_videos(n: int) -> list[VideoMeta]:
    return [
        VideoMeta(
            id=f"vid{i:03d}",
            url=f"https://tiktok.com/vid{i:03d}",
            uploader="u",
            channel="u",
            duration=30,
            track=None,
            artists=[],
            description="",
        )
        for i in range(n)
    ]


def test_sync_dry_run_prints_new_video_count():
    runner = CliRunner()
    videos = _make_videos(3)

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB:
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        result = runner.invoke(main, ["sync", "--dry-run"])

    assert result.exit_code == 0, result.output
    assert "3 new" in result.output


def test_sync_dry_run_does_not_write_real_sync_state():
    runner = CliRunner()
    videos = _make_videos(2)

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB:
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        runner.invoke(main, ["sync", "--dry-run"])

    MockDB.return_value.mark_seen.assert_not_called()
    MockDB.return_value.save_findings.assert_not_called()
    MockDB.return_value.update_status.assert_not_called()
    MockDB.return_value.save_added.assert_not_called()
    MockDB.return_value.start_dry_run.assert_called_once()


def test_sync_without_dry_run_writes_to_db():
    runner = CliRunner()
    videos = _make_videos(2)

    mock_spotify = MagicMock()
    mock_spotify.get_or_create_playlist.return_value = ("pl_id", False)
    mock_spotify.playlist_track_ids.return_value = set()
    mock_spotify.search_tracks.return_value = []

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB, \
         patch("fme.cli.SpotifyClient") as MockSpotify, \
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id"}):
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        MockSpotify.from_auth.return_value = mock_spotify
        runner.invoke(main, ["sync"])

    assert MockDB.return_value.mark_seen.call_count == 2


def test_sync_without_dry_run_writes_report():
    runner = CliRunner()
    videos = _make_videos(1)

    mock_spotify = MagicMock()
    mock_spotify.get_or_create_playlist.return_value = ("pl_id", False)
    mock_spotify.playlist_track_ids.return_value = set()
    mock_spotify.search_tracks.return_value = []

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB, \
         patch("fme.cli.SpotifyClient") as MockSpotify, \
         patch("fme.cli.write_report") as mock_write_report, \
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id"}):
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        MockSpotify.from_auth.return_value = mock_spotify
        result = runner.invoke(main, ["sync"])

    assert result.exit_code == 0, result.output
    mock_write_report.assert_called_once()


def test_sync_without_client_id_raises_error():
    runner = CliRunner()
    videos = _make_videos(1)

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB, \
         patch("fme.cli.load_dotenv"), \
         patch.dict("os.environ", {}, clear=True):
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        result = runner.invoke(main, ["sync"])

    assert result.exit_code != 0
    assert "SPOTIFY_CLIENT_ID" in result.output


def test_sync_dry_run_zero_new_videos():
    runner = CliRunner()

    with patch("fme.cli.fetch_collection", return_value=_make_videos(1)), \
         patch("fme.cli.Database") as MockDB:
        MockDB.return_value.unseen_videos.return_value = []
        result = runner.invoke(main, ["sync", "--dry-run"])

    assert result.exit_code == 0
    assert "0 new" in result.output


def test_sync_dry_run_redo_does_not_reset_video():
    """Dry-run redo processes the video without deleting real findings."""
    runner = CliRunner()
    videos = _make_videos(1)

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB:
        MockDB.return_value.unseen_videos.return_value = [videos[0].id]
        result = runner.invoke(main, ["sync", "--dry-run", "--redo", videos[0].id])

    assert result.exit_code == 0, result.output
    MockDB.return_value.reset_video.assert_not_called()
    MockDB.return_value.start_dry_run_video.assert_called_once()


def test_load_dotenv_is_called_in_main():
    """load_dotenv() is invoked at main() startup, before any sync logic."""
    runner = CliRunner()
    with patch("fme.cli.load_dotenv") as mock_ld, \
         patch("fme.cli.fetch_collection", return_value=[]), \
         patch("fme.cli.Database") as MockDB:
        MockDB.return_value.unseen_videos.return_value = []
        runner.invoke(main, ["sync", "--dry-run"])
    mock_ld.assert_called_once()


def test_sync_refetch_flag_skips_evidence_cache():
    """--refetch ignores cached evidence and re-gathers."""
    runner = CliRunner()
    videos = _make_videos(1)

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB, \
         patch("fme.cli.AgyProvider") as MockProvider:
        db_mock = MockDB.return_value
        db_mock.unseen_videos.return_value = [videos[0].id]
        from fme.evidence import Evidence
        db_mock.get_evidence.return_value = Evidence(transcript="cached", provider="agy")
        MockProvider.return_value.gather.return_value = Evidence(transcript="fresh", provider="agy")
        result = runner.invoke(main, ["sync", "--dry-run", "--refetch"])

    assert result.exit_code == 0, result.output
    MockProvider.return_value.gather.assert_called_once()


def test_sync_video_error_does_not_stop_run():
    """A crash on video 2 of 3 leaves it as error; videos 1 and 3 are still processed."""
    runner = CliRunner()
    videos = _make_videos(3)
    db = Database(":memory:")

    mock_spotify = MagicMock()
    mock_spotify.get_or_create_playlist.return_value = ("pl_id", False)
    mock_spotify.playlist_track_ids.return_value = set()
    mock_spotify.search_tracks.return_value = []

    call_count = {"n": 0}

    def boom_on_second(description, track, artists, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 2:
            raise RuntimeError("simulated crash on video 2")
        from fme.extract import ExtractionResult
        return ExtractionResult(video_type="not_music_rec", items=[])

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database", return_value=db), \
         patch("fme.cli.SpotifyClient") as MockSpotify, \
         patch("fme.cli.extract", side_effect=boom_on_second), \
         patch("fme.cli.load_dotenv"), \
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id"}):
        MockSpotify.from_auth.return_value = mock_spotify
        result = runner.invoke(main, ["sync"])

    assert result.exit_code == 0, result.output

    cur = db._conn.execute("SELECT id, status FROM videos ORDER BY id")
    rows = {r[0]: r[1] for r in cur.fetchall()}
    assert rows[videos[1].id] == "error", f"expected error, got {rows.get(videos[1].id)}"
    assert rows[videos[0].id] != "error"
    assert rows[videos[2].id] != "error"


def test_eval_with_evidence_passes_transcript_to_extract():
    """--with-evidence loads cached transcript+onscreen from DB for each row."""
    import csv, tempfile, os
    runner = CliRunner()

    # Minimal fixture CSV
    rows = [
        {"video_id": "vid001", "confidence": "high",
         "description": "desc", "track": "Fade Into You",
         "artists": "Mazzy Star", "uploader": "u",
         "expected_title": "Fade Into You", "expected_artist": "Mazzy Star"},
    ]

    from fme.extract import ExtractionResult, ExtractionItem, EvidenceItem
    from fme.evidence import Evidence

    extract_result = ExtractionResult(
        video_type="song",
        items=[ExtractionItem(
            kind="song",
            title="Fade Into You",
            artist="Mazzy Star",
            confidence=0.9,
            evidence=[EvidenceItem(source="transcript", quote="fade into you")],
        )],
    )

    with tempfile.TemporaryDirectory() as tmp:
        fixture_path = os.path.join(tmp, "fixture.csv")
        with open(fixture_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)

        with patch("fme.cli.Database") as MockDB, \
             patch("fme.cli.extract", return_value=extract_result) as mock_extract, \
             patch("fme.cli.load_dotenv"):
            db_mock = MockDB.return_value
            db_mock.get_evidence.return_value = Evidence(
                transcript="voiceover: fade into you mazzy star",
                onscreen="fade into you",
                provider="groq",
            )

            result = runner.invoke(main, ["eval", "--fixture", fixture_path, "--with-evidence"])

    assert result.exit_code == 0, result.output

    # extract should be called with the evidence transcript and onscreen text
    call_kwargs = mock_extract.call_args
    assert call_kwargs.kwargs.get("transcript") == "voiceover: fade into you mazzy star"
    assert call_kwargs.kwargs.get("onscreen_text") == "fade into you"


# ---------------------------------------------------------------------------
# Task 4: TrackAdded.via, album/artist CLI loop
# ---------------------------------------------------------------------------

def test_track_added_has_via_field():
    """TrackAdded must have an optional via field defaulting to empty string."""
    t = TrackAdded(title="Halah", artist="Mazzy Star", kind="song",
                   evidence=[])
    assert hasattr(t, "via")
    assert t.via == ""


def test_sync_album_query_adds_two_tracks():
    """Album query returning 2 tracks → add_tracks called with both IDs."""
    from fme.extract import ExtractionResult, ExtractionItem, EvidenceItem
    from fme.match import CollectionMatch, MatchedTrack

    videos = _make_videos(1)
    videos[0].description = "she hangs brightly"
    extract_result = ExtractionResult(
        video_type="album_rec",
        items=[ExtractionItem(
            kind="album",
            title="She Hangs Brightly",
            artist="Mazzy Star",
            confidence=0.9,
            evidence=[EvidenceItem(source="caption", quote="she hangs brightly")],
        )],
    )
    cm = CollectionMatch(
        kind="album",
        entity_id="alb1",
        entity_name="She Hangs Brightly",
        entity_artist="Mazzy Star",
        score=0.95,
        tracks=[
            MatchedTrack(track_id="t1", name="Halah", artist="Mazzy Star"),
            MatchedTrack(track_id="t2", name="Blue Flower", artist="Mazzy Star"),
        ],
    )

    runner = CliRunner()
    mock_spotify = MagicMock()
    mock_spotify.get_or_create_playlist.return_value = ("pl_id", False)
    mock_spotify.playlist_track_ids.return_value = set()
    mock_spotify.search_tracks.return_value = []

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB, \
         patch("fme.cli.SpotifyClient") as MockSpotify, \
         patch("fme.cli.extract", return_value=extract_result), \
         patch("fme.cli.find_collection_match", return_value=cm), \
         patch("fme.cli.write_report") as mock_write_report, \
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id"}):
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        MockSpotify.from_auth.return_value = mock_spotify
        result = runner.invoke(main, ["sync"])

    assert result.exit_code == 0, result.output
    mock_spotify.add_tracks.assert_called_once()
    call_args = mock_spotify.add_tracks.call_args
    track_ids = call_args.args[1] if len(call_args.args) > 1 else call_args.kwargs.get("track_ids", [])
    assert set(track_ids) == {"t1", "t2"}

    report_args = mock_write_report.call_args.args[0]
    added = report_args[0].added
    assert len(added) == 2
    assert all(ta.via != "" for ta in added), "via field should be set for album tracks"


def test_sync_collection_low_confidence_routes_to_review():
    """CollectionMatch with score < min_match_score and empty tracks → TrackReview low_confidence."""
    from fme.extract import ExtractionResult, ExtractionItem, EvidenceItem
    from fme.match import CollectionMatch

    videos = _make_videos(1)
    videos[0].description = "beach house"
    extract_result = ExtractionResult(
        video_type="artist_rec",
        items=[ExtractionItem(
            kind="artist",
            title="",
            artist="Beach House",
            confidence=0.9,
            evidence=[EvidenceItem(source="caption", quote="beach house")],
        )],
    )
    cm = CollectionMatch(
        kind="artist",
        entity_id="a1",
        entity_name="Beach",
        entity_artist="",
        score=0.75,
        tracks=[],
    )

    runner = CliRunner()
    mock_spotify = MagicMock()
    mock_spotify.get_or_create_playlist.return_value = ("pl_id", False)
    mock_spotify.playlist_track_ids.return_value = set()

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB, \
         patch("fme.cli.SpotifyClient") as MockSpotify, \
         patch("fme.cli.extract", return_value=extract_result), \
         patch("fme.cli.find_collection_match", return_value=cm), \
         patch("fme.cli.write_report") as mock_write_report, \
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id"}):
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        MockSpotify.from_auth.return_value = mock_spotify
        result = runner.invoke(main, ["sync"])

    assert result.exit_code == 0, result.output
    mock_spotify.add_tracks.assert_not_called()
    report_args = mock_write_report.call_args.args[0]
    review = report_args[0].review
    assert len(review) == 1
    assert review[0].reason == "low_confidence"
    assert review[0].candidate_name == "Beach"


def test_sync_collection_no_tracks_routes_to_review():
    """CollectionMatch above min_match_score but tracks=[] → TrackReview no_tracks."""
    from fme.extract import ExtractionResult, ExtractionItem, EvidenceItem
    from fme.match import CollectionMatch

    videos = _make_videos(1)
    videos[0].description = "mazzy star"
    extract_result = ExtractionResult(
        video_type="artist_rec",
        items=[ExtractionItem(
            kind="artist",
            title="",
            artist="Mazzy Star",
            confidence=0.9,
            evidence=[EvidenceItem(source="caption", quote="mazzy star")],
        )],
    )
    cm = CollectionMatch(
        kind="artist",
        entity_id="a1",
        entity_name="Mazzy Star",
        entity_artist="",
        score=0.98,
        tracks=[],  # confident match but no tracks returned
    )

    runner = CliRunner()
    mock_spotify = MagicMock()
    mock_spotify.get_or_create_playlist.return_value = ("pl_id", False)
    mock_spotify.playlist_track_ids.return_value = set()

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB, \
         patch("fme.cli.SpotifyClient") as MockSpotify, \
         patch("fme.cli.extract", return_value=extract_result), \
         patch("fme.cli.find_collection_match", return_value=cm), \
         patch("fme.cli.write_report") as mock_write_report, \
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id"}):
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        MockSpotify.from_auth.return_value = mock_spotify
        result = runner.invoke(main, ["sync"])

    assert result.exit_code == 0, result.output
    mock_spotify.add_tracks.assert_not_called()
    report_args = mock_write_report.call_args.args[0]
    review = report_args[0].review
    assert len(review) == 1
    assert review[0].reason == "no_tracks"


def test_sync_collection_no_match_routes_to_review():
    """find_collection_match returning None → TrackReview no_match."""
    from fme.extract import ExtractionResult, ExtractionItem, EvidenceItem

    videos = _make_videos(1)
    videos[0].description = "unknown band"
    extract_result = ExtractionResult(
        video_type="artist_rec",
        items=[ExtractionItem(
            kind="artist",
            title="",
            artist="Unknown Band",
            confidence=0.9,
            evidence=[EvidenceItem(source="caption", quote="unknown band")],
        )],
    )

    runner = CliRunner()
    mock_spotify = MagicMock()
    mock_spotify.get_or_create_playlist.return_value = ("pl_id", False)
    mock_spotify.playlist_track_ids.return_value = set()

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB, \
         patch("fme.cli.SpotifyClient") as MockSpotify, \
         patch("fme.cli.extract", return_value=extract_result), \
         patch("fme.cli.find_collection_match", return_value=None), \
         patch("fme.cli.write_report") as mock_write_report, \
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id"}):
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        MockSpotify.from_auth.return_value = mock_spotify
        result = runner.invoke(main, ["sync"])

    assert result.exit_code == 0, result.output
    mock_spotify.add_tracks.assert_not_called()
    report_args = mock_write_report.call_args.args[0]
    review = report_args[0].review
    assert len(review) == 1
    assert review[0].reason == "no_match"


def test_sync_collection_skips_track_already_in_playlist():
    """A track already in existing_track_ids must not be added again."""
    from fme.extract import ExtractionResult, ExtractionItem, EvidenceItem
    from fme.match import CollectionMatch, MatchedTrack

    videos = _make_videos(1)
    videos[0].description = "she hangs brightly"
    extract_result = ExtractionResult(
        video_type="album_rec",
        items=[ExtractionItem(
            kind="album",
            title="She Hangs Brightly",
            artist="Mazzy Star",
            confidence=0.9,
            evidence=[EvidenceItem(source="caption", quote="she hangs brightly")],
        )],
    )
    cm = CollectionMatch(
        kind="album",
        entity_id="alb1",
        entity_name="She Hangs Brightly",
        entity_artist="Mazzy Star",
        score=0.95,
        tracks=[
            MatchedTrack(track_id="existing_track", name="Halah", artist="Mazzy Star"),
        ],
    )

    runner = CliRunner()
    mock_spotify = MagicMock()
    mock_spotify.get_or_create_playlist.return_value = ("pl_id", False)
    mock_spotify.playlist_track_ids.return_value = {"existing_track"}  # already there

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB, \
         patch("fme.cli.SpotifyClient") as MockSpotify, \
         patch("fme.cli.extract", return_value=extract_result), \
         patch("fme.cli.find_collection_match", return_value=cm), \
         patch("fme.cli.write_report"), \
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id"}):
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        MockSpotify.from_auth.return_value = mock_spotify
        result = runner.invoke(main, ["sync"])

    assert result.exit_code == 0, result.output
    mock_spotify.add_tracks.assert_not_called()


# ---------------------------------------------------------------------------
# Step 2: run reliability
# ---------------------------------------------------------------------------

import httpx

from fme.evidence import Evidence
from fme.extract import ExtractionItem, ExtractionResult
from fme.extract import EvidenceItem as _EvItem
from fme.match import MatchResult


def _song_result(title: str = "Omaha", artist: str = "Moby Grape") -> ExtractionResult:
    return ExtractionResult(
        video_type="song_feature",
        items=[ExtractionItem(
            kind="song", artist=artist, title=title, confidence=0.9,
            evidence=[_Ev(source="caption", quote=f"{artist}, {title}")],
        )],
    )


_Ev = _EvItem


def _write_cfg(tmp_path, *, playlist_id: str = "PL_CFG", provider: str = "agy") -> str:
    id_line = f'playlist_id = "{playlist_id}"' if playlist_id else ""
    path = tmp_path / "config.toml"
    path.write_text(
        '[tiktok]\ncollection_url = "http://x"\n'
        f'[spotify]\nplaylist_name = "for my ears"\n{id_line}\n'
        f'[evidence]\nprovider = "{provider}"\n'
        '[review]\nmin_match_score = 0.85\nreview_floor = 0.70\n'
    )
    return str(path)


def _spotify(**overrides) -> MagicMock:
    sp = MagicMock()
    sp.get_or_create_playlist.return_value = ("PL_BY_NAME", False)
    sp.playlist_track_ids.return_value = set()
    for k, v in overrides.items():
        setattr(sp, k, v)
    return sp


def _http_404() -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "https://api.spotify.com/v1/playlists/x/items")
    return httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))


def _sync(tmp_path, monkeypatch, *, args=(), videos=None, db=None, spotify=None,
          extract_fn=None, match=None, cfg_path=None, env=None):
    monkeypatch.chdir(tmp_path)
    if videos is None:
        videos = _make_videos(1)
        videos[0].description = "Moby Grape, Omaha"
    db = db if db is not None else Database(":memory:")
    spotify = spotify if spotify is not None else _spotify()
    cfg_path = cfg_path or _write_cfg(tmp_path)
    patches = [
        patch("fme.cli.fetch_collection", return_value=videos),
        patch("fme.cli.Database", return_value=db),
        patch("fme.cli.SpotifyClient"),
        patch("fme.cli.extract", side_effect=extract_fn or (lambda **kw: _song_result())),
        patch("fme.cli.find_match", **(
            {"side_effect": match} if isinstance(match, list) else {"return_value": match}
        )),
        patch("fme.cli.load_dotenv"),
        patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake", **(env or {})}),
    ]
    mocks = [p.start() for p in patches]
    try:
        mocks[2].from_auth.return_value = spotify
        result = CliRunner().invoke(main, ["sync", "--config", cfg_path, *args])
    finally:
        for p in patches:
            p.stop()
    return result, db, spotify


# --- 2a: playlist id from config -------------------------------------------

def test_sync_uses_configured_playlist_id_and_never_looks_up_by_name(tmp_path, monkeypatch):
    result, _, sp = _sync(tmp_path, monkeypatch)

    assert result.exit_code == 0, result.output
    sp.get_or_create_playlist.assert_not_called()
    sp.playlist_track_ids.assert_called_once_with("PL_CFG")


def test_sync_configured_playlist_404_raises_and_never_creates(tmp_path, monkeypatch):
    sp = _spotify()
    sp.playlist_track_ids.side_effect = _http_404()

    result, _, sp = _sync(tmp_path, monkeypatch, spotify=sp)

    assert result.exit_code != 0
    assert "PL_CFG" in result.output
    sp.get_or_create_playlist.assert_not_called()
    sp.add_tracks.assert_not_called()


def test_sync_without_playlist_id_falls_back_to_name_and_prints_id(tmp_path, monkeypatch):
    cfg = _write_cfg(tmp_path, playlist_id="")

    result, _, sp = _sync(tmp_path, monkeypatch, cfg_path=cfg)

    assert result.exit_code == 0, result.output
    sp.get_or_create_playlist.assert_called_once()
    assert "PL_BY_NAME" in result.output
    assert "playlist_id" in result.output


# --- 2b: record around every Spotify write ---------------------------------

def test_sync_saves_findings_before_adding_and_added_right_after(tmp_path, monkeypatch):
    order: list[str] = []
    db = Database(":memory:")
    orig_findings, orig_added = db.save_findings, db.save_added
    db.save_findings = lambda *a, **k: (order.append("findings"), orig_findings(*a, **k))[1]
    db.save_added = lambda *a, **k: (order.append("saved_added"), orig_added(*a, **k))[1]
    sp = _spotify()
    sp.add_tracks.side_effect = lambda *a, **k: order.append("add_tracks")

    result, _, _ = _sync(
        tmp_path, monkeypatch, db=db, spotify=sp,
        match=MatchResult(track_id="t1", score=0.97, candidate_name="Omaha", candidate_artist="Moby Grape"),
    )

    assert result.exit_code == 0, result.output
    assert order == ["findings", "add_tracks", "saved_added"]


def test_sync_records_added_even_if_later_step_crashes(tmp_path, monkeypatch):
    """The 0753de1 bug: a crash after add_tracks must not lose the record."""
    db = Database(":memory:")
    db.update_status = MagicMock(side_effect=RuntimeError("boom after add"))

    result, _, sp = _sync(
        tmp_path, monkeypatch, db=db,
        match=MatchResult(track_id="t1", score=0.97, candidate_name="Omaha", candidate_artist="Moby Grape"),
    )

    sp.add_tracks.assert_called_once()
    assert db._conn.execute("SELECT spotify_track_id FROM added").fetchall() == [("t1",)]
    assert db._conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 1


def test_sync_error_video_appears_in_report_errors_section(tmp_path, monkeypatch):
    def boom(**kw):
        raise RuntimeError("simulated crash")

    result, _, _ = _sync(tmp_path, monkeypatch, extract_fn=boom)

    assert result.exit_code == 0, result.output
    reports = list((tmp_path / "reports").glob("*.md"))
    assert len(reports) == 1
    text = reports[0].read_text()
    assert "## Errors" in text
    assert "simulated crash" in text


def test_sync_retry_does_not_duplicate_findings(tmp_path, monkeypatch):
    db = Database(":memory:")
    real_update = db.update_status
    db.update_status = MagicMock(side_effect=RuntimeError("crash after findings saved"))
    _sync(tmp_path, monkeypatch, db=db)  # leaves the video pending, findings stored
    db.update_status = real_update
    _sync(tmp_path, monkeypatch, db=db)  # retry processes it again

    assert db._conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 1


# --- 2e / 2f: evidence cache -----------------------------------------------

def _evidence_run(tmp_path, monkeypatch, *, cached, args=()):
    db = Database(":memory:")
    videos = _make_videos(1)
    db.mark_seen(videos[0])
    if cached is not None:
        db.save_evidence(videos[0].id, cached)
    fresh = Evidence(transcript="fresh", provider="agy")
    with patch("fme.cli.AgyProvider") as MockProv:
        MockProv.return_value.gather.return_value = fresh
        result, db, _ = _sync(tmp_path, monkeypatch, db=db, videos=videos, args=args)
    return result, db, MockProv.return_value.gather


def test_dry_run_writes_evidence_cache(tmp_path, monkeypatch):
    result, db, gather = _evidence_run(tmp_path, monkeypatch, cached=None, args=["--dry-run"])

    assert result.exit_code == 0, result.output
    gather.assert_called_once()
    assert db.get_evidence("vid000").transcript == "fresh"


def test_dry_run_reads_evidence_cache(tmp_path, monkeypatch):
    cached = Evidence(transcript="cached", provider="agy")

    result, _, gather = _evidence_run(tmp_path, monkeypatch, cached=cached, args=["--dry-run"])

    assert result.exit_code == 0, result.output
    gather.assert_not_called()


def test_cached_evidence_with_errors_is_refetched(tmp_path, monkeypatch):
    cached = Evidence(transcript="", provider="agy", errors=["agy timed out"])

    result, db, gather = _evidence_run(tmp_path, monkeypatch, cached=cached, args=["--dry-run"])

    gather.assert_called_once()
    assert db.get_evidence("vid000").errors == []


# ---------------------------------------------------------------------------
# Step 3: per-track provenance
# ---------------------------------------------------------------------------

def _m(track_id: str, name: str = "Omaha", artist: str = "Moby Grape", score: float = 0.97) -> MatchResult:
    return MatchResult(track_id=track_id, score=score, candidate_name=name, candidate_artist=artist)


def _report_text(tmp_path) -> str:
    reports = list((tmp_path / "reports").glob("*.md"))
    assert len(reports) == 1
    return reports[0].read_text()


def _two_song_extract(**kw) -> ExtractionResult:
    def it(title, quote):
        return ExtractionItem(kind="song", artist="A", title=title, confidence=0.9,
                              evidence=[_Ev(source="caption", quote=quote)])
    return ExtractionResult(video_type="song_list",
                            items=[it("One", "first song one"), it("Two", "second song two")])


def test_sync_each_track_reports_its_own_evidence_quote(tmp_path, monkeypatch):
    videos = _make_videos(1)
    videos[0].description = "first song one / second song two"

    result, _, _ = _sync(
        tmp_path, monkeypatch, videos=videos,
        extract_fn=lambda **kw: _two_song_extract(),
        match=[_m("t1", "One", "A"), _m("t2", "Two", "A")],
    )

    assert result.exit_code == 0, result.output
    text = _report_text(tmp_path)
    one = text[text.index('- "One" by'):text.index('- "Two" by')]
    two = text[text.index('- "Two" by'):]
    assert '"first song one"' in one and '"second song two"' not in one
    assert '"second song two"' in two and '"first song one"' not in two


def test_sync_unverified_quote_goes_to_review_and_is_not_added(tmp_path, monkeypatch):
    videos = _make_videos(1)
    videos[0].description = "nothing relevant"
    extract_result = ExtractionResult(video_type="song_feature", items=[ExtractionItem(
        kind="song", artist="Moby Grape", title="Omaha", confidence=0.9,
        evidence=[_Ev(source="transcript", quote="Moby Grape, Omaha")],
    )])

    result, db, sp = _sync(
        tmp_path, monkeypatch, videos=videos, extract_fn=lambda **kw: extract_result, match=_m("t1"),
    )

    assert result.exit_code == 0, result.output
    sp.add_tracks.assert_not_called()
    assert db._conn.execute("SELECT COUNT(*) FROM added").fetchone()[0] == 0
    text = _report_text(tmp_path)
    assert "quote_not_in_evidence" in text
    assert "✗ quote not found" in text


def test_sync_already_in_playlist_is_recorded_and_reported(tmp_path, monkeypatch):
    sp = _spotify()
    sp.playlist_track_ids.return_value = {"t1"}

    result, db, sp = _sync(tmp_path, monkeypatch, spotify=sp, match=_m("t1"))

    assert result.exit_code == 0, result.output
    sp.add_tracks.assert_not_called()
    assert db._conn.execute("SELECT spotify_track_id FROM added").fetchall() == [("t1",)]
    text = _report_text(tmp_path)
    assert "(already in playlist)" in text
    assert "✓ quote found" in text


def test_sync_same_track_twice_in_one_video_is_not_flagged_already_in_playlist(tmp_path, monkeypatch):
    videos = _make_videos(1)
    videos[0].description = "first song one / second song two"

    result, _, sp = _sync(
        tmp_path, monkeypatch, videos=videos,
        extract_fn=lambda **kw: _two_song_extract(),
        match=[_m("t1"), _m("t1")],
    )

    assert result.exit_code == 0, result.output
    assert sp.add_tracks.call_args.args[1] == ["t1"]
    assert "(already in playlist)" not in _report_text(tmp_path)


def test_sync_report_lists_playlist_tracks_with_no_source(tmp_path, monkeypatch):
    sp = _spotify()
    sp.playlist_tracks.return_value = {"t1": "Omaha – Moby Grape", "t9": "Good Ol' Days – Hayley Williams"}

    result, _, _ = _sync(tmp_path, monkeypatch, spotify=sp, match=_m("t1"))

    assert result.exit_code == 0, result.output
    text = _report_text(tmp_path)
    assert "## In playlist, no source" in text
    assert "Good Ol' Days – Hayley Williams" in text
    after = text.split("## In playlist, no source")[1]
    assert "Omaha – Moby Grape" not in after


def test_sync_writes_report_for_unaccounted_tracks_even_with_no_new_videos(tmp_path, monkeypatch):
    sp = _spotify()
    sp.playlist_tracks.return_value = {"t9": "Mystery – Someone"}

    result, _, _ = _sync(tmp_path, monkeypatch, spotify=sp, videos=[])

    assert result.exit_code == 0, result.output
    assert "Mystery – Someone" in _report_text(tmp_path)


def test_sync_dry_run_does_not_read_playlist_names(tmp_path, monkeypatch):
    result, _, sp = _sync(tmp_path, monkeypatch, args=["--dry-run"])

    assert result.exit_code == 0, result.output
    sp.playlist_tracks.assert_not_called()


# ---------------------------------------------------------------------------
# Step 4: evidence failures
# ---------------------------------------------------------------------------

def _bad(msg: str = "agy exited 1: quota exhausted") -> Evidence:
    return Evidence(provider="agy", errors=[msg])


def _good() -> Evidence:
    return Evidence(provider="agy", transcript="Moby Grape, Omaha")


def _evidence_sequence(tmp_path, monkeypatch, evidences, *, n_videos=None, args=(), db=None):
    """Run sync where each gather() call returns the next Evidence in `evidences`."""
    videos = _make_videos(n_videos or len(evidences))
    for v in videos:
        v.description = "Moby Grape, Omaha"
    extract_fn = MagicMock(side_effect=lambda **kw: _song_result())
    db = db if db is not None else Database(":memory:")
    with patch("fme.cli.AgyProvider") as MockProv:
        MockProv.return_value.gather.side_effect = list(evidences)
        result, db, sp = _sync(
            tmp_path, monkeypatch, videos=videos, db=db, args=args, extract_fn=extract_fn,
        )
    return result, db, sp, extract_fn, MockProv.return_value.gather


def test_evidence_failure_marks_video_error_and_skips_extraction(tmp_path, monkeypatch):
    result, db, sp, extract_fn, _ = _evidence_sequence(tmp_path, monkeypatch, [_bad()])

    assert result.exit_code == 0, result.output
    extract_fn.assert_not_called()
    sp.add_tracks.assert_not_called()
    status, error = db._conn.execute("SELECT status, error FROM videos").fetchone()
    assert status == "error" and "quota exhausted" in error
    assert db.get_evidence("vid000") is None  # failures are not cached
    text = _report_text(tmp_path)
    assert "## Errors" in text and "quota exhausted" in text


def test_video_with_failed_evidence_is_retried_on_next_run(tmp_path, monkeypatch):
    db = Database(":memory:")
    _evidence_sequence(tmp_path, monkeypatch, [_bad()], db=db)

    result, db, _, extract_fn, _ = _evidence_sequence(tmp_path, monkeypatch, [_good()], db=db)

    assert result.exit_code == 0, result.output
    extract_fn.assert_called_once()
    assert db._conn.execute("SELECT status FROM videos").fetchone()[0] != "error"


def test_three_evidence_failures_in_a_row_stop_the_run(tmp_path, monkeypatch):
    result, db, _, extract_fn, gather = _evidence_sequence(
        tmp_path, monkeypatch, [_bad(), _bad(), _bad()], n_videos=5,
    )

    assert result.exit_code != 0
    assert "3" in result.output and "quota" in result.output.lower()
    assert gather.call_count == 3
    extract_fn.assert_not_called()
    rows = dict(db._conn.execute("SELECT id, status FROM videos").fetchall())
    assert rows == {"vid000": "error", "vid001": "error", "vid002": "error"}  # vid003/4 untouched
    assert "## Errors" in _report_text(tmp_path)  # what happened so far is still reported


def test_a_successful_video_resets_the_failure_count(tmp_path, monkeypatch):
    seq = [_bad(), _bad(), _good(), _bad(), _bad()]

    result, _, _, _, gather = _evidence_sequence(tmp_path, monkeypatch, seq)

    assert result.exit_code == 0, result.output
    assert gather.call_count == 5


def test_dry_run_also_stops_after_three_evidence_failures(tmp_path, monkeypatch):
    result, db, _, _, gather = _evidence_sequence(
        tmp_path, monkeypatch, [_bad(), _bad(), _bad()], n_videos=5, args=["--dry-run"],
    )

    assert result.exit_code != 0
    assert gather.call_count == 3
    assert db._conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0] == 0


def test_unknown_evidence_provider_is_an_error(tmp_path, monkeypatch):
    cfg = _write_cfg(tmp_path, provider="groq")

    result, _, _ = _sync(tmp_path, monkeypatch, cfg_path=cfg)

    assert result.exit_code != 0
    assert "groq" in result.output


def test_provider_off_extracts_from_caption_without_running_agy(tmp_path, monkeypatch, _fake_evidence_provider):
    cfg = _write_cfg(tmp_path, provider="off")

    result, _, _ = _sync(tmp_path, monkeypatch, cfg_path=cfg)

    assert result.exit_code == 0, result.output
    _fake_evidence_provider.assert_not_called()


# ---------------------------------------------------------------------------
# Photo slideshows (no video stream)
# ---------------------------------------------------------------------------

_SLIDESHOW_LABEL = "no video (photo slideshow) — caption/TikTok audio only"


def _slideshow_run(tmp_path, monkeypatch, *, db=None, download_error=None):
    from fme.evidence import NoVideoStreamError

    db = db if db is not None else Database(":memory:")
    err = download_error or NoVideoStreamError("no video stream")
    with patch("fme.cli.AgyProvider") as MockProv, \
         patch("fme.cli.download_video", side_effect=err) as mock_dl:
        result, db, sp = _sync(tmp_path, monkeypatch, db=db, match=_m("t1"))
    return result, db, sp, MockProv.return_value.gather, mock_dl


def test_slideshow_extracts_from_caption_and_caches_empty_evidence(tmp_path, monkeypatch):
    result, db, sp, gather, _ = _slideshow_run(tmp_path, monkeypatch)

    assert result.exit_code == 0, result.output
    gather.assert_not_called()
    sp.add_tracks.assert_called_once()  # extracted from the caption and added
    assert db._conn.execute("SELECT status FROM videos").fetchone()[0] == "done"
    ev = db.get_evidence("vid000")
    assert ev is not None and ev.errors == [] and ev.transcript == "" and ev.onscreen == ""
    assert _SLIDESHOW_LABEL in _report_text(tmp_path)


def test_slideshow_is_not_downloaded_again_and_keeps_its_label(tmp_path, monkeypatch):
    db = Database(":memory:")
    _slideshow_run(tmp_path, monkeypatch, db=db)
    db.reset_video("vid000")  # force a reprocess; the evidence cache stays

    result, _, _, _, mock_dl = _slideshow_run(tmp_path, monkeypatch, db=db)

    assert result.exit_code == 0, result.output
    mock_dl.assert_not_called()
    assert any(_SLIDESHOW_LABEL in p.read_text() for p in (tmp_path / "reports").glob("*.md"))


def test_other_download_failure_still_marks_video_error_and_skips_extraction(tmp_path, monkeypatch):
    extract_fn = MagicMock(side_effect=lambda **kw: _song_result())
    with patch("fme.cli.download_video", side_effect=RuntimeError("HTTP Error 503")):
        result, db, sp = _sync(tmp_path, monkeypatch, extract_fn=extract_fn)

    assert result.exit_code == 0, result.output
    extract_fn.assert_not_called()
    status, error = db._conn.execute("SELECT status, error FROM videos").fetchone()
    assert status == "error" and "503" in error
    assert db.get_evidence("vid000") is None


def test_dry_run_persists_items_and_real_sync_reuses_evidence(tmp_path, monkeypatch):
    result, db, sp = _sync(tmp_path, monkeypatch, args=["--dry-run"])
    assert result.exit_code == 0, result.output
    assert sp.mock_calls == []
    assert db._conn.execute("SELECT artist, title, confidence FROM dry_run_findings").fetchall() == [
        ("Moby Grape", "Omaha", 0.9),
    ]
    assert db._conn.execute("SELECT video_id, url, status FROM dry_run_videos").fetchall() == [
        ("vid000", _make_videos(1)[0].url, "extracted"),
    ]
    assert db.unseen_videos(["vid000"]) == ["vid000"]
    assert db._conn.execute("SELECT COUNT(*) FROM findings").fetchone() == (0,)
    assert db._conn.execute("SELECT COUNT(*) FROM added").fetchone() == (0,)
    assert db.get_evidence("vid000") is not None
    with patch("fme.cli.download_video") as download:
        result, db, sp = _sync(tmp_path, monkeypatch, db=db, match=_m("t1"))
    assert result.exit_code == 0, result.output
    download.assert_not_called()
    sp.add_tracks.assert_called_once()
    assert db._conn.execute("SELECT status FROM videos").fetchone() == ("done",)
    assert db._conn.execute("SELECT COUNT(*) FROM dry_run_findings").fetchone() == (1,)


def test_dry_run_records_empty_and_extraction_error_and_continues(tmp_path, monkeypatch):
    extract_fn = MagicMock(side_effect=[
        ExtractionResult(video_type="not_music_rec"),
        RuntimeError("extraction timed out"),
        _song_result(),
    ])
    result, db, sp = _sync(tmp_path, monkeypatch, args=["--dry-run"],
                           videos=_make_videos(3), extract_fn=extract_fn)
    assert result.exit_code == 0, result.output
    assert sp.mock_calls == []
    rows = db._conn.execute(
        "SELECT video_id, url, status, video_type, error FROM dry_run_videos ORDER BY video_id"
    ).fetchall()
    assert rows == [
        ("vid000", _make_videos(3)[0].url, "empty", "not_music_rec", None),
        ("vid001", _make_videos(3)[1].url, "error", None, "extraction timed out"),
        ("vid002", _make_videos(3)[2].url, "extracted", "song_feature", None),
    ]
    assert db.unseen_videos([v.id for v in _make_videos(3)]) == [v.id for v in _make_videos(3)]
    assert db._conn.execute("SELECT COUNT(*) FROM dry_run_findings").fetchone() == (1,)


def test_dry_run_evidence_errors_are_saved_before_abort(tmp_path, monkeypatch):
    result, db, sp, extract_fn, _ = _evidence_sequence(
        tmp_path, monkeypatch, [_bad(), _bad(), _bad()], n_videos=5, args=["--dry-run"],
    )
    assert result.exit_code != 0
    assert sp.mock_calls == []
    extract_fn.assert_not_called()
    rows = db._conn.execute("SELECT url, status, error FROM dry_run_videos").fetchall()
    assert len(rows) == 3
    assert all(url and status == "error" and "quota exhausted" in error for url, status, error in rows)
    assert db._conn.execute("SELECT status, finished_at FROM dry_run_runs").fetchone()[0] == "aborted"
    assert db.unseen_videos([v.id for v in _make_videos(5)]) == [v.id for v in _make_videos(5)]


def test_dry_run_redo_preserves_completed_video_and_findings(tmp_path, monkeypatch):
    db = Database(":memory:")
    video = _make_videos(1)[0]
    db.mark_seen(video)
    db.save_findings(video.id, _song_result(title="Real title").items)
    db.update_status(video.id, "done")
    result, db, sp = _sync(tmp_path, monkeypatch, db=db, args=["--dry-run", "--redo", video.id])
    assert result.exit_code == 0, result.output
    assert sp.mock_calls == []
    assert db._conn.execute("SELECT status FROM videos").fetchone() == ("done",)
    assert db._conn.execute("SELECT title FROM findings").fetchone() == ("Real title",)
    assert db._conn.execute("SELECT title FROM dry_run_findings").fetchone() == ("Omaha",)


def test_real_sync_redo_still_resets_video(tmp_path, monkeypatch):
    db = Database(":memory:")
    video = _make_videos(1)[0]
    db.mark_seen(video)
    db.update_status(video.id, "done")
    result, db, _ = _sync(tmp_path, monkeypatch, db=db, args=["--redo", video.id])
    assert result.exit_code == 0, result.output
    assert db._conn.execute("SELECT title FROM findings").fetchone() == ("Omaha",)
    assert db._conn.execute("SELECT COUNT(*) FROM dry_run_runs").fetchone() == (0,)


def test_legacy_done_video_without_evidence_is_explained_and_can_be_audited(tmp_path, monkeypatch):
    """Old completion state must not hide why a video is absent from an audit."""
    db = Database(":memory:")
    video = _make_videos(1)[0]
    db.mark_seen(video)
    db.update_status(video.id, "done")
    assert db.get_evidence(video.id) is None
    extract_fn = MagicMock(return_value=_song_result())

    result, _, sp = _sync(tmp_path, monkeypatch, db=db, args=["--dry-run"],
                           extract_fn=extract_fn)
    assert result.exit_code == 0, result.output
    assert "1 previously processed video(s) skipped" in result.output
    assert "--dry-run --redo VIDEO_ID" in result.output
    extract_fn.assert_not_called()
    assert sp.mock_calls == []

    result, _, sp = _sync(tmp_path, monkeypatch, db=db,
                           args=["--dry-run", "--redo", video.id], extract_fn=extract_fn)
    assert result.exit_code == 0, result.output
    assert "1 video(s) selected for dry-run redo" in result.output
    extract_fn.assert_called_once()
    assert sp.mock_calls == []
    assert db.get_evidence(video.id) is not None
    assert db._conn.execute(
        "SELECT f.title, v.url FROM dry_run_findings f "
        "JOIN dry_run_videos v USING (run_id, video_id)"
    ).fetchall() == [("Omaha", video.url)]
    assert db._conn.execute("SELECT status FROM videos").fetchone() == ("done",)
    assert db._conn.execute("SELECT COUNT(*) FROM findings").fetchone() == (0,)
    assert db._conn.execute("SELECT COUNT(*) FROM added").fetchone() == (0,)

    # Even after an explicit audit, normal sync selection still honors completion.
    assert db.unseen_videos([video.id]) == []
