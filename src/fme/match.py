"""Fuzzy matching of track queries against Spotify search results."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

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


@dataclass
class MatchedTrack:
    track_id: str
    name: str
    artist: str


@dataclass
class CollectionMatch:
    kind: str                        # "album" | "artist"
    entity_id: str
    entity_name: str
    entity_artist: str
    score: float
    tracks: list[MatchedTrack] = field(default_factory=list)


def normalize(s: str) -> str:
    s = _NOISE.sub(" ", s)
    s = _PUNCT.sub("", s)
    s = s.lower()
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def fuzzy_score(a: str, b: str) -> float:
    na, nb = normalize(a), normalize(b)
    return max(fuzz.token_set_ratio(na, nb), fuzz.partial_ratio(na, nb)) / 100.0


def name_score(a: str, b: str) -> float:
    """Strict entity-name scorer using fuzz.ratio only.

    Unlike fuzzy_score, this does NOT use partial_ratio, so "Beach" does not
    score 1.0 against "Beach House".
    """
    return fuzz.ratio(normalize(a), normalize(b)) / 100.0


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


def find_collection_match(
    client: object,
    query: TrackQuery,
    review_floor: float = 0.70,
    min_match_score: float = 0.85,
    market: str = "US",
) -> CollectionMatch | None:
    """Match an album or artist query and return tracks, or None.

    Returns None when:
    - query.for_review is True
    - query kind is not 'album' or 'artist'
    - name is empty
    - best candidate scores below review_floor

    Returns CollectionMatch with empty tracks when score is in
    [review_floor, min_match_score) — caller routes to review.
    """
    if query.for_review or query.kind not in ("album", "artist"):
        return None

    name = query.artist or query.title
    if not name:
        return None

    if query.kind == "artist":
        return _match_artist(client, query, name, review_floor, min_match_score, market)
    else:
        return _match_album(client, query, review_floor, min_match_score)


def _match_artist(
    client: object,
    query: TrackQuery,
    name: str,
    review_floor: float,
    min_match_score: float,
    market: str,
) -> CollectionMatch | None:
    candidates = client.search_artist(name)  # type: ignore[attr-defined]
    if not candidates:
        return None

    best_candidate = max(candidates, key=lambda c: name_score(c["name"], name))
    score = name_score(best_candidate["name"], name)

    if score < review_floor:
        return None

    cm = CollectionMatch(
        kind="artist",
        entity_id=best_candidate["id"],
        entity_name=best_candidate["name"],
        entity_artist="",
        score=score,
    )

    if score < min_match_score:
        return cm  # low confidence — no track calls

    n = query.n or 1
    tracks_raw = client.artist_top_tracks(best_candidate["id"], n=n, market=market)  # type: ignore[attr-defined]
    if not tracks_raw:
        tracks_raw = client.artist_tracks_via_search(best_candidate["id"], best_candidate["name"], n=n, market=market)  # type: ignore[attr-defined]

    cm.tracks = [
        MatchedTrack(
            track_id=t["id"],
            name=t.get("name", ""),
            artist=t.get("artists", [t.get("artist", "")])[0] if isinstance(t.get("artists", t.get("artist", "")), list) else t.get("artist", ""),
        )
        for t in tracks_raw
        if t.get("id")
    ]
    return cm


def _match_album(
    client: object,
    query: TrackQuery,
    review_floor: float,
    min_match_score: float,
) -> CollectionMatch | None:
    candidates = client.search_album(query.title, query.artist)  # type: ignore[attr-defined]
    if not candidates:
        return None

    effective_floor = max(review_floor, _EMPTY_ARTIST_FLOOR) if not query.artist else review_floor

    def _score(c: dict) -> float:
        title_s = name_score(c["name"], query.title)
        if not query.artist:
            return title_s
        artist_s = name_score(c.get("artist", ""), query.artist)
        return 0.6 * title_s + 0.4 * artist_s

    scored = [(c, _score(c)) for c in candidates]
    # Prefer album_type == "album" on ties
    scored.sort(key=lambda x: (x[1], x[0].get("album_type") == "album"), reverse=True)
    best_candidate, score = scored[0]

    if score < effective_floor:
        return None

    cm = CollectionMatch(
        kind="album",
        entity_id=best_candidate["id"],
        entity_name=best_candidate["name"],
        entity_artist=best_candidate.get("artist", ""),
        score=score,
    )

    if score < min_match_score:
        return cm  # low confidence — no track calls

    n = query.n
    tracks_raw = client.album_tracks(best_candidate["id"], n=n)  # type: ignore[attr-defined]
    cm.tracks = [
        MatchedTrack(
            track_id=t["id"],
            name=t.get("name", ""),
            artist=t.get("artists", [""])[0] if t.get("artists") else "",
        )
        for t in tracks_raw
        if t.get("id")
    ]
    return cm
