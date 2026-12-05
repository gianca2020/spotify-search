"""Tests for the sync CLI command using Click's test runner and in-memory fakes."""
from unittest.mock import patch, MagicMock

import pytest
from click.testing import CliRunner

from fme.cli import main
from fme.tiktok import VideoMeta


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


def test_sync_redo_raises_usage_error():
    runner = CliRunner()
    result = runner.invoke(main, ["sync", "--redo", "vid001"])
    assert result.exit_code != 0
    assert "not implemented" in result.output.lower()
