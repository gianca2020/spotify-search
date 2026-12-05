# fme — for my ears

Syncs a TikTok collection of saved music videos to a Spotify playlist.

```
fme sync
```

That's it. It reads your TikTok "For my ears" collection, figures out what song each video is about, searches Spotify, and adds new tracks to your playlist. Run it again and it only processes videos it hasn't seen before.

## How it works

1. **Fetch** — pull the TikTok collection (via yt-dlp, no login required)
2. **Evidence** — for each new video: download audio → Groq transcription, sample frames → Groq vision for on-screen text
3. **Extract** — one Claude call per video produces structured JSON (song/album/artist + where it found the evidence)
4. **Resolve** — apply rules from `config.toml` (how to handle albums, artists, covers)
5. **Match** — Spotify search + fuzzy scoring; unconfident matches go to the review section of the report
6. **Write** — add new tracks to the playlist, save state to SQLite, write a Markdown report

## Setup

**Requirements:** Python 3.11+, ffmpeg, Claude Code (Pro/Max subscription)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .
cp .env.example .env
# fill in GROQ_API_KEY and SPOTIFY_CLIENT_ID in .env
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
provider = "groq"     # groq | gemini | off
max_frames = 3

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
