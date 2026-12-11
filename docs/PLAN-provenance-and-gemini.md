# fme: Provenance, Reliability & Gemini Evidence — Implementation Plan

Written 2026-12-07 after a code review and an inspection of the live DB and Spotify playlist.
You (the implementer) have no other context, so everything you need is here. Read it all before starting.

## Why this work exists

The user can't trust what lands in the playlist. Investigation found:

1. **Songs land with no record.** The current "for my ears" playlist (`59KMOQHYAHR2hGjVBZGnfY`) holds 38 tracks
   that are not in `data/fme.db`. A since-fixed bug (`0753de1`) crashed *after* `add_tracks()` but *before*
   `save_added()`, so the tracks reached Spotify and the 34 videos were marked `error` with no findings stored.
2. **Playlist found by name.** The user renamed the original playlist to "tik tok dump", so the next run created a
   new "for my ears". The 15 tracks the DB *does* record are in "tik tok dump". Leave that playlist alone.
3. **The report can't be audited.** Every track in a video gets the same evidence quote (`cli.py`, `best_ev`).
   Tracks already in the playlist are skipped silently, so they never appear in the report or the DB.
4. **On-screen text is weak.** The Groq vision step samples 3 frames from a ~60 s video, so list-style videos lose
   most of their overlays, and it hits Groq's daily token limit. Some downloads were audio-only (`.m4a`), so frame
   extraction failed outright.
5. **The venv runs the wrong code.** `.venv` has `fme` installed in editable mode from
   `.claude/worktrees/feat+album-artist-matching`, not from the repo root.

**Goal:** after one rerun, every track in "for my ears" is either traced to a quote from its video or listed as
unaccounted-for, and evidence comes from Gemini watching the whole video.

## Ground rules

- Don't over-engineer. Do only what's listed. No new provider abstractions, no new CLI commands beyond what's named.
- Branch from `main` for each step group (suggested names below), open a PR, and after merge delete the remote branch.
- Tests use in-memory fakes, like the existing ones (no network, no keys, no ffmpeg). Add or adjust tests for every
  behavior change. `pytest` must pass before each PR.
- **Never write to Spotify** (no `fme sync` without `--dry-run`) unless the user explicitly says to.
- **Back up the DB** (`cp data/fme.db data/fme.db.bak-<date>`) before any manual DB change.
- Stop and report to the user at each ⛔ checkpoint.

---

## Step 1: Merge the album/artist branch and fix the venv

Branch `worktree-feat+album-artist-matching` (4 commits ahead of main; also on origin) has been reviewed and is good
to merge: album and artist matching via `find_collection_match`, an artist fallback for dev-mode apps (`artist_tracks_via_search`),
album pagination, and `market` in config.

1. From the repo root, run the tests against the branch code, then merge it into `main` (PR or fast-forward, whichever
   the user prefers; ask if unsure).
2. Remove the worktree: `git worktree remove .claude/worktrees/feat+album-artist-matching`. It has an untracked
   `plan-album-artist-matching.md` and an empty `reports/` dir. Show the user `plan-album-artist-matching.md` before
   removing, in case they want to keep it.
3. Reinstall from the repo root: `.venv/bin/pip install -e '.[dev]'`. Verify that
   `.venv/bin/python -c "import fme; print(fme.__file__)"` points to `<repo>/src/fme/`.
4. `pytest` passes (one test, `test_search_album_returns_album_list`, was failing only because of the venv mismatch).

## Step 2: Reliability fixes (branch `fix/run-reliability`)

### 2a. Use the playlist ID from config instead of searching by name
- `config.toml` `[spotify]`: add `playlist_id = "59KMOQHYAHR2hGjVBZGnfY"` (the current "for my ears").
- `cli.py sync`: if `playlist_id` is set, use it directly (`playlist_is_new = False`). If the playlist read
  returns 404, raise a `ClickException`. **Never** create a playlist when an ID is configured.
- If `playlist_id` is empty, keep today's name lookup, but print the resolved ID and tell the user to put it in config.

