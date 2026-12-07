"""Markdown report generation for fme sync runs."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class TrackAdded:
    title: str
    artist: str
    kind: str
    evidence_source: str
    evidence_quote: str
    via: str = ""


@dataclass
class TrackReview:
    title: str
    artist: str
    kind: str
    reason: str  # "no_match" | "low_confidence" | "rule_review"
    candidate_name: str = ""
    candidate_artist: str = ""


@dataclass
class VideoReport:
    video_id: str
    url: str
    status: str
    added: list[TrackAdded] = field(default_factory=list)
    review: list[TrackReview] = field(default_factory=list)
    error: str = ""


def write_report(videos: list[VideoReport], path: Path) -> None:
    """Write a Markdown report to path."""
    date = path.stem  # filename without extension, e.g. "2026-12-04"
    total_added = sum(len(v.added) for v in videos)
    total_review = sum(1 for v in videos if v.review)

    lines: list[str] = [
        f"# fme sync — {date}",
        "",
        "## Summary",
        "",
        f"- {len(videos)} video(s) processed",
        f"- {total_added} track(s) added to playlist",
        f"- {total_review} video(s) sent to review",
        "",
    ]

    added_videos = [v for v in videos if v.added]
    if added_videos:
        lines += ["## Added", ""]
        for v in added_videos:
            lines.append(f"### {v.video_id} — {v.url}")
            for t in v.added:
                lines.append(f'- "{t.title}" by {t.artist} (`{t.kind}`)')
                if t.via:
                    lines.append(f'  - via {t.via}')
                if t.evidence_quote:
                    lines.append(f'  - {t.evidence_source}: "{t.evidence_quote}"')
            lines.append("")

    review_videos = [v for v in videos if v.review]
    if review_videos:
        lines += ["## Review", ""]
        for v in review_videos:
            lines.append(f"### {v.video_id} — {v.url}")
            for r in v.review:
                # reason: no_match | low_confidence | rule_review | no_tracks
                base = f'- Could not match: "{r.title}" by {r.artist} ({r.reason})'
                if r.candidate_name:
                    base += f' — nearest: "{r.candidate_name}" by {r.candidate_artist}'
                lines.append(base)
            lines.append("")

    error_videos = [v for v in videos if v.error]
    if error_videos:
        lines += ["## Errors", ""]
        for v in error_videos:
            lines.append(f"### {v.video_id}")
            lines.append(f"  {v.error}")
            lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")
