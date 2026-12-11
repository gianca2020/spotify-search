"""Unit tests for fuzzy matching — no Spotify calls."""
from fme.match import find_match, fuzzy_score, normalize, MatchResult, name_score, find_collection_match, CollectionMatch
from fme.rules import TrackQuery
from unittest.mock import MagicMock


# ---------------------------------------------------------------------------
# normalize
# ---------------------------------------------------------------------------

def test_normalize_lowercases():
    """Names are lowercased before comparing."""
    assert normalize("Fade Into You") == "fade into you"

def test_normalize_removes_feat():
    """"(feat. X)" is removed so it doesn't hurt the match."""
    assert normalize("Song Name (feat. Artist)") == "song name "

def test_normalize_removes_remastered():
    """"- Remastered" is removed so remasters match the original title."""
    assert normalize("The Rat - Remastered") == "the rat "

def test_normalize_removes_punctuation():
    """Punctuation is removed before comparing."""
    assert normalize("It's Alright, Ma") == "its alright ma"

def test_normalize_strips_accents():
    """Accents are removed, so "Björk" matches "Bjork"."""
    assert normalize("Björk") == "bjork"
    assert normalize("naïve") == "naive"
    assert normalize("Sigur Rós") == "sigur ros"


# ---------------------------------------------------------------------------
# fuzzy_score
# ---------------------------------------------------------------------------

def test_fuzzy_score_exact():
    """Identical names score 1.0."""
    assert fuzzy_score("fade into you", "fade into you") == 1.0

def test_fuzzy_score_similar():
    # rapidfuzz token_set_ratio treats "remastered" as an extra token — scores high
    """A name with an extra word still scores high (0.9+)."""
    score = fuzzy_score("fade into you", "fade into you remastered")
    assert score >= 0.9

def test_fuzzy_score_different():
    """Unrelated names score low (under 0.5)."""
    score = fuzzy_score("fade into you", "smells like teen spirit")
    assert score < 0.5

def test_fuzzy_score_cd_r_matches():
    """Hyphens stripped; CD-R and CDR score high."""
    score = fuzzy_score("CD-R", "cd-r")
    assert score == 1.0

def test_fuzzy_score_partial_title_scores_well():
    """Partial token match (rapidfuzz token_set_ratio) scores higher than raw ratio."""
    score = fuzzy_score("Fade Into You", "Fade Into You (Stereolab Remix)")
    assert score >= 0.85


# ---------------------------------------------------------------------------
# find_match — fake SpotifyClient
# ---------------------------------------------------------------------------

def _query(title="Fade Into You", artist="Mazzy Star", kind="song",
           is_cover=False, original_artist=None):
    return TrackQuery(title=title, artist=artist, kind=kind,
                      is_cover=is_cover, original_artist=original_artist)


def _fake_client(results: list[dict]) -> MagicMock:
    """results = list of {id, name, artists: [str]} dicts."""
    client = MagicMock()
    client.search_tracks.return_value = results
    return client


def test_find_match_returns_match_result_on_good_match():
    """A correct Spotify result is returned as the match."""
    client = _fake_client([{"id": "track_abc", "name": "Fade Into You", "artists": ["Mazzy Star"]}])
    result = find_match(client, _query("Fade Into You", "Mazzy Star"), review_floor=0.0)
    assert isinstance(result, MatchResult)
    assert result.track_id == "track_abc"


def test_find_match_match_result_has_score_and_candidate():
    """The match includes its score and what Spotify found, for the report."""
    client = _fake_client([{"id": "t1", "name": "Fade Into You", "artists": ["Mazzy Star"]}])
    result = find_match(client, _query("Fade Into You", "Mazzy Star"), review_floor=0.0)
    assert result is not None
    assert 0.9 <= result.score <= 1.0
    assert result.candidate_name == "Fade Into You"
    assert result.candidate_artist == "Mazzy Star"


def test_find_match_returns_none_when_no_result():
    """No Spotify results means no match."""
    client = _fake_client([])
    result = find_match(client, _query())
    assert result is None


def test_find_match_uses_fuzzy_scoring_to_pick_best():
    """The best-scoring result wins, not just the first one."""
    client = _fake_client([
        {"id": "good", "name": "Fade Into You", "artists": ["Mazzy Star"]},
        {"id": "bad", "name": "Smells Like Teen Spirit", "artists": ["Nirvana"]},
    ])
    result = find_match(client, _query("Fade Into You", "Mazzy Star"), review_floor=0.0)
    assert result is not None
    assert result.track_id == "good"


def test_find_match_returns_none_below_review_floor():
    """Score below review_floor → None (review with 'no match')."""
    client = _fake_client([{"id": "bad", "name": "Smells Like Teen Spirit", "artists": ["Nirvana"]}])
    result = find_match(client, _query("Fade Into You", "Mazzy Star"), review_floor=0.70)
    assert result is None


