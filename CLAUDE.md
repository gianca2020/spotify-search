# fme

Personal tool: syncs my TikTok "For my ears" collection to a Spotify playlist. Only I use it, so keep it simple (SQLite, CLI, no hosting).

## Pull requests

- One change per PR, ideally under ~300 changed lines (tests included).
- If a task is bigger, split it into stacked PRs and tell me the split before writing code.
- Plans list numbered steps, one PR per step.
- Before opening a PR, run `pytest -q`. If the change touches prompts, extraction or matching, also run `fme eval --with-evidence` and report the result.

## Tests

- Tests must not make real network or subprocess calls (yt-dlp, `claude`, `agy`, Spotify). Mock them.
- Don't relabel fixture rows to make the eval pass; explain any label change in the PR.
