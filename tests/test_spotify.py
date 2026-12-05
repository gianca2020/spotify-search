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
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {
                    "tracks": {
                        "items": [{"id": "track999", "name": "Fade Into You"}]
                    }
                })
            ],
            post_responses=[],
        ),
    )
    result = client.search_track("Fade Into You", "Mazzy Star")
    assert result == "track999"


def test_search_track_not_found():
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {"tracks": {"items": []}})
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
# search_tracks — returns list with name + artist for fuzzy scoring
# ---------------------------------------------------------------------------

def test_search_tracks_returns_list_with_name_and_artist():
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[
                _resp("GET", 200, {
                    "tracks": {
                        "items": [
                            {"id": "t1", "name": "Fade Into You", "artists": [{"name": "Mazzy Star"}]},
                            {"id": "t2", "name": "Fade Into You (Live)", "artists": [{"name": "Mazzy Star"}]},
                        ]
                    }
                })
            ],
            post_responses=[],
        ),
    )
    results = client.search_tracks("Fade Into You", "Mazzy Star")
    assert len(results) == 2
    assert results[0]["id"] == "t1"
    assert results[0]["name"] == "Fade Into You"
    assert results[0]["artist"] == "Mazzy Star"


def test_search_tracks_returns_empty_on_no_results():
    client = SpotifyClient(
        client_id="test-id",
        access_token="fake-token",
        _http=_build_http(
            get_responses=[_resp("GET", 200, {"tracks": {"items": []}})],
            post_responses=[],
        ),
    )
    results = client.search_tracks("Ghost Song", "No One")
    assert results == []


# ---------------------------------------------------------------------------
# SpotifyQuotaError
# ---------------------------------------------------------------------------

def test_quota_exceeded_raises_friendly_error():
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