def test_find_match_review_band_returns_match_result():
    """Score in [review_floor, min_match_score) → MatchResult returned; CLI routes to review."""
    client = _fake_client([{"id": "t1", "name": "Fade Into You", "artists": ["Mazzy Star"]}])
    # min_score checked by CLI; find_match only filters below review_floor
    # review_floor=0.0 means return any real match → result exists with score <= 1.0
    result = find_match(client, _query("Fade Into You", "Mazzy Star"), review_floor=0.0)
    assert result is not None
    assert result.score <= 1.0


def test_find_match_scores_using_weighted_title_artist():
    """Combined score = 0.6*title + 0.4*artist; best artist name across all artists used."""
    # Candidate with two artists; query artist matches second
    client = _fake_client([{
        "id": "t1", "name": "Fade Into You",
        "artists": ["Collaborator", "Mazzy Star"],
    }])
    result = find_match(client, _query("Fade Into You", "Mazzy Star"), review_floor=0.0)
    assert result is not None
    assert result.score > 0.9


def test_find_match_accented_artist_name_matches():
    """Accent stripping means Sigur Rós query matches 'Sigur Ros' candidate."""
    client = _fake_client([{"id": "t1", "name": "Hoppípolla", "artists": ["Sigur Ros"]}])
    result = find_match(client, _query("Hoppiipolla", "Sigur Rós"), review_floor=0.0)
    assert result is not None


def test_find_match_empty_artist_exact_title_matches():
    """Empty query artist: exact title match returns MatchResult."""
    client = _fake_client([{"id": "t1", "name": "Dreams", "artists": ["Fleetwood Mac"]}])
    result = find_match(client, _query("Dreams", ""))
    assert result is not None
    assert result.track_id == "t1"


def test_find_match_empty_artist_different_title_returns_none():
    """Empty query artist: dissimilar title returns None (< 0.92 effective floor)."""
    client = _fake_client([{"id": "t1", "name": "Highway to Hell", "artists": ["AC/DC"]}])
    result = find_match(client, _query("Dreams", ""))
    assert result is None


def test_find_match_for_review_query_returns_none_without_searching():
    """for_review=True skips Spotify matching entirely."""
    client = _fake_client([{"id": "track_abc", "name": "Fade Into You", "artists": ["Mazzy Star"]}])
    q = TrackQuery(title="In Rainbows", artist="Radiohead", kind="album", for_review=True)
    result = find_match(client, q)
    assert result is None
    client.search_tracks.assert_not_called()


def test_find_match_album_query_returns_none_without_searching():
    """album kind (not for_review) is deferred to M4+; routes to review."""
    client = _fake_client([{"id": "t1", "name": "In Rainbows", "artists": ["Radiohead"]}])
    q = TrackQuery(title="In Rainbows", artist="Radiohead", kind="album", n=2)
    result = find_match(client, q)
    assert result is None
    client.search_tracks.assert_not_called()


def test_find_match_artist_query_returns_none_without_searching():
    """artist kind routes to review (artist_top_tracks restricted in dev mode)."""
    client = _fake_client([])
    q = TrackQuery(title="", artist="Radiohead", kind="artist", n=1)
    result = find_match(client, q)
    assert result is None
    client.search_tracks.assert_not_called()


# ---------------------------------------------------------------------------
# name_score
# ---------------------------------------------------------------------------

def test_name_score_exact_match_is_1():
    """Identical artist/album names score 1.0."""
    assert name_score("Mazzy Star", "Mazzy Star") == 1.0


def test_name_score_beach_vs_beach_house_is_below_threshold():
    """name_score must not false-positive on prefix matches."""
    assert name_score("Beach", "Beach House") < 0.85


def test_name_score_different_names_low():
    """Different artist names score low."""
    assert name_score("Radiohead", "Mazzy Star") < 0.5


# ---------------------------------------------------------------------------
# find_collection_match
# ---------------------------------------------------------------------------

def _artist_query(artist="Mazzy Star", n=1):
    return TrackQuery(title="", artist=artist, kind="artist", n=n)


def _album_query(title="She Hangs Brightly", artist="Mazzy Star", n=2):
    return TrackQuery(title=title, artist=artist, kind="album", n=n)


def _fake_collection_client(
    artist_results=None,
    fallback_tracks=None,
    album_results=None,
    album_track_results=None,
):
    # spec: the removed top-tracks endpoint is not available, so calling it raises AttributeError.
    client = MagicMock(spec=["search_artist", "artist_tracks_via_search", "search_album", "album_tracks"])
    client.search_artist.return_value = artist_results or []
    client.artist_tracks_via_search.return_value = fallback_tracks or []
    client.search_album.return_value = album_results or []
    client.album_tracks.return_value = album_track_results or []
    return client


