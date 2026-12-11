# fme Extraction & Matching Overhaul — Design Spec

Dec 5, 2026 · @Giancarlo Forero

## Summary and goals

Before the 37-video sync, fme needs four things: reliable evidence (transcript and on-screen text), recommendations that respect the album and artist rules, matching that tolerates informal names, and failures that are recorded and retryable instead of silent.

Scope: the `sync` pipeline in the `spotify-search` repo (`src/fme/`). Shazam stays out of scope (v2). The pipeline runs only when triggered by hand.

**Success criteria for the full run**

- Every processed video ends in exactly one of `done`, `review`, `error`, `skipped`, with a reason stored for anything that isn't `done`.
- No video is lost: any `error` or `pending` video is picked up again on the next `fme sync`.
- `fme eval` on the labeled fixture reaches at least 90% (the threshold the command already enforces), measured with cached evidence.
- No wrong track is added automatically: anything uncertain lands in the review report with its best candidate.
- One run of 37 videos finishes without a crash.

## Current state: findings from the code

The Groq key is already in `.env`. The real blockers are code defects, most of which fail silently. Findings come from reading the repo as of this date.

**What "Gap 1: no Groq key" actually is.** Two defects together. The key sits in `.env`, but nothing loads that file (F1). When the key is loaded, the vision step still fails, because it sends 7 frames where Groq accepts at most 5 (F2). Fixing both is the first step; setting the key again changes nothing.

