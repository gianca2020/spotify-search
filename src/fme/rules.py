"""Resolve extracted items to concrete track queries according to config rules."""
from __future__ import annotations

from dataclasses import dataclass, field

from fme.extract import EvidenceItem, ExtractionResult

_MIN_CONFIDENCE = 0.4


@dataclass
class TrackQuery:
    title: str
    artist: str
    kind: str  # song | album | artist
    is_cover: bool = False
    original_artist: str | None = None
    n: int | None = None          # top-N tracks for album/artist queries
    for_review: bool = False      # skip matching; send directly to review report
    evidence: list[EvidenceItem] = field(default_factory=list)  # quotes behind this item


def resolve(result: ExtractionResult, config: dict) -> list[TrackQuery]:
    """Apply config rules to extraction output and return a list of TrackQuery objects."""
    rules = config.get("rules", {})
    not_music_rule = rules.get("not_music_rec", "skip")
    cover_rule = rules.get("cover", "original")
    album_rule = rules.get("album", "skip")
    album_n: int = rules.get("album_n", 2)
    artist_rule = rules.get("artist", "skip")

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

        if item.kind == "album":
            if album_rule == "skip":
                continue
            n = album_n if album_rule == "top_n" else None
            queries.append(
                TrackQuery(
                    title=title,
                    artist=artist,
                    kind="album",
                    n=n,
                    for_review=(album_rule == "review"),
                    evidence=item.evidence,
                )
            )
            continue

        if item.kind == "artist":
            if artist_rule == "skip":
                continue
            queries.append(
                TrackQuery(
                    title=title,
                    artist=artist,
                    kind="artist",
                    n=1 if artist_rule == "top_track" else None,
                    for_review=(artist_rule == "review"),
                    evidence=item.evidence,
                )
            )
            continue

        # Cover handling for songs
        if item.is_cover and cover_rule == "original" and item.original_artist:
            artist = item.original_artist

        queries.append(
            TrackQuery(
                title=title,
                artist=artist,
                kind=item.kind,
                is_cover=item.is_cover,
                original_artist=item.original_artist,
                evidence=item.evidence,
            )
        )

    return queries
