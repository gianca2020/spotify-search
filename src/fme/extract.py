"""LLM-based extraction of music recommendations from TikTok video evidence."""
from __future__ import annotations

import json
import re
import subprocess
from typing import Any, Callable

from pydantic import BaseModel, field_validator


class ExtractionError(Exception):
    """Raised when Claude subprocess fails or returns unparseable output."""


_CREATOR_AUDIO_PHRASES = (
    "original sound",
    "origineel geluid",
    "オリジナル楽曲",
    "son original",
    "sonido original",
    "suono originale",
    "son original",
)

_EXTRACTION_PROMPT = """\
You are extracting music recommendations from a TikTok video.

Caption: {description}
{transcript_section}{onscreen_section}Attached track: {track}
Attached artists: {artists}

Extract what the creator is recommending. The attached track is TikTok's audio \
attribution and is often just background music under a talking video. Only extract it \
if the creator explicitly names or discusses that song; if the caption, transcript or \
on-screen text recommend anything, ignore the attached track.
When you quote from the transcript, use source "transcript".
When you quote text visible on screen, use source "onscreen".

Reply with ONLY valid JSON (no markdown) in this exact shape:
{{
  "video_type": "song_feature|song_list|album_rec|artist_rec|not_music_rec|unknown",
  "items": [
    {{
      "kind": "song|album|artist",
      "artist": "...",
      "title": "...",
      "is_cover": false,
      "original_artist": null,
      "evidence": [{{"source": "caption|transcript|onscreen|track", "quote": "..."}}],
      "confidence": 0.9
    }}
  ]
}}

If no music recommendation, return: {{"video_type": "not_music_rec", "items": []}}
"""


class EvidenceItem(BaseModel):
    source: str
    quote: str


class ExtractionItem(BaseModel):
    kind: str
    artist: str
    title: str
    is_cover: bool = False
    original_artist: str | None = None
    evidence: list[EvidenceItem] = []
    confidence: float = 0.0

    @field_validator("evidence", mode="before")
    @classmethod
    def _coerce_evidence(cls, v: Any) -> Any:
        return v or []

    @field_validator("title", "artist", mode="before")
    @classmethod
    def _coerce_null_text(cls, v: Any) -> Any:
        # The LLM returns null for the title of artist items (and sometimes the artist).
        return "" if v is None else v


class ExtractionResult(BaseModel):
    video_type: str
    items: list[ExtractionItem] = []

    @field_validator("items", mode="before")
    @classmethod
    def _coerce_items(cls, v: Any) -> Any:
        return v or []


def _has_creator_evidence(item: ExtractionItem) -> bool:
    """True if any evidence comes from something the creator wrote or said (not the track)."""
    return any(ev.source in ("caption", "transcript", "onscreen") for ev in item.evidence)


_ARTIST_MATCH_THRESHOLD = 0.85


def _same_artist(a: str, b: str) -> bool:
    from fme.match import name_score  # lazy: match -> rules -> extract
    return bool(a and b) and name_score(a, b) >= _ARTIST_MATCH_THRESHOLD


_MIN_TEXT_ARTIST_LEN = 5  # shorter names ("Fine", "War") are too often ordinary words


def _artist_in_text(artist: str, texts: list[str]) -> bool:
    """True if `artist` appears as a whole word/phrase in any text, after normalize()."""
    from fme.match import normalize
    name = " ".join(normalize(artist).split())
    if len(name) < _MIN_TEXT_ARTIST_LEN:
        return False
    pattern = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)")
    return any(pattern.search(" ".join(normalize(t).split())) for t in texts if t)


def _track_artist_named(
    artists: list[str], items: list[ExtractionItem], texts: list[str]
) -> bool:
    """True if an attached artist matches a creator-evidenced item's artist or is named in the text."""
    return any(
        any(_same_artist(item.artist, a) for item in items if _has_creator_evidence(item))
        or _artist_in_text(a, texts)
        for a in artists
    )


def _song_present(items: list[ExtractionItem], artists: list[str], track: str) -> bool:
    from fme.match import name_score
    return any(
        item.kind == "song"
        and name_score(item.title, track) >= _ARTIST_MATCH_THRESHOLD
        and any(_same_artist(item.artist, a) for a in artists)
        for item in items
    )


