"""Unit tests for SpotifyClient using an injected fake httpx.Client."""
from unittest.mock import MagicMock

import httpx
import pytest

from fme.spotify import SpotifyClient, SpotifyQuotaError


def _make_client(responses: list[httpx.Response]) -> SpotifyClient:
    """Return a SpotifyClient whose HTTP calls return the given responses in order."""
    mock_http = MagicMock(spec=httpx.Client)
    mock_http.get.side_effect = [r for r in responses if r.request.method == "GET"] or []
    mock_http.post.side_effect = [r for r in responses if r.request.method == "POST"] or []
    mock_http.__enter__ = lambda s: s
    mock_http.__exit__ = MagicMock(return_value=False)
    return SpotifyClient(client_id="test-id", access_token="fake-token", _http=mock_http)


def _resp(method: str, status: int, json: dict) -> httpx.Response:
    req = httpx.Request(method, "https://api.spotify.com")
    return httpx.Response(status, json=json, request=req)


# ---------------------------------------------------------------------------
# get_or_create_playlist
# ---------------------------------------------------------------------------

def test_get_or_create_playlist_finds_existing():
    """An existing playlist with the name is reused; no new one is created."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {
                    "items": [{"id": "pl123", "name": "fme test"}],
                    "next": None,
                })
            ],
            post_responses=[],
        ),
    )
    playlist_id, is_new = client.get_or_create_playlist("fme test", public=False)
    assert playlist_id == "pl123"
    assert is_new is False
    client._http.post.assert_not_called()


def test_get_or_create_playlist_creates_new():
    """If no playlist has the name, one is created and flagged as new."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {"items": [], "next": None}),
            ],
            post_responses=[
                _resp("POST", 201, {"id": "new_pl", "name": "fme test"}),
            ],
        ),
    )
    playlist_id, is_new = client.get_or_create_playlist("fme test", public=False)
    assert playlist_id == "new_pl"
    assert is_new is True
    client._http.post.assert_called_once()


# ---------------------------------------------------------------------------
# search_track
# ---------------------------------------------------------------------------

def test_search_track_found():
    """search_track returns the Spotify ID of the found song."""
    track = {"id": "track999", "name": "Fade Into You", "artists": [{"name": "Mazzy Star"}]}
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {"tracks": {"items": [track]}}),  # tier 1
                _resp("GET", 200, {"tracks": {"items": []}}),        # tier 2
            ],
            post_responses=[],
        ),
    )
    result = client.search_track("Fade Into You", "Mazzy Star")
    assert result == "track999"


def test_search_track_not_found():
    """search_track returns None when Spotify finds nothing."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {"tracks": {"items": []}}),  # tier 1
                _resp("GET", 200, {"tracks": {"items": []}}),  # tier 2
            ],
            post_responses=[],
        ),
    )
    result = client.search_track("Ghost Song", "No One")
    assert result is None


# ---------------------------------------------------------------------------
# add_tracks
# ---------------------------------------------------------------------------

def test_add_tracks_calls_post():
    """Adding tracks sends one request with the track URIs."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[],
            post_responses=[
                _resp("POST", 201, {"snapshot_id": "snap1"}),
            ],
        ),
    )
    client.add_tracks("pl123", ["spotify:track:abc", "spotify:track:def"])
    client._http.post.assert_called_once()
    call_kwargs = client._http.post.call_args
    body = call_kwargs.kwargs.get("json") or call_kwargs.args[1] if len(call_kwargs.args) > 1 else call_kwargs.kwargs.get("json")
    assert "uris" in body


# ---------------------------------------------------------------------------
# playlist_track_ids — pagination
# ---------------------------------------------------------------------------

