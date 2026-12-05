"""Fuzzy matching of track queries against Spotify search results."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from rapidfuzz import fuzz

from fme.rules import TrackQuery

_NOISE = re.compile(
    r"\s*[\(\[].*?[\)\]]"           # parenthetical: (feat. X), [Live], (Demo)
    r"|\bfeat\.?\s+\S+"             # feat. Artist
    r"|\s+-\s+remastered\b.*"       # - Remastered 2011
    r"|\s+-\s+slowed\b.*"           # - slowed + reverb
    r"|\s+-\s+sped\s+up\b.*",       # - sped up
    re.IGNORECASE,
)
_PUNCT = re.compile(r"[^\w\s]")

# When artist is empty, title-only score must exceed this to avoid false positives.
_EMPTY_ARTIST_FLOOR = 0.92


@dataclass
class MatchResult:
    track_id: str
    score: float
    candidate_name: str
    candidate_artist: str


def normalize(s: str) -> str:
    s = _NOISE.sub(" ", s)
    s = _PUNCT.sub("", s)
    s = s.lower()
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def fuzzy_score(a: str, b: str) -> float:
    na, nb = normalize(a), normalize(b)
    return max(fuzz.token_set_ratio(na, nb), fuzz.partial_ratio(na, nb)) / 100.0


def find_match(
    client: object,
    query: TrackQuery,
    review_floor: float = 0.70,
) -> MatchResult | None:
    """Search Spotify and return the best-scoring MatchResult, or None.

    Returns None when:
    - query.for_review is True (CLI handles directly)
    - query.kind is 'album' or 'artist' (deferred to future milestone)
    - no results from Spotify
    - best score < effective review floor

    For empty query.artist, the floor is raised to _EMPTY_ARTIST_FLOOR (0.92)
    to avoid false positives from title-only searches.
    """
    if query.for_review or query.kind in ("album", "artist"):
        return None

    results = client.search_tracks(query.title, query.artist)
    if not results:
        return None

    effective_floor = max(review_floor, _EMPTY_ARTIST_FLOOR) if not query.artist else review_floor

    best: MatchResult | None = None

    for r in results:
        artists = r.get("artists", [])
        candidate_artist = artists[0] if artists else r.get("artist", "")
        title_score = fuzzy_score(r["name"], query.title)

        if not query.artist:
            combined = title_score
        else:
            artist_score = max(
                (fuzzy_score(a, query.artist) for a in artists),
                default=0.0,
            )
            combined = 0.6 * title_score + 0.4 * artist_score

        if best is None or combined > best.score:
            best = MatchResult(
                track_id=r["id"],
                score=combined,
                candidate_name=r["name"],
                candidate_artist=candidate_artist,
            )

    if best is None or best.score < effective_floor:
        return None

    return best