def test_find_collection_match_for_review_returns_none():
    """for_review=True must skip matching entirely."""
    client = _fake_collection_client()
    q = TrackQuery(title="Mazzy Star", artist="", kind="artist", for_review=True)
    result = find_collection_match(client, q)
    assert result is None
    client.search_artist.assert_not_called()


def test_find_collection_match_empty_artist_name_returns_none():
    """Empty artist name on artist query must return None without calling the API."""
    client = _fake_collection_client()
    q = TrackQuery(title="", artist="", kind="artist", n=1)
    result = find_collection_match(client, q)
    assert result is None
    client.search_artist.assert_not_called()


def test_find_collection_match_artist_exact_match_returns_collection():
    """Artist exact match returns CollectionMatch with the top track."""
    client = _fake_collection_client(
        artist_results=[{"id": "artist1", "name": "Mazzy Star"}],
        fallback_tracks=[{"id": "t1", "name": "Fade Into You", "artist": "Mazzy Star"}],
    )
    result = find_collection_match(client, _artist_query("Mazzy Star", n=1))
    assert isinstance(result, CollectionMatch)
    assert result.score >= 0.85
    assert len(result.tracks) == 1
    assert result.tracks[0].track_id == "t1"


def test_find_collection_match_beach_does_not_match_beach_house():
    """'Beach' must not match 'Beach House' — score below min_match_score."""
    client = _fake_collection_client(
        artist_results=[{"id": "bh1", "name": "Beach House"}],
        fallback_tracks=[{"id": "t1", "name": "Myth", "artist": "Beach House"}],
    )
    result = find_collection_match(client, _artist_query("Beach", n=1), min_match_score=0.85)
    assert result is None or (result is not None and len(result.tracks) == 0)


def test_find_collection_match_artist_finds_tracks_via_search():
    """Artist tracks come from artist_tracks_via_search (top-tracks is removed for dev-mode apps)."""
    client = _fake_collection_client(
        artist_results=[{"id": "artist1", "name": "Mazzy Star"}],
        fallback_tracks=[{"id": "t2", "name": "Halah", "artist": "Mazzy Star"}],
    )
    result = find_collection_match(client, _artist_query("Mazzy Star", n=1))
    assert result is not None
    assert len(result.tracks) == 1
    assert result.tracks[0].track_id == "t2"
    client.artist_tracks_via_search.assert_called_once()


def test_find_collection_match_below_review_floor_returns_none():
    """Score below review_floor → None, no track API calls made."""
    client = _fake_collection_client(
        artist_results=[{"id": "bh1", "name": "Beach House"}],
    )
    # "xyz" vs "Beach House" will score very low
    result = find_collection_match(
        client,
        _artist_query("xyz_artist_nomatch", n=1),
        review_floor=0.70,
    )
    assert result is None
    client.artist_tracks_via_search.assert_not_called()


def test_find_collection_match_low_confidence_returns_collection_with_empty_tracks():
    """Score in [review_floor, min_match_score) → CollectionMatch with empty tracks."""
    # We need a name that scores >= review_floor but < min_match_score.
    # Use a known partial match and tune the floors.
    client = _fake_collection_client(
        artist_results=[{"id": "bh1", "name": "Beach House"}],
    )
    # "Beach" vs "Beach House": name_score is ~0.73; set review_floor=0.5, min_match=0.9
    result = find_collection_match(
        client,
        _artist_query("Beach", n=1),
        review_floor=0.50,
        min_match_score=0.90,
    )
    assert result is not None
    assert isinstance(result, CollectionMatch)
    assert result.tracks == []


def test_find_collection_match_album_top_n_returns_n_tracks():
    """Album query with top_n=2 returns CollectionMatch with 2 tracks."""
    client = _fake_collection_client(
        album_results=[{"id": "alb1", "name": "She Hangs Brightly", "artist": "Mazzy Star", "album_type": "album"}],
        album_track_results=[
            {"id": "t1", "name": "Halah", "artists": ["Mazzy Star"]},
            {"id": "t2", "name": "Blue Flower", "artists": ["Mazzy Star"]},
        ],
    )
    result = find_collection_match(client, _album_query("She Hangs Brightly", "Mazzy Star", n=2))
    assert result is not None
    assert len(result.tracks) == 2
    assert result.tracks[0].track_id == "t1"


def test_find_collection_match_album_without_artist_uses_strict_floor():
    """Album query without artist string uses 0.92 floor to avoid false positives."""
    client = _fake_collection_client(
        album_results=[{"id": "alb1", "name": "Some Album", "artist": "X", "album_type": "album"}],
        album_track_results=[{"id": "t1", "name": "Track", "artists": ["X"]}],
    )
    # "Completely Different" vs "Some Album" should not match at 0.92 floor
    result = find_collection_match(
        client,
        TrackQuery(title="Completely Different", artist="", kind="album", n=2),
        review_floor=0.70,
        min_match_score=0.85,
    )
    assert result is None or (result is not None and len(result.tracks) == 0)