### 2b. Record before and after every Spotify write
Reorder the per-video flow in `cli.py sync` to:
1. extract and resolve
2. `db.save_findings(...)`, first deleting any existing findings for that video (retries must not duplicate rows)
3. match
4. `add_tracks(...)`, then **immediately** `db.save_added(...)`
5. status and report entry

Error videos must also produce a `VideoReport` (with `error=str(e)`), so the report's existing Errors section shows them.

### 2c. Spotify token refresh
The token is fetched once and expires after 1 h; a full run takes longer. In `SpotifyClient`, keep the
`SpotifyAuth` object when built via `from_auth`. In `_request`, on a **401**: refresh once, update the
`Authorization` header, and retry. If it fails again, raise. Test this with a fake that returns 401 and then 200.

### 2d. Drop "original sound" items
The LLM sometimes extracts creator audio as a song (seen: `"original sound" by Daily_Music231`, `BAILEE`, `tiffany day`).
In `extract.extract()`, after parsing, drop items with `kind == "song"` whose title contains any `_CREATOR_AUDIO_PHRASES`
entry (case-insensitive). Don't use `is_creator_audio()` directly for this: it returns True on an empty string, and
artist items have empty titles.

### 2e. Dry run must use the evidence cache
`cli.py` sets `cached_ev = None if dry_run`, and dry runs don't save evidence. Evidence isn't Spotify state, so
dry runs should **read and write** the evidence cache like real runs. Otherwise the planned dry run followed by a real run
downloads and pays for everything twice. (`--refetch` still forces a fresh fetch.)

### 2f. Retry evidence that failed
If cached evidence has a non-empty `errors` list, treat it as a cache miss and fetch again.

## Step 3: Per-track provenance in the report (branch `feat/report-provenance`)

This is what the user cares about most: being able to check, without rewatching videos, that every song really came from the video.

### 3a. Carry evidence to each query
- `rules.TrackQuery`: add `evidence: list[EvidenceItem]` (from `fme.extract`), filled in `resolve()` from each item.
- Remove the shared `best_ev` in `cli.py`. Every `TrackAdded`/`TrackReview` uses its own query's evidence.

### 3b. Verify quotes against the evidence
Add `quote_verified(source, quote, *, caption, track, transcript, onscreen) -> bool` (in `extract.py` or a small helper):
- Pick the text for the source: `caption`→video description, `track`→attached track,
  `transcript`→evidence transcript, `onscreen`→evidence onscreen.
- Normalize both (lowercase, strip punctuation; reuse `match.normalize`) and accept if
  `rapidfuzz.fuzz.partial_ratio >= 90`.
- An item is verified if **any** of its evidence quotes verifies.
- **Unverified items are not auto-added.** They go to review with reason `quote_not_in_evidence`.

### 3c. Show "already in playlist" matches
When a match is already in the playlist, don't drop it silently. Record it in `added` (the table means
"tracks accounted for by a video"; add a comment saying so) and list it in the report with its provenance,
marked `(already in playlist)`.

### 3d. Report format
For each video, print a header with the URL, caption (truncate to ~150 chars) and attached track. For each track:
```
- "Omaha" by Moby Grape → Spotify: "Omaha" – Moby Grape (score 0.97)
  - voiceover: "Moby Grape, Omaha"  ✓ quote found
```
Label sources plainly: `voiceover`, `on-screen`, `caption`, `TikTok audio`. Label TikTok-audio fallback items
`(TikTok audio fallback, not named in video)` so the user can tell guesses apart. The same detail goes on review items.

### 3e. Unaccounted playlist tracks
At the end of a non-dry run, compute `playlist_track_ids(playlist_id) − {all spotify_track_id in added}` and add a
`## In playlist, no source` section listing each track (name – artists). The user removes these by hand; the tool never
removes tracks.

## Step 4: Gemini CLI evidence provider (branch `feat/gemini-cli-evidence`)

The user has a Google AI Pro subscription. Its quota applies to the **Gemini CLI** when you sign in with a Google
account, not to the Gemini API. That mirrors how extraction already calls `claude -p` on a subscription.

