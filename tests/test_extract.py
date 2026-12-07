"""Unit tests for extraction logic — no LLM calls, no network."""
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from fme.extract import (
    ExtractionError,
    ExtractionItem,
    ExtractionResult,
    _claude_subprocess,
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

def test_parse_llm_response_invalid_raises_extraction_error():
    with pytest.raises(ExtractionError):
        parse_llm_response("not json at all")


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


# ---------------------------------------------------------------------------
# ExtractionError — hardened subprocess and bad JSON
# ---------------------------------------------------------------------------

def test_claude_subprocess_timeout_raises_extraction_error():
    with patch("fme.extract.subprocess.run", side_effect=subprocess.TimeoutExpired("claude", 60)):
        with pytest.raises(ExtractionError):
            _claude_subprocess("prompt")


def test_claude_subprocess_nonzero_exit_raises_extraction_error():
    mock_result = MagicMock()
    mock_result.returncode = 1
    mock_result.stderr = "some error"
    with patch("fme.extract.subprocess.run", return_value=mock_result):
        with pytest.raises(ExtractionError):
            _claude_subprocess("prompt")


def test_extract_bad_json_raises_extraction_error():
    with pytest.raises(ExtractionError):
        extract(
            description="test",
            track="track",
            artists=[],
            llm_fn=lambda p: "this is not json",
        )


def test_extract_model_is_passed_to_subprocess():
    """The --model flag reaches the subprocess args; prompt goes via stdin."""
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        m = MagicMock()
        m.returncode = 0
        m.stdout = '{"video_type": "not_music_rec", "items": []}'
        return m

    with patch("fme.extract.subprocess.run", fake_run):
        extract(description="x", track="", artists=[], model="claude-haiku-4-5-20251001")

    assert "--model" in captured["args"]
    assert "claude-haiku-4-5-20251001" in captured["args"]
    # prompt must arrive via stdin, not as a positional argv element
    assert captured["kwargs"].get("input") is not None
    assert not any(a.startswith("{") for a in captured["args"])


# ---------------------------------------------------------------------------
# Creator-audio items dropped from LLM output
# ---------------------------------------------------------------------------

def _llm_returning(items: list[dict]):
    import json

    def fn(_prompt: str) -> str:
        return json.dumps({"video_type": "song_list", "items": items})

    return fn


def _item(kind: str, artist: str, title: str) -> dict:
    return {
        "kind": kind, "artist": artist, "title": title,
        "evidence": [{"source": "caption", "quote": "x"}], "confidence": 0.9,
    }


def test_extract_drops_original_sound_songs():
    items = [
        _item("song", "Daily_Music231", "original sound"),
        _item("song", "BAILEE", "Original Sound - BAILEE"),
        _item("song", "Moby Grape", "Omaha"),
    ]
    result = extract("d", "", [], llm_fn=_llm_returning(items))

    assert [i.title for i in result.items] == ["Omaha"]


def test_extract_keeps_artist_items_with_empty_title():
    items = [_item("artist", "Moby Grape", ""), _item("album", "Beach House", "Depression Cherry")]
    result = extract("d", "", [], llm_fn=_llm_returning(items))

    assert [i.kind for i in result.items] == ["artist", "album"]


def test_extract_coerces_null_title_and_artist_to_empty_string():
    """Claude returns "title": null for artist items; that must not fail the whole video."""
    items = [
        {"kind": "artist", "artist": "Bebu Silvetti", "title": None,
         "evidence": [{"source": "transcript", "quote": "x"}], "confidence": 0.9},
        {"kind": "song", "artist": None, "title": "Hands Tied",
         "evidence": [{"source": "transcript", "quote": "x"}], "confidence": 0.9},
    ]

    result = extract("d", "", [], llm_fn=_llm_returning(items))

    assert [(i.artist, i.title) for i in result.items] == [("Bebu Silvetti", ""), ("", "Hands Tied")]
