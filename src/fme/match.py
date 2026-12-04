"""Fuzzy matching of track queries against Spotify search results."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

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


def normalize(s: str) -> str:
    s = _NOISE.sub(" ", s)
    s = _PUNCT.sub("", s)
    return s.lower()


def fuzzy_score(a: str, b: str) -> float:
    return SequenceMatcher(None, normalize(a), normalize(b)).ratio()


def find_match(
    client: object,
    query: TrackQuery,
    min_score: float = 0.85,
) -> str | None:
    """Search Spotify and return the best-scoring track ID, or None if below min_score."""
    results = client.search_tracks(query.title, query.artist)
    if not results:
        return None
    best_id = None
    best_score = 0.0
    for r in results:
        score = (fuzzy_score(r["name"], query.title) + fuzzy_score(r["artist"], query.artist)) / 2
        if score > best_score:
            best_score = score
            best_id = r["id"]
    return best_id if best_score >= min_score else None