def test_playlist_track_ids_paginated():
    """Reading the playlist follows every page and handles both old and new field names."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {
                    # new field name
                    "items": [{"item": {"id": "t1"}}, {"item": {"id": "t2"}}],
                    "next": "https://api.spotify.com/page2",
                }),
                _resp("GET", 200, {
                    # old field name — fallback must still work
                    "items": [{"track": {"id": "t3"}}],
                    "next": None,
                }),
            ],
            post_responses=[],
        ),
    )
    ids = client.playlist_track_ids("pl123")
    assert ids == {"t1", "t2", "t3"}


# ---------------------------------------------------------------------------
# search_tracks — tiered, returns list with name + artists (all) for fuzzy scoring
# ---------------------------------------------------------------------------

def _track_item(id: str, name: str, artists: list[str]) -> dict:
    return {"id": id, "name": name, "artists": [{"name": a} for a in artists]}


def test_search_tracks_returns_list_with_name_and_artists():
    """Search results come back with id, name and artist names."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {"tracks": {"items": [
                    _track_item("t1", "Fade Into You", ["Mazzy Star"]),
                    _track_item("t2", "Fade Into You (Live)", ["Mazzy Star"]),
                ]}}),
                _resp("GET", 200, {"tracks": {"items": []}}),  # tier 2: no extra results
            ],
            post_responses=[],
        ),
    )
    results = client.search_tracks("Fade Into You", "Mazzy Star")
    assert results[0]["id"] == "t1"
    assert results[0]["name"] == "Fade Into You"
    assert results[0]["artists"] == ["Mazzy Star"]


def test_search_tracks_deduplicates_across_tiers():
    """Same track appearing in tier 1 and tier 2 is returned only once."""
    track = _track_item("t1", "Fade Into You", ["Mazzy Star"])
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {"tracks": {"items": [track]}}),  # tier 1
                _resp("GET", 200, {"tracks": {"items": [track]}}),  # tier 2 — same track
            ],
            post_responses=[],
        ),
    )
    results = client.search_tracks("Fade Into You", "Mazzy Star")
    assert len([r for r in results if r["id"] == "t1"]) == 1


def test_search_tracks_falls_back_to_title_only_when_artist_empty():
    """With empty artist, tier 1 is skipped; tier 2 (quoted) and tier 3 (bare) are tried."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                # tier 2 (quoted title, no artist): empty
                _resp("GET", 200, {"tracks": {"items": []}}),
                # tier 3 (bare title): returns a hit
                _resp("GET", 200, {"tracks": {"items": [
                    _track_item("t9", "Some Song", ["Unknown Artist"]),
                ]}}),
            ],
            post_responses=[],
        ),
    )
    results = client.search_tracks("Some Song", "")
    assert any(r["id"] == "t9" for r in results)


def test_search_tracks_returns_empty_on_no_results():
    """No search results gives an empty list."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {"tracks": {"items": []}}),
                _resp("GET", 200, {"tracks": {"items": []}}),
            ],
            post_responses=[],
        ),
    )
    results = client.search_tracks("Ghost Song", "No One")
    assert results == []


# ---------------------------------------------------------------------------
# New Spotify methods: search_artist, search_album, album_tracks
# ---------------------------------------------------------------------------

def test_search_artist_returns_artist_list():
    """Artist search returns each artist's id and name."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {"artists": {"items": [
                    {"id": "artist1", "name": "Mazzy Star"},
                    {"id": "artist2", "name": "Mazzy Star Tribute"},
                ]}}),
            ],
            post_responses=[],
        ),
    )
    results = client.search_artist("Mazzy Star")
    assert len(results) == 2
    assert results[0] == {"id": "artist1", "name": "Mazzy Star"}


def test_search_album_returns_album_list():
    """Album search returns id, name and artist for each album."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {"albums": {"items": [
                    {"id": "alb1", "name": "She Hangs Brightly", "artists": [{"name": "Mazzy Star"}]},
                ]}}),
            ],
            post_responses=[],
        ),
    )
    results = client.search_album("She Hangs Brightly", "Mazzy Star")
    assert results[0]["id"] == "alb1"
    assert results[0]["name"] == "She Hangs Brightly"
    assert results[0]["artist"] == "Mazzy Star"