### ⛔ 4a. Spike first, then report to the user
1. Install: `npm install -g @google/gemini-cli`. The **user** must run `gemini` once interactively and choose
   "Login with Google". Ask them to do it (they can type `! gemini` in Claude Code).
2. Download one video from the collection with the existing `evidence.download_video` into a temp dir. Use a
   list-style video, e.g. `7594687524258254093` (its current on-screen text is a truncated "snoopy: transformer by lou reed |
   spongebob: friends by the beach boys | mordecai: …", so it's a good test of whether Gemini sees the whole list).
3. From **inside that temp dir** (Gemini CLI restricts file access to its working directory), run headless with the video
   referenced via `@`, e.g. `gemini -p "<prompt> @<file>.mp4" --output-format json`. Check the flags against `gemini --help`;
   don't trust this example blindly.
4. Report to the user: does it accept video headless, how long it takes, the output, and whether it uses the
   subscription login. **If video input doesn't work, stop.** Don't fall back to an API key or other providers without the
   user's decision.

### 4b. Implement (only after the user approves the spike)
- `evidence.py`: add `GeminiCliProvider(name="gemini_cli")` with `gather(video_path, hints) -> Evidence`. It runs
  `gemini` via `subprocess` with `cwd=video_path.parent`, a timeout from config (`[evidence] timeout_s`, default 180),
  and an optional `[evidence] model` (omit `-m` if unset). Collect errors into `Evidence.errors`; never raise.
- Prompt: return JSON `{"spoken": ..., "onscreen": ...}`. `spoken` is the creator's own speech only (not lyrics or singing).
  `onscreen` is **all** text shown at any point in the video, verbatim, in order, especially song titles, artist names
  and numbered lists. Include `hints` (caption + attached track/artists) for spelling. Parse defensively (strip code fences).
- Fix `download_video`'s format so it always gets a file with video **and** audio:
  `best[height<=720][vcodec!=none][acodec!=none]/best[vcodec!=none][acodec!=none]`. If the result has no video
  stream, put that in `errors` instead of continuing silently.
- `config.toml`: `[evidence] provider = "gemini_cli"  # gemini_cli | off`.
- **Delete** Groq and dead code: `GroqProvider`, the API-based `GeminiVideoProvider`, `src/fme/frames.py`,
  `src/fme/transcript.py`, their tests, the `groq` dependency and `gemini` extra in `pyproject.toml`, `GROQ_API_KEY`
  in `.env.example`, and the `max_frames` config. Update `README.md` (setup, the "How it works" steps, config).
- Keep `Evidence`, the `evidence` cache table and the `provider` column as they are.

## Step 5: Rerun (with the user)

1. Back up the DB. Reset the 3 videos whose tracks went to "tik tok dump", so they're processed into "for my ears":
   `7383151634542578974`, `7560821809549970743`, `7691515103409179917`. For each: `DELETE FROM findings`,
   `DELETE FROM added`, `DELETE FROM evidence`, and `UPDATE videos SET status='pending', error=NULL` where it matches the video ID.
   (Their `added` rows point to tracks in "tik tok dump", so they're stale for this playlist.)
2. Clear cached Groq evidence so every video is fetched again with Gemini: `DELETE FROM evidence WHERE provider='groq'`.
3. `fme sync --dry-run --limit 3`. Check the output looks sane. Then `fme sync --dry-run` for everything.
4. `fme eval --with-evidence` and report the accuracy (the threshold is 90%).
5. ⛔ Give the user the dry-run output and eval result. **Only run `fme sync` for real when they say so.** Afterwards,
   point them to the new `reports/<date>.md`, especially the review section and "In playlist, no source"
   (known suspects: Hayley Williams "Good Ol' Days" and HOA "I Don't Know Why", whose on-screen text looked like
   spoken captions, not song credits).

## Explicitly out of scope
- Removing tracks from Spotify automatically, or clearing the playlist (the user chose to keep it).
- Touching the "tik tok dump" playlist.
- Replacing Claude for extraction, adding Codex or local Whisper, Shazam, MCP, or `fme review approve`.
- The `feat.` regex, duplicate confidence thresholds, and other cosmetic cleanups not listed above.
