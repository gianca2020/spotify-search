"""Unit tests for extraction logic — no LLM calls, no network."""
import pytest

from fme.extract import (
    ExtractionItem,
    ExtractionResult,
    extract,
    is_creator_audio,
    parse_llm_response,
)

# ---------------------------------------------------------------------------
# is_creator_audio
# ---------------------------------------------------------------------------

def test_creator_audio_original_sound():
    assert is_creator_audio("original sound", "someuser") is True

def test_creator_audio_localized():
    assert is_creator_audio("origineel geluid", "someuser") is True

def test_creator_audio_uploader_match():
    assert is_creator_audio("cool track - artist123", "artist123") is True

def test_creator_audio_real_track():
    assert is_creator_audio("Fade Into You", "Mazzy Star") is False

def test_creator_audio_real_track_with_different_uploader():
    assert is_creator_audio("The Rat", "somerandomperson") is False


# ---------------------------------------------------------------------------
# parse_llm_response
# ---------------------------------------------------------------------------

VALID_JSON = """\
```json
{"video_type": "song_feature", "items": [{"kind": "song", "artist": "Mazzy Star", "title": "Fade Into You", "is_cover": false, "original_artist": null, "evidence": [{"source": "caption", "quote": "Fade Into You"}], "confidence": 0.95}]}
```
"""

def test_parse_llm_response_strips_fences():
    result = parse_llm_response(VALID_JSON)
    assert isinstance(result, ExtractionResult)
    assert result.video_type == "song_feature"
    assert len(result.items) == 1
    assert result.items[0].artist == "Mazzy Star"

def test_parse_llm_response_bare_json():
    bare = '{"video_type": "not_music_rec", "items": []}'
    result = parse_llm_response(bare)
    assert result.video_type == "not_music_rec"
    assert result.items == []

def test_parse_llm_response_invalid_returns_unknown():
    result = parse_llm_response("not json at all")
    assert result.video_type == "unknown"
    assert result.items == []


# ---------------------------------------------------------------------------
# extract — with injected fake LLM
# ---------------------------------------------------------------------------

def _fake_llm_song(prompt: str) -> str:
    return '{"video_type": "song_feature", "items": [{"kind": "song", "artist": "The Walkmen", "title": "The Rat", "is_cover": false, "original_artist": null, "evidence": [{"source": "caption", "quote": "The Rat"}], "confidence": 0.9}]}'


def _fake_llm_empty(prompt: str) -> str:
    return '{"video_type": "not_music_rec", "items": []}'


def test_extract_uses_injected_llm():
    result = extract(
        description="The Rat by The Walkmen is so good",
        track="original sound",
        artists=["someuser"],
        uploader="someuser",
        llm_fn=_fake_llm_song,
    )
    assert result.video_type == "song_feature"
    assert result.items[0].title == "The Rat"


def test_extract_track_fallback_when_no_llm_findings():
    result = extract(
        description="just a vibe",
        track="Fade Into You",
        artists=["Mazzy Star"],
        uploader="differentuser",
        llm_fn=_fake_llm_empty,
    )
    assert result.video_type == "song_feature"
    assert len(result.items) == 1
    assert result.items[0].title == "Fade Into You"
    assert result.items[0].evidence[0].source == "track"


def test_extract_no_fallback_when_creator_audio():
    result = extract(
        description="just a vibe",
        track="original sound",
        artists=["someuser"],
        uploader="someuser",
        llm_fn=_fake_llm_empty,
    )
    assert result.video_type == "not_music_rec"
    assert result.items == []


def test_extract_track_ignored_when_llm_found_something():
    result = extract(
        description="The Rat by The Walkmen",
        track="Fade Into You",
        artists=["Mazzy Star"],
        uploader="differentuser",
        llm_fn=_fake_llm_song,
    )
    # LLM found something → track is NOT used as fallback
    assert all(item.title != "Fade Into You" for item in result.items)