def test_album_tracks_returns_tracks_up_to_n():
    """album_tracks returns only the first n tracks, in album order."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {"items": [
                    {"id": "t1", "name": "Halah", "artists": [{"name": "Mazzy Star"}]},
                    {"id": "t2", "name": "Blue Flower", "artists": [{"name": "Mazzy Star"}]},
                    {"id": "t3", "name": "Ride It On", "artists": [{"name": "Mazzy Star"}]},
                ]}),
            ],
            post_responses=[],
        ),
    )
    results = client.album_tracks("alb1", n=2)
    assert len(results) == 2
    assert results[0]["id"] == "t1"


# ---------------------------------------------------------------------------
# New Task 1 tests: market param, pagination, album_type, fallback search
# ---------------------------------------------------------------------------

def test_album_tracks_full_follows_pagination():
    """album_tracks(n=None) must follow the 'next' link to retrieve all pages."""
    mock_http = _build_http(
        get_responses=[
            _resp("GET", 200, {
                "items": [
                    {"id": "t1", "name": "Halah", "artists": [{"name": "Mazzy Star"}]},
                ],
                "next": "https://api.spotify.com/v1/albums/alb1/tracks?offset=1",
            }),
            _resp("GET", 200, {
                "items": [
                    {"id": "t2", "name": "Blue Flower", "artists": [{"name": "Mazzy Star"}]},
                ],
                "next": None,
            }),
        ],
        post_responses=[],
    )
    client = SpotifyClient(client_id="test-id", access_token="fake-token", _http=mock_http)
    results = client.album_tracks("alb1", n=None)
    assert len(results) == 2
    assert results[0]["id"] == "t1"
    assert results[1]["id"] == "t2"


def test_search_album_includes_album_type():
    """search_album results must include an album_type field."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {"albums": {"items": [
                    {
                        "id": "alb1",
                        "name": "She Hangs Brightly",
                        "artists": [{"name": "Mazzy Star"}],
                        "album_type": "album",
                    },
                ]}}),
            ],
            post_responses=[],
        ),
    )
    results = client.search_album("She Hangs Brightly", "Mazzy Star")
    assert "album_type" in results[0]
    assert results[0]["album_type"] == "album"


def test_artist_tracks_via_search_filters_by_artist_id():
    """artist_tracks_via_search returns only tracks whose artist list includes the given artist_id."""
    mock_http = _build_http(
        get_responses=[
            _resp("GET", 200, {"tracks": {"items": [
                {
                    "id": "t1",
                    "name": "Fade Into You",
                    "artists": [{"id": "artist1", "name": "Mazzy Star"}],
                },
                {
                    "id": "t2",
                    "name": "Some Other Song",
                    "artists": [{"id": "other_artist", "name": "Someone Else"}],
                },
            ]}}),
        ],
        post_responses=[],
    )
    client = SpotifyClient(client_id="test-id", access_token="fake-token", _http=mock_http)
    results = client.artist_tracks_via_search("artist1", "Mazzy Star", n=5, market="US")
    assert len(results) == 1
    assert results[0]["id"] == "t1"
    assert results[0]["name"] == "Fade Into You"


def test_artist_tracks_via_search_never_calls_top_tracks_endpoint():
    """The top-tracks endpoint always 403s for dev-mode apps; only /search may be used."""
    mock_http = _build_http(
        get_responses=[_resp("GET", 200, {"tracks": {"items": []}})],
        post_responses=[],
    )
    client = SpotifyClient(client_id="test-id", access_token="fake-token", _http=mock_http)
    client.artist_tracks_via_search("artist1", "Mazzy Star", n=5, market="US")
    called = [str(c) for c in mock_http.get.call_args_list]
    assert called and all("top-tracks" not in c for c in called)
    assert not hasattr(client, "artist_top_tracks")


# ---------------------------------------------------------------------------
# SpotifyQuotaError
# ---------------------------------------------------------------------------

