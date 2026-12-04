"""Resolve extracted items to concrete track queries according to config rules."""
from __future__ import annotations

from dataclasses import dataclass

from fme.extract import ExtractionResult

_MIN_CONFIDENCE = 0.4


@dataclass
class TrackQuery:
    title: str
    artist: str
    kind: str  # song | album | artist
    is_cover: bool = False
    original_artist: str | None = None


def resolve(result: ExtractionResult, config: dict) -> list[TrackQuery]:
    """Apply config rules to extraction output and return a list of TrackQuery objects."""
    rules = config.get("rules", {})
    not_music_rule = rules.get("not_music_rec", "skip")
    cover_rule = rules.get("cover", "original")

    if result.video_type == "not_music_rec":
        if not_music_rule == "skip":
            return []

    queries: list[TrackQuery] = []
    for item in result.items:
        if item.confidence < _MIN_CONFIDENCE:
            continue
        if not item.evidence:
            continue

        artist = item.artist
        title = item.title

        # Cover handling
        if item.is_cover and cover_rule == "original" and item.original_artist:
            artist = item.original_artist

        queries.append(
            TrackQuery(
                title=title,
                artist=artist,
                kind=item.kind,
                is_cover=item.is_cover,
                original_artist=item.original_artist,
            )
        )

    return queries
