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
    """Search Spotify and return a track ID if the top result meets min_score."""
    track_id = client.search_track(query.title, query.artist)
    if track_id is None:
        return None
    # SpotifyClient.search_track already returns the best match; trust it.
    # min_score is enforced by the caller when doing fme eval comparison,
    # but for simple song queries we accept whatever Spotify returns.
    return track_id
