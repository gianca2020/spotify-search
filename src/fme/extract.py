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
attribution — it is what's literally playing in the video and is highly reliable. \
Include it as a recommendation when the creator appears to be featuring or showcasing \
that song (even if the caption is vague or hashtag-heavy). If the caption or transcript \
explicitly name a DIFFERENT song or artist, extract those too — but do not let hashtag \
mentions alone override the playing track.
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
    """Parse LLM output into an ExtractionResult, tolerating code fences."""
    # Strip ```json ... ``` or ``` ... ``` fences
    text = text.strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if m:
        text = m.group(1).strip()
    try:
        data = json.loads(text)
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
