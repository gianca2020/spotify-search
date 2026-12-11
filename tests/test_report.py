"""Tests for report generation."""
from pathlib import Path
import tempfile

from fme.report import EvidenceLine, VideoReport, TrackAdded, TrackReview, write_report


def _make_added(title="The Rat", artist="The Walkmen", kind="song", source="transcript", quote="the rat by the walkmen",
                verified=True, **kw):
    return TrackAdded(title=title, artist=artist, kind=kind,
                      evidence=[EvidenceLine(source=source, quote=quote, verified=verified)], **kw)


def _make_review(title="Cosmia", artist="Joanna Newsom", kind="song", reason="no_match"):
    return TrackReview(title=title, artist=artist, kind=kind, reason=reason)


def test_write_report_creates_file():
    """write_report creates the Markdown file."""
    report = [VideoReport(video_id="vid001", url="https://t.tt/1", status="done", added=[_make_added()], review=[])]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "2026-12-04.md"
        write_report(report, path)
        assert path.exists()


def test_write_report_contains_date_header():
    """The report's heading includes the run date."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "2026-12-04.md"
        write_report([], path)
        content = path.read_text()
    assert "2026-12-04" in content


def test_write_report_lists_added_tracks():
    """Added songs appear in the report with title and artist."""
    added = _make_added(title="The Rat", artist="The Walkmen")
    report = [VideoReport("v1", "https://t.tt/1", "done", added=[added], review=[])]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "report.md"
        write_report(report, path)
        content = path.read_text()
    assert "The Rat" in content
    assert "The Walkmen" in content


def test_write_report_shows_evidence_quote():
    """The quote behind each added song is shown, so you can audit it."""
    added = _make_added(source="transcript", quote="the rat by the walkmen is incredible")
    report = [VideoReport("v1", "https://t.tt/1", "done", added=[added], review=[])]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "report.md"
        write_report(report, path)
        content = path.read_text()
    assert "the rat by the walkmen is incredible" in content


def test_write_report_has_review_section():
    """Songs needing review get their own section."""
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
    """The summary counts tracks added and videos needing review."""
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


def _render(videos, **kw) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "2026-12-07.md"
        write_report(videos, path, **kw)
        return path.read_text()


def test_report_track_line_shows_spotify_match_and_verified_voiceover_quote():
    """Each song line shows what Spotify matched, the score, and the checked quote."""
    added = _make_added(title="Omaha", artist="Moby Grape", quote="Moby Grape, Omaha",
                        spotify_name="Omaha", spotify_artist="Moby Grape", score=0.97)
    text = _render([VideoReport("v1", "https://t.tt/1", "done", added=[added])])

    assert '- "Omaha" by Moby Grape → Spotify: "Omaha" – Moby Grape (score 0.97)' in text
    assert '  - voiceover: "Moby Grape, Omaha"  ✓ quote found' in text


def test_report_labels_every_source_plainly():
    """Sources use plain labels: voiceover, on-screen, caption, TikTok audio."""
    lines = [EvidenceLine("transcript", "a"), EvidenceLine("onscreen", "b"),
             EvidenceLine("caption", "c"), EvidenceLine("track", "d")]
    added = TrackAdded(title="T", artist="A", kind="song", evidence=lines)
    text = _render([VideoReport("v1", "u", "done", added=[added])])

    for label in ("voiceover:", "on-screen:", "caption:", "TikTok audio:"):
        assert label in text


def test_report_marks_unverified_quote():
    """A quote that wasn't found in the evidence is flagged with ✗."""
    added = _make_added(verified=False)
    text = _render([VideoReport("v1", "u", "done", added=[added])])

    assert "✗ quote not found" in text


def test_report_marks_tiktok_audio_fallback():
    """Songs taken only from TikTok's attached audio are labelled as a fallback."""
    added = TrackAdded(title="T", artist="A", kind="song",
                       evidence=[EvidenceLine("track", "T")])
    text = _render([VideoReport("v1", "u", "done", added=[added])])

    assert "(TikTok audio fallback, not named in video)" in text


def test_report_marks_already_in_playlist():
    """Songs that were already in the playlist are marked as such."""
    added = _make_added(already_in_playlist=True)
    text = _render([VideoReport("v1", "u", "done", added=[added])])

    assert "(already in playlist)" in text


def test_report_video_header_has_url_truncated_caption_and_attached_track():
    """Each video shows its link, a shortened caption (150 chars) and its attached track."""
    v = VideoReport("v1", "https://t.tt/1", "done", added=[_make_added()],
                    caption="x" * 400, attached_track="Omaha — Moby Grape")
    text = _render([v])

    assert "https://t.tt/1" in text
    assert "x" * 150 in text and "x" * 200 not in text
    assert "Omaha — Moby Grape" in text


def test_report_review_item_shows_evidence_and_reason():
    """Review items show why they're in review and the quote behind them."""
    rev = TrackReview(title="Cosmia", artist="Joanna Newsom", kind="song", reason="quote_not_in_evidence",
                      evidence=[EvidenceLine("onscreen", "cosmia", verified=False)])
    text = _render([VideoReport("v1", "u", "review", review=[rev])])

    assert "quote_not_in_evidence" in text
    assert 'on-screen: "cosmia"  ✗ quote not found' in text


def test_report_lists_playlist_tracks_with_no_source():
    """Playlist songs that no video explains are listed under "In playlist, no source"."""
    text = _render([], unaccounted=["Good Ol' Days – Hayley Williams"])

    assert "## In playlist, no source" in text
    assert "Good Ol' Days – Hayley Williams" in text


def test_report_omits_unaccounted_section_when_none():
    """The "no source" section is left out when there's nothing to list."""
    assert "no source" not in _render([], unaccounted=[])


def test_report_summary_separates_new_and_already_in_playlist():
    """The summary counts newly added and already-present songs separately."""
    added = [_make_added(), _make_added(title="Other", already_in_playlist=True)]
    text = _render([VideoReport("v1", "u", "done", added=added)])

    assert "1 track(s) added to playlist" in text
    assert "1 already in playlist" in text


def test_report_labels_photo_slideshow_videos():
    """Photo slideshows are labelled, since only caption and audio could be used."""
    v = VideoReport("v1", "https://t.tt/1", "done", added=[_make_added()],
                    note="no video (photo slideshow) — caption/TikTok audio only")

    text = _render([v])

    assert "no video (photo slideshow) — caption/TikTok audio only" in text
