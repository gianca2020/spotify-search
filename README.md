# fme — for my ears

Syncs a TikTok collection of saved music videos to a Spotify playlist.

```
fme sync
```

That's it. It reads your TikTok "For my ears" collection, figures out what song each video is about, searches Spotify, and adds new tracks to your playlist. Run it again and it only processes videos it hasn't seen before.

## How it works

1. **Fetch** — pull the TikTok collection (via yt-dlp, no login required)
2. **Evidence** — for each new video: download it once, then the Antigravity CLI (`agy`, on your Google AI Pro login) watches the whole video and returns the creator's speech plus all on-screen text. Evidence is cached in SQLite (a dry run fills the cache; the real run reuses it). If it fails for a video, that video is marked `error` and retried next run; three failures in a row stop the run
3. **Extract** — one Claude call per video produces structured JSON (song/album/artist + where it found the evidence)
4. **Resolve** — apply rules from `config.toml` (how to handle albums, artists, covers)
5. **Match** — Spotify search + fuzzy scoring; unconfident matches go to the review section of the report
6. **Write** — add new tracks to the playlist, save state to SQLite, write a Markdown report

## Setup

**Requirements:** Python 3.11+, Claude Code (Pro/Max subscription), the Antigravity CLI `agy` signed in with a Google AI subscription (`curl -fsSL https://antigravity.google/cli/install.sh | bash`, then run `agy` once to log in)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .
cp .env.example .env
# fill in SPOTIFY_CLIENT_ID in .env
```

First run will open a browser for Spotify OAuth (PKCE). The token is cached in `token_cache.json`.

## Configuration

Everything behavior-related lives in `config.toml`:

```toml
[tiktok]
collection_url = "https://www.tiktok.com/@you/collection/..."

[spotify]
playlist_name = "for my ears"
public = false
market = "US"         # ISO 3166-1 alpha-2; controls track availability

[rules]
album  = "top_n"      # top_n (adds album_n tracks, ordered as on album) | full | review | skip
album_n = 2
artist = "top_track"  # top_track | review | skip
cover  = "original"   # original | skip

[evidence]
provider = "agy"      # agy | off (off = caption and attached track only)
timeout_s = 600       # per-video limit for the agy call
# model = ""          # optional --model for agy
# command = "agy"     # optional path to agy if it isn't on PATH

[llm]
model = "sonnet"
```

## Commands

```bash
fme sync                    # process new videos, add to playlist
fme sync --dry-run          # everything except Spotify writes
fme sync --limit 5          # cap at 5 videos (useful for testing)
fme sync --only <video_id>  # process one specific video
fme eval                    # score extraction accuracy against the labeled fixture
```

## State

SQLite at `data/fme.db` — a video is never processed twice. Reports land in `reports/<date>.md` and show what was added and exactly where the evidence came from, so you can audit a run without rewatching any videos.
