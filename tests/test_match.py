"""Unit tests for fuzzy matching — no Spotify calls."""
from fme.match import find_match, fuzzy_score, normalize
from fme.rules import TrackQuery
from unittest.mock import MagicMock


# ---------------------------------------------------------------------------
# normalize
# ---------------------------------------------------------------------------

def test_normalize_lowercases():
    assert normalize("Fade Into You") == "fade into you"

def test_normalize_removes_feat():
    # The whole parenthetical is stripped; "Artist" is not preserved
    assert normalize("Song Name (feat. Artist)") == "song name "

def test_normalize_removes_remastered():
    assert normalize("The Rat - Remastered") == "the rat "

def test_normalize_removes_punctuation():
    assert normalize("It's Alright, Ma") == "its alright ma"


# ---------------------------------------------------------------------------
# fuzzy_score
# ---------------------------------------------------------------------------

def test_fuzzy_score_exact():
    assert fuzzy_score("fade into you", "fade into you") == 1.0

def test_fuzzy_score_similar():
    score = fuzzy_score("fade into you", "fade into you remastered")
    assert 0.7 < score < 1.0

def test_fuzzy_score_different():
    score = fuzzy_score("fade into you", "smells like teen spirit")
    assert score < 0.5


# ---------------------------------------------------------------------------
# find_match — fake SpotifyClient
# ---------------------------------------------------------------------------

def _query(title="Fade Into You", artist="Mazzy Star", kind="song", is_cover=False, original_artist=None):
    return TrackQuery(title=title, artist=artist, kind=kind, is_cover=is_cover, original_artist=original_artist)


def _fake_client(search_results: list[dict]) -> MagicMock:
    client = MagicMock()
    client.search_track.return_value = search_results[0]["id"] if search_results else None
    return client


def test_find_match_returns_id_on_good_match():
    client = MagicMock()
    client.search_track.return_value = "track_abc"
    # fuzzy scoring is done internally using the query title/artist vs result
    # With a fake that just returns an ID, we bypass internal scoring — test the happy path
    result = find_match(client, _query(), min_score=0.0)
    assert result == "track_abc"


def test_find_match_returns_none_when_no_result():
    client = MagicMock()
    client.search_track.return_value = None
    result = find_match(client, _query(), min_score=0.85)
    assert result is None
