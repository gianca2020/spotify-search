"""Spotify auth (PKCE) and thin httpx client."""
from __future__ import annotations

import base64
import hashlib
import json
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
    ) -> None:
        self._client_id = client_id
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
        return cls(client_id=client_id, access_token=token, token_cache_path=cache_path)

    def _raise_for_status(self, resp: httpx.Response) -> None:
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
        resp.raise_for_status()

    def _get(self, url: str, **kwargs: Any) -> dict[str, Any]:
        resp = self._http.get(url, **kwargs)
        self._raise_for_status(resp)
        return resp.json()

    def _post(self, url: str, **kwargs: Any) -> dict[str, Any]:
        resp = self._http.post(url, **kwargs)
        self._raise_for_status(resp)
        return resp.json()

    def get_or_create_playlist(self, name: str, public: bool = False) -> str:
        """Return the Spotify playlist ID with this name, creating it if needed."""
        # Paginate through existing playlists
        url: str | None = "/me/playlists"
        while url:
            data = self._get(url, params={"limit": 50})
            for item in data.get("items", []):
                if item.get("name") == name:
                    return item["id"]
            url = data.get("next")

        # Not found — create via /me/playlists (avoids 403 on /users/{id}/playlists in dev mode)
        created = self._post(
            "/me/playlists",
            json={"name": name, "public": public},
        )
        return created["id"]

    def playlist_track_ids(self, playlist_id: str) -> set[str]:
        """Return all Spotify track IDs currently in the playlist."""
        ids: set[str] = set()
        url: str | None = f"/playlists/{playlist_id}/tracks"
        while url:
            try:
                data = self._get(url, params={"limit": 100, "fields": "items(track(id)),next"})
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 403:
                    # Dev-mode apps may lack track-read access; treat playlist as empty
                    break
                raise
            for item in data.get("items", []):
                track = item.get("track") or {}
                if track.get("id"):
                    ids.add(track["id"])
            url = data.get("next")
        return ids

    def search_track(self, title: str, artist: str) -> str | None:
        """Return the first matching Spotify track ID, or None."""
        results = self.search_tracks(title, artist)
        return results[0]["id"] if results else None

    def search_tracks(self, title: str, artist: str) -> list[dict]:
        """Return up to 10 matching tracks as [{id, name, artist}, ...] for fuzzy scoring."""
        q = f'track:"{title}" artist:"{artist}"'
        data = self._get("/search", params={"q": q, "type": "track", "limit": 10})
        items = data.get("tracks", {}).get("items", [])
        return [
            {
                "id": item["id"],
                "name": item.get("name", ""),
                "artist": item["artists"][0]["name"] if item.get("artists") else "",
            }
            for item in items
        ]

    def add_tracks(self, playlist_id: str, track_ids: list[str]) -> None:
        """Add tracks to the playlist (Spotify max 100 per call)."""
        uris = [f"spotify:track:{tid}" if not tid.startswith("spotify:") else tid for tid in track_ids]
        for i in range(0, len(uris), 100):
            self._post(
                f"/playlists/{playlist_id}/tracks",
                json={"uris": uris[i : i + 100]},
            )
