"""Tests for the sync CLI command using Click's test runner and in-memory fakes."""
import os
import tempfile
from unittest.mock import patch, MagicMock, call

import pytest
from click.testing import CliRunner

from fme.cli import main
from fme.db import Database
from fme.tiktok import VideoMeta
from fme.report import TrackAdded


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


def test_sync_dry_run_does_not_write_to_db():
    runner = CliRunner()
    videos = _make_videos(2)

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB:
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        runner.invoke(main, ["sync", "--dry-run"])

    MockDB.return_value.mark_seen.assert_not_called()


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


def test_sync_redo_calls_reset_video():
    """--redo resets the video status and processes it."""
    runner = CliRunner()
    videos = _make_videos(1)

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB:
        MockDB.return_value.unseen_videos.return_value = [videos[0].id]
        result = runner.invoke(main, ["sync", "--dry-run", "--redo", videos[0].id])

    assert result.exit_code == 0, result.output
    MockDB.return_value.reset_video.assert_called_once_with(videos[0].id)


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

    mock_spotify = MagicMock()
    mock_spotify.get_or_create_playlist.return_value = ("pl_id", False)
    mock_spotify.playlist_track_ids.return_value = set()
    mock_spotify.search_tracks.return_value = []

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB, \
         patch("fme.cli.SpotifyClient") as MockSpotify, \
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake", "GROQ_API_KEY": "fake"}):
        db_mock = MockDB.return_value
        db_mock.unseen_videos.return_value = [videos[0].id]
        # get_evidence returns something cached
        from fme.evidence import Evidence
        db_mock.get_evidence.return_value = Evidence(transcript="cached", provider="groq")
        MockSpotify.from_auth.return_value = mock_spotify

        with patch("fme.cli.download_video") as mock_dl, \
             patch("fme.cli.GroqProvider") as MockProvider:
            mock_dl.return_value = MagicMock()
            MockProvider.return_value.gather.return_value = Evidence(
                transcript="fresh", provider="groq"
            )
            result = runner.invoke(main, ["sync", "--dry-run", "--refetch"])

    # With --refetch and GROQ_API_KEY set, provider.gather should be called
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
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id", "GROQ_API_KEY": ""}):
        MockSpotify.from_auth.return_value = mock_spotify
        result = runner.invoke(main, ["sync"])

    assert result.exit_code == 0, result.output

    cur = db._conn.execute("SELECT id, status FROM videos ORDER BY id")
    rows = {r[0]: r[1] for r in cur.fetchall()}
    assert rows[videos[1].id] == "error", f"expected error, got {rows.get(videos[1].id)}"
    assert rows[videos[0].id] != "error"
    assert rows[videos[2].id] != "error"


def test_sync_uses_gemini_provider_when_configured():
    """When provider=gemini in config, GeminiVideoProvider is used instead of Groq."""
    runner = CliRunner()
    videos = _make_videos(1)

    mock_spotify = MagicMock()
    mock_spotify.get_or_create_playlist.return_value = ("pl_id", False)
    mock_spotify.playlist_track_ids.return_value = set()
    mock_spotify.search_tracks.return_value = []

    from fme.evidence import Evidence
    gemini_evidence = Evidence(transcript="gemini says hi", provider="gemini")

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB, \
         patch("fme.cli.SpotifyClient") as MockSpotify, \
         patch("fme.cli.GeminiVideoProvider") as MockGemini, \
         patch("fme.cli.GroqProvider") as MockGroq, \
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake", "GEMINI_API_KEY": "gkey",
                                    "GROQ_API_KEY": ""}):
        db_mock = MockDB.return_value
        db_mock.unseen_videos.return_value = [videos[0].id]
        db_mock.get_evidence.return_value = None
        MockSpotify.from_auth.return_value = mock_spotify
        MockGemini.return_value.gather.return_value = gemini_evidence

        with patch("fme.cli.download_video"), \
             patch("fme.cli._load_config") as mock_cfg:
            mock_cfg.return_value = {
                "tiktok": {"collection_url": "http://x"},
                "spotify": {"playlist_name": "test", "public": False},
                "evidence": {"provider": "gemini", "max_frames": 5},
                "llm": {"model": "sonnet", "timeout_s": 60},
                "review": {"min_match_score": 0.85, "review_floor": 0.70},
                "rules": {},
            }
            result = runner.invoke(main, ["sync", "--dry-run"])

    assert result.exit_code == 0, result.output
    MockGemini.assert_called_once()
    MockGroq.assert_not_called()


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
                   evidence_source="transcript", evidence_quote="halah")
    assert hasattr(t, "via")
    assert t.via == ""


def test_sync_album_query_adds_two_tracks():
    """Album query returning 2 tracks → add_tracks called with both IDs."""
    from fme.extract import ExtractionResult, ExtractionItem, EvidenceItem
    from fme.match import CollectionMatch, MatchedTrack

    videos = _make_videos(1)
    extract_result = ExtractionResult(
        video_type="album_rec",
        items=[ExtractionItem(
            kind="album",
            title="She Hangs Brightly",
            artist="Mazzy Star",
            confidence=0.9,
            evidence=[EvidenceItem(source="transcript", quote="she hangs brightly")],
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
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id", "GROQ_API_KEY": "", "GEMINI_API_KEY": ""}):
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
    extract_result = ExtractionResult(
        video_type="artist_rec",
        items=[ExtractionItem(
            kind="artist",
            title="",
            artist="Beach House",
            confidence=0.9,
            evidence=[EvidenceItem(source="transcript", quote="beach house")],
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
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id", "GROQ_API_KEY": "", "GEMINI_API_KEY": ""}):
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
    extract_result = ExtractionResult(
        video_type="artist_rec",
        items=[ExtractionItem(
            kind="artist",
            title="",
            artist="Mazzy Star",
            confidence=0.9,
            evidence=[EvidenceItem(source="transcript", quote="mazzy star")],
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
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id", "GROQ_API_KEY": "", "GEMINI_API_KEY": ""}):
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
    extract_result = ExtractionResult(
        video_type="artist_rec",
        items=[ExtractionItem(
            kind="artist",
            title="",
            artist="Unknown Band",
            confidence=0.9,
            evidence=[EvidenceItem(source="transcript", quote="unknown band")],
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
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id", "GROQ_API_KEY": "", "GEMINI_API_KEY": ""}):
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
    extract_result = ExtractionResult(
        video_type="album_rec",
        items=[ExtractionItem(
            kind="album",
            title="She Hangs Brightly",
            artist="Mazzy Star",
            confidence=0.9,
            evidence=[EvidenceItem(source="transcript", quote="she hangs brightly")],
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
         patch.dict("os.environ", {"SPOTIFY_CLIENT_ID": "fake_id", "GROQ_API_KEY": "", "GEMINI_API_KEY": ""}):
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        MockSpotify.from_auth.return_value = mock_spotify
        result = runner.invoke(main, ["sync"])

    assert result.exit_code == 0, result.output
    mock_spotify.add_tracks.assert_not_called()