def is_creator_audio(track: str, uploader: str) -> bool:
    """Return True if the track is the creator's own audio (not a real song)."""
    if not track:
        return True
    t = track.lower().strip()
    for phrase in _CREATOR_AUDIO_PHRASES:
        if phrase in t:
            return True
    # "track name - uploader_username" pattern
    if uploader and uploader.lower() in t:
        return True
    return False


def parse_llm_response(text: str) -> ExtractionResult:
    """Parse LLM output into an ExtractionResult, tolerating code fences and surrounding text."""
    # Strip ```json ... ``` or ``` ... ``` fences
    text = text.strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if m:
        text = m.group(1).strip()
    try:
        # Decode the first JSON object and ignore any text before or after it.
        start = text.find("{")
        data, _ = json.JSONDecoder().raw_decode(text[start:] if start >= 0 else text)
        return ExtractionResult.model_validate(data)
    except Exception as exc:
        raise ExtractionError(f"unparseable LLM response: {exc}") from exc


def _claude_subprocess(prompt: str, model: str = "sonnet", timeout_s: int = 60) -> str:
    try:
        result = subprocess.run(
            ["claude", "-p", "--model", model],
            input=prompt,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired as exc:
        raise ExtractionError(f"claude timed out after {timeout_s}s") from exc
    if result.returncode != 0:
        raise ExtractionError(
            f"claude exited {result.returncode}: {result.stderr[:200]}"
        )
    return result.stdout


def extract(
    description: str,
    track: str,
    artists: list[str],
    uploader: str = "",
    transcript: str = "",
    onscreen_text: str = "",
    *,
    llm_fn: Callable[[str], str] | None = None,
    model: str = "sonnet",
    timeout_s: int = 60,
    min_confidence: float = 0.3,
) -> ExtractionResult:
    """Extract music recommendations from caption, transcript, on-screen text, and track metadata."""
    if llm_fn is None:
        def llm_fn(prompt: str) -> str:  # type: ignore[misc]
            return _claude_subprocess(prompt, model=model, timeout_s=timeout_s)

    transcript_section = f"Transcript/voiceover: {transcript}\n" if transcript else ""
    onscreen_section = f"On-screen text: {onscreen_text}\n" if onscreen_text else ""
    prompt = _EXTRACTION_PROMPT.format(
        description=description or "(empty)",
        transcript_section=transcript_section,
        onscreen_section=onscreen_section,
        track=track or "(none)",
        artists=", ".join(artists) if artists else "(none)",
    )
    raw = llm_fn(prompt)
    result = parse_llm_response(raw)

    # Drop songs that are really the creator's own audio ("original sound" etc.).
    # Not is_creator_audio(): it returns True for an empty title, which artist items have.
    result.items = [
        i for i in result.items
        if not (i.kind == "song" and any(p in i.title.lower() for p in _CREATOR_AUDIO_PHRASES))
    ]

    # Drop low-confidence items (keep those with no evidence only if confidence is reasonable)
    result.items = [i for i in result.items if i.confidence >= min_confidence and i.evidence]

    # The attached track is often background music, so never trust an item backed only by it.
    result.items = [i for i in result.items if _has_creator_evidence(i)]

    # But when the creator names the track's artist, the background song is usually that
    # artist's showcase: add the attached track back (the LLM may have omitted it).
    if (
        result.items
        and track
        and not is_creator_audio(track, uploader)
        and _track_artist_named(artists, result.items, [description, transcript, onscreen_text])
        and not _song_present(result.items, artists, track)
    ):
        result.items.append(ExtractionItem(
            kind="song",
            artist=artists[0],
            title=track,
            evidence=[EvidenceItem(source="track", quote=track)],
            confidence=0.6,
        ))

    # Fallback: if LLM found nothing AND the track is a real song → treat as "song I liked"
    if not result.items and track and not is_creator_audio(track, uploader):
        artists_str = artists[0] if artists else ""
        result = ExtractionResult(
            video_type="song_feature",
            items=[
                ExtractionItem(
                    kind="song",
                    artist=artists_str,
                    title=track,
                    evidence=[EvidenceItem(source="track", quote=track)],
                    confidence=0.6,
                )
            ],
        )

    return result
