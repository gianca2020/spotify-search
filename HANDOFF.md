# For My Ears: TikTok collection → Spotify playlist

Handoff for implementation. Everything below was decided in a planning session and the
risky parts were tested. **Build in the milestone order at the bottom. Don't skip ahead.**

## Goal

On demand (`fme sync`), read the public TikTok collection **"For my ears"**, work out which
songs each saved video is about, and add them to a Spotify playlist.

Two kinds of saved video:
- **Recommendation videos**: a creator suggests songs, albums or artists (in the caption,
  the voiceover, or as on-screen text). About 75% of the collection.
- **"Song I liked" videos**: a song is just playing and nobody names it. About 25%.

## Non-goals (v1)

- **No scheduling.** The tool runs only when the user runs it.
- **No Shazam / AudD.** That's the v2 backlog. Videos that need audio fingerprinting go to the review list.
- **No MCP server.** The core stays a plain CLI. Wrapping it as an MCP server is v2.
- No UI. Output is the playlist plus a Markdown report.

## Verified facts (tested 2026-12-03)

**TikTok, via yt-dlp**
- Collection URL: `https://www.tiktok.com/@giancarloforero2/collection/For-my-ears-7551179966172498710`
- yt-dlp has a native `TikTokCollection` extractor. It works **anonymously** (no cookies) with
  `impersonate=chrome` (needs `curl-cffi`). It returned 46 videos.
- One flat extraction (`extract_flat="in_playlist"`) already gives each video's `id, url,
  uploader, channel, duration, track, artists, description`. No per-video metadata calls are needed.
- `track` is often the creator's own audio: "original sound", localized ("origineel geluid",
  "オリジナル楽曲 …"), or credited to the uploader. In 5 of the 18 videos with a real track, the
  track was background music under a talking video, so it was **not** the recommendation.
- TikTok extraction breaks periodically. Pin a recent yt-dlp and isolate it behind one module.

**Spotify Web API, Development Mode (Feb 2026 rules)**
- The app owner needs Premium (the user has it). One Client ID per developer, 5 users per app.
- Use these endpoints, which are current:
  - `GET /v1/search` (`limit` max is **10**)
  - `POST /v1/me/playlists` (create a playlist)
  - `POST /v1/playlists/{id}/items` (add tracks)
  - `GET /v1/playlists/{id}/items` (read the playlist)
  - `GET /v1/albums/{id}/tracks`
- **Removed, do not use:** `GET /artists/{id}/top-tracks`, `GET /tracks` (several tracks),
  `POST /users/{id}/playlists`, `/playlists/{id}/tracks`, and the `popularity` field on tracks,
  albums and artists.
- So "top track" means **the first matching result in Spotify's search ranking**. That's a stand-in
  for popularity, not a guarantee.
- Don't rely on `spotipy` without checking which endpoints it calls. Prefer a thin `httpx` client.
- Auth: Authorization Code with PKCE, redirect `http://127.0.0.1:8888/callback` (a loopback IP,
  not `localhost`). Scopes: `playlist-modify-private playlist-modify-public playlist-read-private`.

