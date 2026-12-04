"""Tests for report generation."""
from pathlib import Path
import tempfile

from fme.report import VideoReport, TrackAdded, TrackReview, write_report


def _make_added(title="The Rat", artist="The Walkmen", kind="song", source="voiceover", quote="the rat by the walkmen"):
    return TrackAdded(title=title, artist=artist, kind=kind, evidence_source=source, evidence_quote=quote)


def _make_review(title="Cosmia", artist="Joanna Newsom", kind="song", reason="no_match"):
    return TrackReview(title=title, artist=artist, kind=kind, reason=reason)


def test_write_report_creates_file():
    report = [VideoReport(video_id="vid001", url="https://t.tt/1", status="done", added=[_make_added()], review=[])]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "2026-12-04.md"
        write_report(report, path)
        assert path.exists()


def test_write_report_contains_date_header():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "2026-12-04.md"
        write_report([], path)
        content = path.read_text()
    assert "2026-12-04" in content


def test_write_report_lists_added_tracks():
    added = _make_added(title="The Rat", artist="The Walkmen")
    report = [VideoReport("v1", "https://t.tt/1", "done", added=[added], review=[])]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "report.md"
        write_report(report, path)
        content = path.read_text()
    assert "The Rat" in content
    assert "The Walkmen" in content


def test_write_report_shows_evidence_quote():
    added = _make_added(source="voiceover", quote="the rat by the walkmen is incredible")
    report = [VideoReport("v1", "https://t.tt/1", "done", added=[added], review=[])]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "report.md"
        write_report(report, path)
        content = path.read_text()
    assert "the rat by the walkmen is incredible" in content


def test_write_report_has_review_section():
    rev = _make_review(title="Cosmia", artist="Joanna Newsom")
    report = [VideoReport("v1", "https://t.tt/1", "review", added=[], review=[rev])]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "report.md"
        write_report(report, path)
        content = path.read_text()
    assert "Cosmia" in content
    assert "Joanna Newsom" in content
    assert "review" in content.lower()


def test_write_report_summary_counts():
    report = [
        VideoReport("v1", "https://t.tt/1", "done", added=[_make_added()], review=[]),
        VideoReport("v2", "https://t.tt/2", "review", added=[], review=[_make_review()]),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "report.md"
        write_report(report, path)
        content = path.read_text()
    # one track added, one in review
    assert "1 track" in content
    assert "1 video" in content or "1 video(s)" in content
