"""Markdown report generation for fme sync runs."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

_SOURCE_LABELS = {
    "transcript": "voiceover",
    "onscreen": "on-screen",
    "caption": "caption",
    "track": "TikTok audio",
}
_CAPTION_MAX = 150


@dataclass
class EvidenceLine:
    source: str  # extraction source: transcript | onscreen | caption | track
    quote: str
    verified: bool = True


@dataclass
class TrackAdded:
    """A track accounted for by a video: newly added, or already in the playlist."""
    title: str
    artist: str
    kind: str
    evidence: list[EvidenceLine] = field(default_factory=list)
    via: str = ""
    spotify_name: str = ""
    spotify_artist: str = ""
    score: float = 0.0
    already_in_playlist: bool = False


@dataclass
class TrackReview:
    title: str
    artist: str
    kind: str
    reason: str  # "no_match" | "low_confidence" | "rule_review" | "no_tracks" | "quote_not_in_evidence"
    candidate_name: str = ""
    candidate_artist: str = ""
    evidence: list[EvidenceLine] = field(default_factory=list)


@dataclass
class VideoReport:
    video_id: str
    url: str
    status: str
    added: list[TrackAdded] = field(default_factory=list)
    review: list[TrackReview] = field(default_factory=list)
    error: str = ""
    caption: str = ""
    attached_track: str = ""
    note: str = ""  # e.g. "no video (photo slideshow) — caption/TikTok audio only"


def _video_header(v: VideoReport) -> list[str]:
    lines = [f"### {v.video_id} — {v.url}"]
    if v.caption:
        caption = " ".join(v.caption.split())
        if len(caption) > _CAPTION_MAX:
            caption = caption[:_CAPTION_MAX] + "…"
        lines.append(f"Caption: {caption}")
    if v.attached_track:
        lines.append(f"Attached track: {v.attached_track}")
    if v.note:
        lines.append(f"Evidence: {v.note}")
    lines.append("")
    return lines


def _evidence_lines(evidence: list[EvidenceLine]) -> list[str]:
    fallback = bool(evidence) and all(e.source == "track" for e in evidence)
    out = []
    for e in evidence:
        label = _SOURCE_LABELS.get(e.source, e.source)
        note = " (TikTok audio fallback, not named in video)" if fallback else ""
        mark = "✓ quote found" if e.verified else "✗ quote not found"
        out.append(f'  - {label}: "{e.quote}"{note}  {mark}')
    return out


def write_report(
    videos: list[VideoReport],
    path: Path,
    unaccounted: list[str] | None = None,
) -> None:
    """Write a Markdown report to path."""
    date = path.stem  # filename without extension, e.g. "2026-12-04"
    all_added = [t for v in videos for t in v.added]
    total_new = sum(1 for t in all_added if not t.already_in_playlist)
    total_existing = len(all_added) - total_new
    total_review = sum(1 for v in videos if v.review)

    lines: list[str] = [
        f"# fme sync — {date}",
        "",
        "## Summary",
        "",
        f"- {len(videos)} video(s) processed",
        f"- {total_new} track(s) added to playlist",
        f"- {total_existing} already in playlist",
        f"- {total_review} video(s) sent to review",
        "",
    ]

    added_videos = [v for v in videos if v.added]
    if added_videos:
        lines += ["## Added", ""]
        for v in added_videos:
            lines += _video_header(v)
            for t in v.added:
                head = f'- "{t.title}" by {t.artist}'
                if t.kind != "song":
                    head += f" (`{t.kind}`)"
                if t.spotify_name:
                    details = []
                    if t.score:
                        details.append(f"score {t.score:.2f}")
                    if t.via:
                        details.append(f"via {t.via}")
                    suffix = f" ({', '.join(details)})" if details else ""
                    head += f' → Spotify: "{t.spotify_name}" – {t.spotify_artist}{suffix}'
                if t.already_in_playlist:
                    head += " (already in playlist)"
                lines.append(head)
                lines += _evidence_lines(t.evidence)
            lines.append("")

    review_videos = [v for v in videos if v.review]
    if review_videos:
        lines += ["## Review", ""]
        for v in review_videos:
            lines += _video_header(v)
            for r in v.review:
                if r.reason == "quote_not_in_evidence":
                    base = f'- Not added, quote not found in evidence: "{r.title}" by {r.artist} ({r.reason})'
                else:
                    base = f'- Could not match: "{r.title}" by {r.artist} ({r.reason})'
                if r.candidate_name:
                    base += f' — nearest: "{r.candidate_name}" by {r.candidate_artist}'
                lines.append(base)
                lines += _evidence_lines(r.evidence)
            lines.append("")

    error_videos = [v for v in videos if v.error]
    if error_videos:
        lines += ["## Errors", ""]
        for v in error_videos:
            lines.append(f"### {v.video_id}")
            lines.append(f"  {v.error}")
            lines.append("")

    if unaccounted:
        lines += [
            "## In playlist, no source",
            "",
            "Tracks in the playlist that no processed video accounts for. Remove by hand if unwanted.",
            "",
        ]
        lines += [f"- {name}" for name in unaccounted]
        lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")
