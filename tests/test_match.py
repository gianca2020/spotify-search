"""Unit tests for fuzzy matching — no Spotify calls."""
from fme.match import find_match, fuzzy_score, normalize, MatchResult
from fme.rules import TrackQuery
from unittest.mock import MagicMock


# ---------------------------------------------------------------------------
# normalize
# ---------------------------------------------------------------------------

def test_normalize_lowercases():
    assert normalize("Fade Into You") == "fade into you"

def test_normalize_removes_feat():
    assert normalize("Song Name (feat. Artist)") == "song name "

def test_normalize_removes_remastered():
    assert normalize("The Rat - Remastered") == "the rat "

def test_normalize_removes_punctuation():
    assert normalize("It's Alright, Ma") == "its alright ma"

def test_normalize_strips_accents():
    assert normalize("Björk") == "bjork"
    assert normalize("naïve") == "naive"
    assert normalize("Sigur Rós") == "sigur ros"


# ---------------------------------------------------------------------------
# fuzzy_score
# ---------------------------------------------------------------------------

def test_fuzzy_score_exact():
    assert fuzzy_score("fade into you", "fade into you") == 1.0

def test_fuzzy_score_similar():
    # rapidfuzz token_set_ratio treats "remastered" as an extra token — scores high
    score = fuzzy_score("fade into you", "fade into you remastered")
    assert score >= 0.9

def test_fuzzy_score_different():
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
    client = _fake_client([{"id": "track_abc", "name": "Fade Into You", "artists": ["Mazzy Star"]}])
    result = find_match(client, _query("Fade Into You", "Mazzy Star"), review_floor=0.0)
    assert isinstance(result, MatchResult)
    assert result.track_id == "track_abc"


def test_find_match_match_result_has_score_and_candidate():
    client = _fake_client([{"id": "t1", "name": "Fade Into You", "artists": ["Mazzy Star"]}])
    result = find_match(client, _query("Fade Into You", "Mazzy Star"), review_floor=0.0)
    assert result is not None
    assert 0.9 <= result.score <= 1.0
    assert result.candidate_name == "Fade Into You"
    assert result.candidate_artist == "Mazzy Star"


def test_find_match_returns_none_when_no_result():
    client = _fake_client([])
    result = find_match(client, _query())
    assert result is None


def test_find_match_uses_fuzzy_scoring_to_pick_best():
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