def test_quota_exceeded_raises_friendly_error():
    """Spotify's quota error becomes a clear message telling you to wait 24 h."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 429, {"error": {"status": 429, "reason": "QUOTA_EXCEEDED"}}),
            ],
            post_responses=[],
        ),
    )
    with pytest.raises(SpotifyQuotaError, match="24 h"):
        client.search_track("Fade Into You", "Mazzy Star")


# ---------------------------------------------------------------------------
# add_tracks — 405 fallback to PUT on newly-created empty playlist
# ---------------------------------------------------------------------------

def test_add_tracks_405_fallback_uses_put_on_new_playlist():
    """A brand-new playlist that rejects POST (405) gets its tracks via PUT instead."""
    mock_http = _build_http(
        get_responses=[],
        post_responses=[
            _resp("POST", 405, {"error": {"status": 405, "message": "Method Not Allowed"}}),
        ],
        put_responses=[
            _resp("PUT", 200, {"snapshot_id": "snap_put"}),
        ],
    )
    client = SpotifyClient(client_id="test-id", access_token="fake-token", _http=mock_http)
    client.add_tracks("pl123", ["spotify:track:abc"], playlist_is_new=True)
    mock_http.put.assert_called_once()


def test_add_tracks_405_on_existing_playlist_raises():
    """A 405 on an existing playlist is a real error and isn't hidden."""
    mock_http = _build_http(
        get_responses=[],
        post_responses=[
            _resp("POST", 405, {"error": {"status": 405, "message": "Method Not Allowed"}}),
        ],
    )
    client = SpotifyClient(client_id="test-id", access_token="fake-token", _http=mock_http)
    with pytest.raises(httpx.HTTPStatusError):
        client.add_tracks("pl123", ["spotify:track:abc"], playlist_is_new=False)


# ---------------------------------------------------------------------------
# Helper: builds a mock httpx.Client with ordered GET/POST/PUT side-effects
# ---------------------------------------------------------------------------

def _build_http(
    get_responses: list[httpx.Response],
    post_responses: list[httpx.Response],
    put_responses: list[httpx.Response] | None = None,
) -> MagicMock:
    mock = MagicMock(spec=httpx.Client)
    mock.get.side_effect = get_responses if get_responses else []
    mock.post.side_effect = post_responses if post_responses else []
    mock.put.side_effect = put_responses if put_responses else []
    mock.__enter__ = lambda s: s
    mock.__exit__ = MagicMock(return_value=False)
    return mock


# ---------------------------------------------------------------------------
# 401 → token refresh
# ---------------------------------------------------------------------------

class _FakeAuth:
    def __init__(self, new_token: str = "fresh-token") -> None:
        self.new_token = new_token
        self.refresh_calls = 0

    def force_refresh(self) -> str:
        self.refresh_calls += 1
        return self.new_token


def _client_with_auth(get_responses: list[httpx.Response], auth) -> SpotifyClient:
    mock_http = MagicMock(spec=httpx.Client)
    mock_http.headers = {"Authorization": "Bearer fake-token"}
    mock_http.get.side_effect = get_responses
    return SpotifyClient(
        client_id="test-id", access_token="fake-token", _http=mock_http, _auth=auth
    )


def test_request_refreshes_token_on_401_and_retries():
    """An expired token (401) is refreshed once and the request retried."""
    auth = _FakeAuth()
    client = _client_with_auth(
        [_resp("GET", 401, {"error": {"message": "expired"}}), _resp("GET", 200, {"ok": True})],
        auth,
    )

    assert client._get("/me") == {"ok": True}
    assert auth.refresh_calls == 1
    assert client._http.get.call_count == 2
    assert client._http.headers["Authorization"] == "Bearer fresh-token"


def test_request_raises_when_401_persists_after_refresh():
    """If the token is still rejected after a refresh, it errors instead of looping."""
    auth = _FakeAuth()
    client = _client_with_auth(
        [_resp("GET", 401, {}), _resp("GET", 401, {}), _resp("GET", 200, {})], auth
    )

    with pytest.raises(httpx.HTTPStatusError):
        client._get("/me")
    assert auth.refresh_calls == 1
    assert client._http.get.call_count == 2


def test_request_401_without_auth_raises():
    """A 401 with no way to refresh is an error."""
    client = _client_with_auth([_resp("GET", 401, {})], None)

    with pytest.raises(httpx.HTTPStatusError):
        client._get("/me")


def test_playlist_tracks_returns_labels_with_name_and_artists():
    """Playlist tracks are labelled "Song – Artist" for the "no source" list."""
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[_resp("GET", 200, {
                "items": [
                    {"item": {"id": "t1", "name": "Omaha", "artists": [{"name": "Moby Grape"}]}},
                    {"track": {"id": "t2", "name": "Duet", "artists": [{"name": "A"}, {"name": "B"}]}},
                ],
                "next": None,
            })],
            post_responses=[],
        ),
    )

    assert client.playlist_tracks("pl123") == {"t1": "Omaha – Moby Grape", "t2": "Duet – A, B"}
