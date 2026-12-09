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
fme sync --dry-run          # cache evidence and save extraction audit; no Spotify access
fme sync --limit 5          # cap at 5 videos (useful for testing)
fme sync --only <video_id>  # process one specific video
fme eval                    # score extraction accuracy against the labeled fixture
```

## State

SQLite at `data/fme.db` tracks sync state. Completed videos are skipped unless you use `--redo`; pending/error videos are retried. Real-sync reports land in `reports/<date>.md` and show what was added and where the evidence came from.

### Inspect a dry run with SQLite

Dry runs save a separate audit history in `dry_run_runs`, `dry_run_videos`, and `dry_run_findings`. The terminal prints the run ID. Each run records its timestamps, configuration, and selection options; each processed video retains its original TikTok URL, outcome, and any error. Findings retain kind, artist, title, confidence, and **all** evidence sources/quotes in `evidence_json`. Earlier runs are retained. Dry runs do not replace real-sync findings, mark videos completed, or access Spotify, so a later real sync still processes eligible videos. `--dry-run --redo <video_id>` audits an already processed video without resetting real-sync state. Evidence caching still works as before.

Normal dry runs still skip videos marked `done`, `review`, or `skipped`, and print how many were excluded. Older versions could leave a video marked `done` with no findings or cached evidence. An absent audit result for such a video does not show that extraction missed it: the video was not retried. Inspect its saved state with:

```sql
SELECT v.id, v.url, v.status, v.first_seen,
       EXISTS (SELECT 1 FROM evidence e WHERE e.video_id = v.id) AS has_cached_evidence,
       (SELECT COUNT(*) FROM findings f WHERE f.video_id = v.id) AS real_findings
FROM videos v
WHERE v.id = 'YOUR_VIDEO_ID';
```

To audit that video, run `fme sync --dry-run --redo YOUR_VIDEO_ID`. It reuses successful cached evidence, or gathers it if missing, then saves a new audit result while preserving the existing real-sync status and findings. It does not add anything to Spotify. Dry runs do not perform Spotify matching, so a saved extraction does not establish whether Spotify would match or add it.

From the project folder, open the database read-only (after your next dry run):

```bash
sqlite3 -readonly data/fme.db
```

At the `sqlite>` prompt, paste these commands to list the latest dry run, including videos with no findings or errors:

```sql
.headers on
.mode line
SELECT v.run_id, v.video_id, v.url AS tiktok_url,
       v.status, v.video_type, v.error,
       f.kind, f.artist, f.title, f.confidence, f.evidence_json
FROM dry_run_videos AS v
LEFT JOIN dry_run_findings AS f USING (run_id, video_id)
WHERE v.run_id = (SELECT MAX(id) FROM dry_run_runs)
ORDER BY v.video_id, f.id;
```

To find a saved song and its source URL across **all** dry runs, replace `Omaha` with part of the song title:

```sql
SELECT f.run_id, f.artist, f.title, v.url AS tiktok_url,
       f.confidence, f.evidence_json
FROM dry_run_findings AS f
JOIN dry_run_videos AS v USING (run_id, video_id)
WHERE f.title LIKE '%Omaha%'
ORDER BY f.run_id DESC;
```

Use `SELECT * FROM dry_run_runs ORDER BY id DESC;` to see run context. Replace the latest-run subquery with a printed run ID to review a specific run. Video outcomes are `extracted`, `empty`, or `error`; `pending` means work was interrupted before an outcome was saved. A run stays `running` if interrupted, becomes `aborted` after the consecutive-evidence-failure limit, and otherwise becomes `completed` (individual video errors may still exist). Videos beyond a limit or abort point were not processed and have no audit rows. Type `.quit` to exit SQLite. Historical dry runs made before this feature cannot be reconstructed from the evidence cache alone.
