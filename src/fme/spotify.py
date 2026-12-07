"""Spotify auth (PKCE) and thin httpx client."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

class SpotifyQuotaError(Exception):
    """Raised when Spotify returns QUOTA_EXCEEDED (common on new apps for ~24 h)."""


_AUTH_URL = "https://accounts.spotify.com/authorize"
_TOKEN_URL = "https://accounts.spotify.com/api/token"
_API_BASE = "https://api.spotify.com/v1"
_REDIRECT = "http://127.0.0.1:8888/callback"
_SCOPES = "playlist-modify-private playlist-modify-public playlist-read-private"


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(96)[:128]
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


class _CallbackHandler(BaseHTTPRequestHandler):
    code: str | None = None

    def do_GET(self) -> None:
        qs = parse_qs(urlparse(self.path).query)
        type(self).code = (qs.get("code") or [None])[0]
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"<h1>Authorized. You can close this tab.</h1>")
        threading.Thread(target=self.server.shutdown, daemon=True).start()

    def log_message(self, *_: Any) -> None:  # silence server logs
        pass


class SpotifyAuth:
    def __init__(self, client_id: str, cache_path: str = "token_cache.json") -> None:
        self._client_id = client_id
        self._cache_path = cache_path

    def token(self) -> str:
        """Return a valid access token, refreshing or re-authenticating as needed."""
        cache = self._load_cache()
        if cache and cache.get("expires_at", 0) > time.time() + 60:
            return cache["access_token"]
        if cache and cache.get("refresh_token"):
            return self._refresh(cache["refresh_token"])
        return self.authenticate()

    def force_refresh(self) -> str:
        """Fetch a new access token now, ignoring the cached expiry (e.g. after a 401)."""
        cache = self._load_cache()
        if cache and cache.get("refresh_token"):
            return self._refresh(cache["refresh_token"])
        return self.authenticate()

    def authenticate(self) -> str:
        """Run the PKCE flow in the browser and return the access token."""
        verifier, challenge = _pkce_pair()
        params = {
            "client_id": self._client_id,
            "response_type": "code",
            "redirect_uri": _REDIRECT,
            "scope": _SCOPES,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
        webbrowser.open(f"{_AUTH_URL}?{urlencode(params)}")
        print("Waiting for Spotify auth callback on http://127.0.0.1:8888 …")

        _CallbackHandler.code = None
        server = HTTPServer(("127.0.0.1", 8888), _CallbackHandler)
        server.serve_forever()
        code = _CallbackHandler.code
        if not code:
            raise RuntimeError("No auth code received from Spotify callback")

        resp = httpx.post(
            _TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": _REDIRECT,
                "client_id": self._client_id,
                "code_verifier": verifier,
            },
        )
        resp.raise_for_status()
        return self._save(resp.json())

    def _refresh(self, refresh_token: str) -> str:
        resp = httpx.post(
            _TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self._client_id,
            },
        )
        resp.raise_for_status()
        data = resp.json()
        if "refresh_token" not in data:
            data["refresh_token"] = refresh_token
        return self._save(data)

    def _save(self, data: dict[str, Any]) -> str:
        cache = {
            "access_token": data["access_token"],
            "refresh_token": data.get("refresh_token"),
            "expires_at": time.time() + data.get("expires_in", 3600),
        }
        with open(self._cache_path, "w") as f:
            json.dump(cache, f)
        return cache["access_token"]

    def _load_cache(self) -> dict[str, Any] | None:
        try:
            with open(self._cache_path) as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return None


class SpotifyClient:
    """Thin httpx wrapper around the Spotify Web API."""

    def __init__(
        self,
        client_id: str,
        access_token: str | None = None,
        token_cache_path: str = "token_cache.json",
        *,
        _http: httpx.Client | None = None,
        _auth: SpotifyAuth | None = None,
    ) -> None:
        self._client_id = client_id
        self._auth = _auth
        self._cache_path = token_cache_path
        self._access_token = access_token
        self._http = _http or httpx.Client(
            base_url=_API_BASE,
            headers={"Authorization": f"Bearer {access_token or ''}"},
            timeout=30,
        )

    @classmethod
    def from_auth(cls, client_id: str, cache_path: str = "token_cache.json") -> "SpotifyClient":
        auth = SpotifyAuth(client_id, cache_path)
        token = auth.token()
        return cls(client_id=client_id, access_token=token, token_cache_path=cache_path, _auth=auth)

    def _request(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        refreshed = False
        for _ in range(3):
            fn = getattr(self._http, method)
            resp: httpx.Response = fn(url, **kwargs)
            if resp.status_code == 401 and self._auth is not None and not refreshed:
                # Access tokens last 1 h; a full run can outlive one. Refresh once and retry.
                refreshed = True
                self._access_token = self._auth.force_refresh()
                self._http.headers["Authorization"] = f"Bearer {self._access_token}"
                continue
            if resp.status_code == 429:
                try:
                    reason = resp.json().get("error", {}).get("reason", "")
                except Exception:
                    reason = ""
                if reason == "QUOTA_EXCEEDED":
                    raise SpotifyQuotaError(
                        "Spotify quota exceeded — if this is a new app, wait 24 h and retry, "
                        "or request Extended Quota Mode in the Spotify Developer Dashboard."
                    )
                retry_after = int(resp.headers.get("Retry-After", "1"))
                logging.warning("Spotify 429 rate-limit — waiting %ds", retry_after)
                time.sleep(retry_after)
                continue
            if not resp.is_success:
                try:
                    body = resp.text
                except Exception:
                    body = "(unreadable)"
                logging.error(
                    "Spotify %s %s → %d  %s",
                    method.upper(), url, resp.status_code, body[:500],
                )
                resp.raise_for_status()
            try:
                return resp.json()
            except Exception:
                return {}
        raise RuntimeError("Spotify rate-limit: exhausted 3 retries after 429")

    def _get(self, url: str, **kwargs: Any) -> dict[str, Any]:
        return self._request("get", url, **kwargs)

    def _post(self, url: str, **kwargs: Any) -> dict[str, Any]:
        return self._request("post", url, **kwargs)

    def _put(self, url: str, **kwargs: Any) -> dict[str, Any]:
        return self._request("put", url, **kwargs)

    def get_or_create_playlist(self, name: str, public: bool = False) -> tuple[str, bool]:
        """Return (playlist_id, is_new) — is_new=True when the playlist was just created."""
        url: str | None = "/me/playlists"
        while url:
            data = self._get(url, params={"limit": 50})
            for item in data.get("items", []):
                if item.get("name") == name:
                    return item["id"], False
            url = data.get("next")

        # Not found — create via /me/playlists (avoids 403 on /users/{id}/playlists in dev mode)
        created = self._post(
            "/me/playlists",
            json={"name": name, "public": public},
        )
        return created["id"], True

    def playlist_tracks(self, playlist_id: str) -> dict[str, str]:
        """Return {track_id: "name – artists"} for every track in the playlist."""
        tracks: dict[str, str] = {}
        url: str | None = f"/playlists/{playlist_id}/items"
        while url:
            try:
                data = self._get(
                    url,
                    params={"limit": 100, "fields": "items(item(id,name,artists(name))),next"},
                )
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 403:
                    # Dev-mode apps may lack track-read access on playlists they don't own
                    break
                raise
            for item in data.get("items", []):
                track = item.get("item") or item.get("track") or {}
                if track.get("id"):
                    artists = ", ".join(a.get("name", "") for a in track.get("artists") or [])
                    tracks[track["id"]] = f"{track.get('name', '')} – {artists}"
            url = data.get("next")
        return tracks

    def playlist_track_ids(self, playlist_id: str) -> set[str]:
        """Return all Spotify track IDs currently in the playlist."""
        return set(self.playlist_tracks(playlist_id))

    def search_track(self, title: str, artist: str) -> str | None:
        """Return the first matching Spotify track ID, or None."""
        results = self.search_tracks(title, artist)
        return results[0]["id"] if results else None

    def search_tracks(self, title: str, artist: str) -> list[dict]:
        """Return up to 20 matching tracks via tiered search, deduped, all artists included.

        Tiers:
          1. strict: track:"title" artist:"artist"
          2. free text: "artist title"
          3. title only (when artist is empty)
        """
        seen: set[str] = set()
        results: list[dict] = []

        def _fetch(q: str) -> list[dict]:
            data = self._get("/search", params={"q": q, "type": "track", "limit": 10})
            items = data.get("tracks", {}).get("items", [])
            return [
                {
                    "id": item["id"],
                    "name": item.get("name", ""),
                    "artists": [a["name"] for a in item.get("artists", [])],
                }
                for item in items
                if item.get("id")
            ]

        def _add(tracks: list[dict]) -> None:
            for t in tracks:
                if t["id"] not in seen and len(results) < 20:
                    seen.add(t["id"])
                    results.append(t)

        if title:
            if artist:
                _add(_fetch(f'track:"{title}" artist:"{artist}"'))
            _add(_fetch(f'"{artist}" "{title}"' if artist else f'"{title}"'))
        if not artist and title:
            _add(_fetch(title))

        return results

    def search_artist(self, name: str) -> list[dict]:
        """Return up to 5 artists as [{id, name}, ...] matching the name."""
        data = self._get("/search", params={"q": name, "type": "artist", "limit": 5})
        return [
            {"id": item["id"], "name": item.get("name", "")}
            for item in data.get("artists", {}).get("items", [])
            if item.get("id")
        ]

    def artist_top_tracks(self, artist_id: str, n: int = 5, market: str = "US") -> list[dict]:
        """Return up to n top tracks for the given artist ID.

        Returns [] when the endpoint is not available (403 — common in dev-mode apps).
        """
        import httpx as _httpx
        try:
            data = self._get(f"/artists/{artist_id}/top-tracks", params={"market": market})
        except _httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 400):
                return []
            raise
        tracks = data.get("tracks", [])[:n]
        return [
            {
                "id": t["id"],
                "name": t.get("name", ""),
                "artists": [a["name"] for a in t.get("artists", [])],
            }
            for t in tracks
            if t.get("id")
        ]

    def search_album(self, title: str, artist: str) -> list[dict]:
        """Return up to 5 albums as [{id, name, artist, album_type}, ...] matching title and artist."""
        q = f'album:"{title}" artist:"{artist}"' if artist else f'album:"{title}"'
        data = self._get("/search", params={"q": q, "type": "album", "limit": 5})
        return [
            {
                "id": item["id"],
                "name": item.get("name", ""),
                "artist": item["artists"][0]["name"] if item.get("artists") else "",
                "album_type": item.get("album_type", ""),
            }
            for item in data.get("albums", {}).get("items", [])
            if item.get("id")
        ]

    def album_tracks(self, album_id: str, n: int | None = None) -> list[dict]:
        """Return tracks from an album, up to n (all if None), as [{id, name, artists}, ...].

        When n is None, follows pagination to retrieve all tracks.
        """
        def _parse(items: list) -> list[dict]:
            return [
                {
                    "id": t["id"],
                    "name": t.get("name", ""),
                    "artists": [a["name"] for a in t.get("artists", [])],
                }
                for t in items
                if t.get("id") and not t.get("is_local")
            ]

        data = self._get(f"/albums/{album_id}/tracks", params={"limit": 50})
        results = _parse(data.get("items", []))

        if n is not None:
            return results[:n]

        # Follow pagination for full album
        url: str | None = data.get("next")
        while url:
            data = self._get(url)
            results.extend(_parse(data.get("items", [])))
            url = data.get("next")

        return results

    def artist_tracks_via_search(
        self,
        artist_id: str,
        artist_name: str,
        n: int,
        market: str = "US",
    ) -> list[dict]:
        """Fallback: search tracks by artist name and filter to those by this artist ID.

        Used when artist_top_tracks returns [] (403 in dev mode).
        Returns up to n tracks as [{id, name, artist}, ...].
        """
        data = self._get(
            "/search",
            params={"q": f'artist:"{artist_name}"', "type": "track", "limit": 10, "market": market},
        )
        results = []
        for item in data.get("tracks", {}).get("items", []):
            if not item.get("id"):
                continue
            artist_ids = [a.get("id", "") for a in item.get("artists", [])]
            if artist_id not in artist_ids:
                continue
            artist_name_val = item["artists"][0]["name"] if item.get("artists") else ""
            results.append({"id": item["id"], "name": item.get("name", ""), "artist": artist_name_val})
            if len(results) >= n:
                break
        return results

    def add_tracks(
        self,
        playlist_id: str,
        track_ids: list[str],
        *,
        playlist_is_new: bool = False,
    ) -> None:
        """Add tracks to the playlist in batches of 100.

        playlist_is_new: set True when the playlist was just created this run
        (empty). Enables a one-time PUT /items fallback if POST /items returns
        405, which safely replaces an empty playlist's contents.
        """
        uris = [f"spotify:track:{tid}" if not tid.startswith("spotify:") else tid for tid in track_ids]
        endpoint = f"/playlists/{playlist_id}/items"
        for i in range(0, len(uris), 100):
            batch = uris[i : i + 100]
            try:
                self._post(endpoint, json={"uris": batch})
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 405 and playlist_is_new and i == 0:
                    # PUT replaces all items — only safe on a newly-created empty playlist
                    self._put(endpoint, json={"uris": batch})
                    playlist_is_new = False
                else:
                    if e.response.status_code == 405:
                        logging.error(
                            "POST /items returned 405 on a non-empty playlist — "
                            "aborting to avoid overwriting existing tracks"
                        )
                    raise
