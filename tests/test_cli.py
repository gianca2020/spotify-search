"""Tests for the sync CLI command using Click's test runner and in-memory fakes."""
from unittest.mock import patch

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

    with patch("fme.cli.fetch_collection", return_value=videos), \
         patch("fme.cli.Database") as MockDB:
        MockDB.return_value.unseen_videos.return_value = [v.id for v in videos]
        runner.invoke(main, ["sync"])

    assert MockDB.return_value.mark_seen.call_count == 2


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