| # | Finding | Where | Effect |
| --- | --- | --- | --- |
| F1 | Nothing loads `.env`. The file uses `export KEY=…`, and the CLI only reads `os.environ`. | `cli.py` | Groq is off unless you ran `source .env` in that shell. Gap 1 is really this. |
| F2 | Vision sends 7 frames per request. [Groq's vision docs](https://console.groq.com/docs/vision) cap requests at 5 images. | `frames.py` `FrameSampler.sample(n_frames=7)` | Every on-screen text call likely fails. The bare `except` returns `None`, so the CLI just prints "skipped". |
| F3 | `resolve()` never reads `album`, `album_n` or `artist` rules. Album and artist items pass through with the album or band name as the song title. | `rules.py` | "Top 3 hardcore bands" videos fail at matching even with a transcript. |
| F4 | `mark_seen` runs before matching. `--redo` raises "not implemented". | `cli.py`, `db.py` | A failed or empty video is never retried. |
| F5 | `_claude_subprocess` ignores the return code and doesn't catch `TimeoutExpired` (60 s). | `extract.py` | One slow call crashes the whole run, after earlier videos were already written. |
| F6 | `[llm] model` is never passed to `claude -p`. | `extract.py` | The model in config has no effect. |
| F7 | Search uses strict `track:"…" artist:"…"` filters. | `spotify.py` `search_tracks` | Informal titles return no results, so the threshold never comes into play. |
| F8 | The score averages title and artist, using the first artist only. | `match.py` | An empty artist caps the score at 0.5, so the track can't pass 0.85. Featured artists are missed. |
| F9 | Audio and video are each downloaded with yt-dlp separately. Video uses `worstvideo`. | `transcript.py`, `frames.py` | 2 TikTok downloads per video. Low resolution hurts on-screen text reading. |
| F10 | A video where extraction finds nothing gets status `done`. | `cli.py` | Videos with nothing extracted disappear instead of reaching review. |
| F11 | 18 of 47 fixture rows are labeled. `eval` runs on caption and track only. | `tests/fixtures/collection_labeled.csv`, `cli.py eval` | Eval can't show what transcripts add. |

The collection splits into 28 creator-audio videos ("original sound" or the uploader's own audio) and 19 with a real attached track. Those 28 depend on the transcript and on-screen text.

## Media provider: Groq now, Gemini video behind an interface

Decision: put evidence gathering behind a `MediaProvider` interface. Fix and ship Groq first, since it is already written and keyed. Then add a `GeminiVideoProvider` and pick a default by eval score.

**Why the Google AI Pro subscription doesn't settle it.** The subscription's higher limits [apply only in the AI Studio web interface](https://ai.google.dev/gemini-api/docs/google-ai-plans). Gemini API calls from code are billed and managed separately. fme would use a separate API key on the Gemini API free tier, or pay per request, exactly as it would without the subscription.

**Why the code uses Groq today.** The transcription code was adapted from raw-media-parser, which already ran on Groq Whisper. Groq's free tier covers this volume. It was the shortest path, not a judgment against Gemini.

**Why Gemini is still worth adding.** Gemini takes the [whole video as input](https://ai.google.dev/gemini-api/docs/video-understanding), with audio and frames together. That changes the design:

|  | Groq (current) | Gemini video (proposed) |
| --- | --- | --- |
| Calls per video | 2: Whisper for audio, Llama 4 Scout for frames | 1: video in, transcript and on-screen text out as JSON |
| On-screen text | 5 sampled frames at most per request | Whole video, so short overlays aren't missed |
| Speech vs music | Whisper invents lyrics or filler on music-only audio | Can be asked to separate spoken words from song lyrics |
| Local work | yt-dlp plus ffmpeg audio extraction and frame sampling | yt-dlp only, then an upload or an inline file under 20 MB |
| Cost for 47 videos | Free tier | Free tier, with a separate key from AI Studio |
| Code status | Written, needs F1, F2 and F9 fixed | New module |

**Interface** (`src/fme/evidence.py`)

```python
class Evidence(BaseModel):
    transcript: str = ""
    onscreen: str = ""
    provider: str
    errors: list[str] = []

class MediaProvider(Protocol):
    name: str
    def gather(self, video_path: Path, hints: str) -> Evidence: ...
```

`hints` carries the caption, @mentions and attached artists, so either provider can spell band names correctly. Config picks the provider: `[evidence] provider = "groq" | "gemini"`, with the API keys in `GROQ_API_KEY` and `GEMINI_API_KEY`.

The Claude extraction step stays as it is in both cases. A later option is to have Gemini extract recommendations directly. Keeping evidence and extraction separate means the cache and eval work the same way for either provider.

## Architecture

Each video goes through one download and one evidence step whose output is cached. Every outcome is written to SQLite, so a failure is stored and retried instead of lost.

&#91;embedded content: fme sync pipeline · one video, 8 steps, 2 outcomes\]

A failure at any step sets the video to `error` with a reason, and the next `sync` picks it up again. Videos classified as `not_music_rec` end as `skipped`.

**Module changes**

| Module | Change |
| --- | --- |
| `evidence.py` | New. `MediaProvider`, `Evidence`, `GroqProvider`, `GeminiVideoProvider`, single download |
| `transcript.py`, `frames.py` | Become helpers used by `GroqProvider` (Whisper call, vision call). Download code removed. |
| `extract.py` | Hardened subprocess, `ExtractionError`, new prompt |
| `rules.py` | Album and artist rules implemented |
| `spotify.py` | Artist and album methods, tiered search |
| `match.py` | `rapidfuzz` scoring, `MatchResult`, review band |
| `db.py` | `evidence` table, retry-aware `unseen_videos`, `reset_video` |
| `cli.py` | `load_dotenv`, per-video error handling, `--redo`, `--refetch`, `eval --with-evidence` |
| `report.py` | Sections for added, review and errors |

## Component specs

Each component lists the file, the change, and how to tell it's done.

### Env and config (`cli.py`, `pyproject.toml`, `config.toml`)

- Add the `python-dotenv` dependency. Call `load_dotenv()` at the top of `main()`; it accepts the `export` prefix.
- At the start of `sync`, print `evidence: groq | gemini | off` and the LLM model.
- New config keys:

```toml
[evidence]
provider = "groq"        # groq | gemini | off
max_frames = 5

[llm]
model = "sonnet"
timeout_s = 120

[review]
min_match_score = 0.85   # add automatically at or above this
review_floor = 0.70      # below this, no candidate is shown
```

### Evidence gathering (new `evidence.py`, replacing the fetch code in `transcript.py` and `frames.py`)

- Download each video once with yt-dlp using `best[height<=720][ext=mp4]/best`, into a per-video temp directory.
- **Groq provider:**
  - Audio: `ffmpeg -vn -ac 1 -ar 16000` to mp3, then Whisper `whisper-large-v3-turbo` with `prompt=hints` and `response_format="verbose_json"`. Drop segments with a high `no_speech_prob`.
  - Frames: `max_frames` frames (5 at most) from the same file, at 720 px width, sent in one vision call.
  - Build both Groq clients with `max_retries=5`.
- **Gemini provider:** send the mp4 inline if it's under 20 MB, otherwise through the Files API. One prompt returns JSON with `spoken` (the creator's speech only), `lyrics_heard` (yes or no) and `onscreen` (text overlays).
- Return `Evidence`, collecting errors instead of raising. Cache the result (see DB).

### Extraction (`extract.py`)

- `_claude_subprocess`:
  - Send the prompt on stdin and pass `--model`.
  - Use the timeout from config.
  - Raise `ExtractionError` on a non-zero exit or a timeout.
- If `parse_llm_response` fails, raise `ExtractionError` instead of returning `unknown`. The video then becomes `error`, not `done`.
- Prompt changes:
  - **Caption conventions.** `artist - title` lines and numbered lists are recommendations. @mentions are often artist accounts: strip the @ and split run-together handles (`@porcelainboyclub` becomes "porcelain boy"). Hashtags are genres unless something else in the video names them as an artist. Loose names at the end of a caption are "sounds like" comparisons, not recommendations.
  - **Lyrics.** Transcript text may be song lyrics from background audio, and lyrics aren't recommendations.
  - **Confidence scale.** 0.9 when artist and title are both written out, 0.6 when inferred from an @mention or speech, 0.3 for a guess.
  - **No invented titles.** When only an artist is named, use `kind: artist` and leave the title empty.
  - **Examples.** 3 examples from the labeled fixture: a caption list, a voiceover, and a vague caption that returns no items.
- Leave the fallback for a real attached track unchanged.

### Rules (`rules.py`)

- `TrackQuery` gets `kind` values `song | album | artist` and an optional `n`.
- `album` rule: `top_n` gives `n=album_n`. `full` means all tracks. `review` sends it to the report. `skip` drops it.
- `artist` rule: `top_track` gives `n=1`. `review` and `skip` work as above.
- Covers stay as they are: with `original`, the query uses `original_artist`.

### Spotify client (`spotify.py`)

- New methods:
  - `search_artist(name)` returns the id and name of up to 5 artists.
  - `artist_top_tracks(artist_id, n)`.
  - `search_album(title, artist)`.
  - `album_tracks(album_id, n)` returns up to `n` tracks, ordered by popularity when available, otherwise in album order.
- `search_tracks` searches in tiers and collects up to 20 results with duplicates removed:
  1. Strict `track:"t" artist:"a"`.
  2. Free text `"a t"`.
  3. Title only, when the artist is empty.
- Return all artist names for each track, not just the first.
- Check that `artist_top_tracks` works for this app in Spotify's development mode before building on it.

### Matching (`match.py`)

- Add the `rapidfuzz` dependency.
- Title score: the higher of `token_set_ratio` and `partial_ratio` on the normalized strings.
- Artist score: the best match against any of the track's artists.
- Combined: `0.6 × title + 0.4 × artist`. When the artist is empty, use the title score alone, with the threshold raised to 0.92.
- `normalize()`: strip accents with `unicodedata` and fix `feat.` so the whole featured-artist list is removed.
- `find_match` returns `MatchResult(track_id, score, candidate_name, candidate_artist)`:
  - At or above `min_match_score`: add.
  - Between `review_floor` and `min_match_score`: review, showing the candidate.
  - Below `review_floor`: review with "no match".
- Artist and album queries match on the artist or album name, at 0.90.

### Database (`db.py`)

- New table:

```sql
CREATE TABLE IF NOT EXISTS evidence (
  video_id   TEXT PRIMARY KEY REFERENCES videos(id),
  provider   TEXT NOT NULL,
  transcript TEXT,
  onscreen   TEXT,
  errors     TEXT,      -- JSON list
  fetched_at TEXT NOT NULL
);
```

- `unseen_videos` treats only `done`, `review` and `skipped` as finished. `pending` and `error` are retried.
- New methods: `get_evidence`, `save_evidence`, and `reset_video(id)`, which deletes findings and sets status to `pending`.

### CLI (`cli.py`)

- Wrap each video in try/except. On failure call `update_status(id, "error", reason)` and continue with the next video.
- Implement `--redo <id>` through `reset_video`. Add `--refetch` to ignore cached evidence.
- `--dry-run` gathers and caches evidence and runs extraction, without writing to Spotify or setting statuses.
- Status rules:
  - `not_music_rec` gives `skipped`.
  - Nothing extracted gives `review`, reason `nothing_extracted`.
  - At least one track added gives `done`.
- `eval` gets `--with-evidence`, which reads cached evidence for each fixture row.

### Report (`report.py`)

- One section each for added, review and errors.
- Review rows show the candidate ("did you mean X — Y, 0.78"), the evidence quote, and the video link.
- The summary line counts each status.

## Error handling, retries and caching

Rule: a failure in one video never stops the run. It is stored with a reason and retried on the next `sync`.

| Status | Set when | Retried on next sync |
| --- | --- | --- |
| `pending` | The video was inserted but processing didn't finish (crash or Ctrl-C) | Yes |
| `error` | Download, extraction or a Spotify call failed. `videos.error` holds the reason. | Yes |
| `done` | At least one track was added, or every match was already in the playlist | No |
| `review` | Nothing was extracted, or matches fell below `min_match_score` | No; `--redo <id>` reruns it |
| `skipped` | Extraction returned `not_music_rec` | No; `--redo <id>` reruns it |

**Partial evidence is acceptable.** If the transcript fails but the frames succeed, extraction runs on what exists and the error is noted in `evidence.errors`. Only a failed download or a failed extraction makes the video `error`.

**Rate limits**

- Groq: `max_retries=5` on both clients, so the SDK backs off on 429 responses.
- Gemini: retry 429 `RESOURCE_EXHAUSTED` with exponential backoff, at most 5 tries.
- TikTok: a 1–2 s pause between downloads. Spotify: keep the existing handling in `SpotifyClient._request`.

**Caching.** Evidence is cached per video in the `evidence` table and reused unless `--refetch` is passed. Prompt changes then cost only Claude calls, and `eval --with-evidence` can be rerun as often as needed.

**Ordering inside a video.** Gather evidence, then extract, then match, then add to Spotify, then save findings and status in one transaction. If the add succeeds but the save fails, the next run sees the tracks in `existing_track_ids` and doesn't add them twice.

## Testing and eval

Unit tests use the fakes the code already accepts (`llm_fn`, `client`, `ydl_class`, `sample_fn`). Network checks happen only in the eval and a dry run.

**New or changed unit tests**

| File | Case |
| --- | --- |
| `test_cli.py` | `load_dotenv` makes `GROQ_API_KEY` from a fake `.env` visible to `sync` |
| `test_frames.py` | Never more than `max_frames` images in one vision request |
| `test_extract.py` | Timeout, non-zero exit and bad JSON raise `ExtractionError` |
| `test_extract.py` | The prompt contains the caption-convention, lyrics and confidence-scale text |
| `test_rules.py` | Album with `top_n`, `n=2` gives one album query with `n=2`; artist with `top_track` gives `n=1`; `skip` and `review` work for both |
| `test_match.py` | "cd-r" matches "CD-R"; partial titles; accented names; empty artist uses title only; scores in the 0.70–0.85 band go to review |
| `test_db.py` | `error` and `pending` videos come back from `unseen_videos`; `reset_video` clears findings; evidence round-trips |
| `test_cli.py` | A crash in video 2 of 3 leaves video 2 as `error`, and videos 1 and 3 are processed |
| `test_evidence.py` (new) | Both providers parse fake responses into `Evidence`; partial failures land in `errors` |

**Eval with evidence.** `fme eval --with-evidence` reads cached evidence for each fixture row. Rows without a cache entry run on caption and track only, and the output says how many rows had evidence.

The fixture has 18 labeled rows out of 47. That is enough to compare prompt versions and the two providers. Labeling more is optional.

**Acceptance gates**

1. `pytest` passes.
2. `fme eval --with-evidence` scores at least 90% on the labeled rows.
3. A `--dry-run --limit 5` shows non-empty transcript or on-screen text for at least 3 of 5 creator-audio videos.
4. A real `--limit 10` run adds no track you'd call wrong in the report.

## Rollout and open questions

Build in five milestones, in order. Each ends with its tests passing. The 37-video run happens only after milestone 5.

1. **Safe to run** (F1, F4, F5, F6, F10). Load `.env`, add the status model and per-video try/except, implement `--redo`, harden the Claude call. Fixes a crash or lost video on a run of any size.
2. **Evidence that works** (F2, F9). Add `evidence.py` with the Groq provider, a single download, the 5-frame cap and the evidence cache. Gate: dry run on 5 creator-audio videos.
3. **Rules and Spotify** (F3, F7). Album and artist rules, the new Spotify methods, tiered search. Check top-tracks in development mode first.
4. **Prompt and matching** (F8). Prompt changes, `rapidfuzz` scoring, the review band, `eval --with-evidence`. Gate: at least 90% on the labeled rows.
5. **Gemini provider (optional)**. Add `GeminiVideoProvider`, run eval with each provider, and set the default to the higher score.

Then run the sync:

1. Back up `data/fme.db`.
2. `fme sync --dry-run --limit 5`.
3. `fme sync --limit 10`, then check the report.
4. `fme sync` for the rest.

**Open questions**

- [ ] Is Gemini's free-tier quota enough for 47 videos in one run? Check the limits shown in AI Studio for the chosen model.
- [ ] Does `artist_top_tracks` work for this Spotify app in development mode?
- [ ] For `album = top_n`: "top" by Spotify popularity, or the first `n` tracks of the album, if popularity isn't returned?
- [ ] Should the 0.70–0.85 review band stay fixed, or be tuned once eval results are in?