**Existing code to reuse:** [raw-media-parser](https://github.com/gianca2020/raw-media-parser)
- Pipeline: URL → yt-dlp audio (ffmpeg) → **Groq transcription** → Claude summary.
- Claude runs through Claude Code on a Pro/Max subscription (no Anthropic API key). Only a
  `GROQ_API_KEY` is needed. Reuse its download and transcription stages instead of rewriting them.

## Architecture

```
fme sync
 [1] Fetch     collection (flat) → videos not yet in SQLite
 [2] Evidence  per new video:
                 caption + hashtags          (from step 1, free)
                 transcript                  (download audio → Groq, via raw-media-parser)
                 on-screen text              (ffmpeg samples ~6-8 frames → Claude reads them)
 [3] Extract   ONE LLM call with all evidence → structured JSON (schema below)
 [4] Fallback  if [3] found no suggestions AND the attached track is real (not creator audio)
                 → use the attached track as a "song I liked"
 [5] Resolve   apply rules (album / artist / cover) → list of concrete tracks to look up
 [6] Match     Spotify search → score → accept or send to review
 [7] Write     add new tracks to the playlist (skip duplicates) → write report → save state
```

**The rule that removes background-music errors:** if the creator suggested anything
(caption, voiceover or on-screen text), **ignore the attached track completely**. The attached
track is only a fallback.

### Extraction output (step 3)

```json
{
  "video_type": "song_feature | song_list | album_rec | artist_rec | not_music_rec | unknown",
  "items": [
    {
      "kind": "song | album | artist",
      "artist": "The Walkmen",
      "title": "The Rat",
      "is_cover": false,
      "original_artist": null,
      "evidence": [{"source": "caption | transcript | onscreen | track", "quote": "..."}],
      "confidence": 0.0
    }
  ]
}
```
Validate it with pydantic. Every item must carry at least one evidence quote. No quote means the item is dropped.

### Rules: config, not code (`config.toml`)

```toml
[tiktok]
collection_url = "https://www.tiktok.com/@giancarloforero2/collection/For-my-ears-7551179966172498710"

[spotify]
playlist_name = "for my ears"
public = false

[rules]
album  = "top_n"      # top_n | full | review | skip
album_n = 2
artist = "top_track"  # top_track | review | skip
cover  = "original"   # original | skip
not_music_rec = "skip"  # skip | review

[review]
mode = "list"         # list = write unsure items to the report | skip = drop them silently
min_match_score = 0.85
```
The user wants to change these easily later. Every behavior above must come from this file.

### Matching (step 6)
- Songs: `q = track:"<title>" artist:"<artist>"`, `type=track`, `limit=10`. Normalize both sides
  (case, punctuation, "feat.", "- Remastered", "(Demo)", "slowed"). Fuzzy-score title + artist.
  Accept if the score ≥ `min_match_score`.
- Covers (rule `original`): search for the original artist's version.
- Albums (`top_n`): find the album with `type=album`, then take the first N results of
  `q = album:"<album>" artist:"<artist>"`, `type=track`. (`full`: use `GET /albums/{id}/tracks`.)
- Artists (`top_track`): `q = artist:"<artist>"`, `type=track`, and take the first result whose
  artist matches exactly.
- Don't add anything already in the playlist (read it once per run).

### State (SQLite, `data/fme.db`)
- `videos(id PK, url, first_seen, status[done|review|error|skipped], error)`
- `findings(video_id, kind, artist, title, album, source, quote, confidence)`
- `added(spotify_track_id PK, video_id, added_at)`

A video is never processed twice. Re-processing is explicit: `fme sync --redo <video_id>`.

### CLI
- `fme sync`: process new videos and add to the playlist
- `fme sync --dry-run`: do everything except write to Spotify
- `fme sync --limit N` / `--only <video_id>` / `--redo <video_id>`
- `fme eval`: run extraction on the test fixture and print accuracy

### Report (`reports/<date>.md`)
Per video: what was added and **where it came from** (for example "voiceover: '…The Rat by the
Walkmen…'"), plus a review section for unmatched or low-confidence items. The user should be
able to check a run by reading this, without watching any videos.

## Test fixture

`tests/fixtures/collection_labeled.csv` has all 46 videos with first-pass labels made from the
captions and attached tracks. **Use only rows with `confidence == high` (20 rows) as ground truth.**
The rest (`?`, low, medium) are unverified and only show which videos are hard.
Ground-truth labels are deliberately not collected by hand: the user doesn't want to rewatch videos.

Unit tests use in-memory fakes, the same approach as raw-media-parser: no network, no keys, no ffmpeg.

## Milestones (in order; each ends with its check passing)

| # | Build | Done when |
|---|---|---|
| M0 | Scaffold: Python 3.11+ venv, `pyproject.toml`, `config.toml`, `.env.example` (`GROQ_API_KEY`, `SPOTIFY_CLIENT_ID`), `.gitignore` (`data/`, `downloads/`, `spike_output/`, `.env`, token cache). Move the spike scripts into `spikes/`. | `pytest` runs (even with 0 tests) |
| M1 | Fetch + state | `fme sync --dry-run` lists 46 new videos; a second run lists 0 |
| M2 | Spotify auth + client | It creates or finds the playlist and adds Mazzy Star "Fade Into You" to a **test** playlist |
| M3 | Extraction from caption + track only (no downloads) + rules + matching, dry-run | `fme eval`: ≥ 90% of the high-confidence fixture rows match the right tracks |
| M4 | Transcript evidence (reuse raw-media-parser) | Dry-run report shows voiceover quotes on recommendation videos |
| M5 | On-screen text evidence (frames → Claude) | Dry-run report shows on-screen quotes |
| M6 | Report + review + real run | Full run into a test playlist; the user reads the report; then switch to the real playlist |

**Open item for M4/M5:** raw-media-parser calls Claude through Claude Code (no API key). Check that
this works for structured JSON output and for reading frame images. If it doesn't, fall back to
the Anthropic API or a Groq vision model, and ask the user before adding a paid key.

## v2 backlog
1. ShazamIO, with AudD as backup, for videos where nobody names the song (montages, fan edits,
   artists posting their own song as "original sound").
2. `fme review approve <n>` to add review items from the CLI.
3. Wrap the CLI as an MCP server (`sync_collection`, `show_review`, `approve_song`).
