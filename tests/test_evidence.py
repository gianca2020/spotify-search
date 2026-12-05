"""Tests for evidence.py using fake Groq clients — no network, no downloads."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from fme.evidence import Evidence, GroqProvider, GeminiVideoProvider


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

def _audio_client(text: str = "hello world", segments=None) -> MagicMock:
    client = MagicMock()
    resp = MagicMock()
    resp.text = text
    resp.segments = segments or []
    client.audio.transcriptions.create.return_value = resp
    return client


def _vision_client(text: str = "FADE INTO YOU") -> MagicMock:
    client = MagicMock()
    choice = MagicMock()
    choice.message.content = text
    client.chat.completions.create.return_value = MagicMock(choices=[choice])
    return client


def _sample_fn(n: int):
    """Return a sample_fn that creates n fake .jpg files and returns their paths."""
    def fn(video_path: Path, dest_dir: Path, n_frames: int) -> list[Path]:
        dest_dir.mkdir(parents=True, exist_ok=True)
        paths = []
        for i in range(n):
            p = dest_dir / f"frame_{i:03d}.jpg"
            p.write_bytes(b"fake-jpeg")
            paths.append(p)
        return paths
    return fn


# ---------------------------------------------------------------------------
# Evidence model
# ---------------------------------------------------------------------------

def test_evidence_defaults():
    ev = Evidence(provider="groq")
    assert ev.transcript == ""
    assert ev.onscreen == ""
    assert ev.errors == []


# ---------------------------------------------------------------------------
# GroqProvider.gather — happy path
# ---------------------------------------------------------------------------

def test_groq_provider_returns_transcript_and_onscreen():
    provider = GroqProvider(
        api_key="fake",
        groq_audio_client=_audio_client("test transcript"),
        groq_vision_client=_vision_client("on-screen text"),
        sample_fn=_sample_fn(2),
    )
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        with patch("fme.evidence.subprocess.run"):
            evidence = provider.gather(Path(f.name), hints="test hints")

    assert evidence.provider == "groq"
    assert evidence.transcript == "test transcript"
    assert evidence.onscreen == "on-screen text"
    assert evidence.errors == []


def test_groq_provider_passes_hints_to_whisper():
    audio_client = _audio_client("transcript")
    provider = GroqProvider(
        api_key="fake",
        groq_audio_client=audio_client,
        groq_vision_client=_vision_client(),
        sample_fn=_sample_fn(1),
    )
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        with patch("fme.evidence.subprocess.run"):
            provider.gather(Path(f.name), hints="artist song title")

    call_kwargs = audio_client.audio.transcriptions.create.call_args[1]
    assert call_kwargs.get("prompt") == "artist song title"


# ---------------------------------------------------------------------------
# GroqProvider.gather — max_frames cap (F2 fix)
# ---------------------------------------------------------------------------

def test_groq_provider_max_frames_cap_limits_vision_images():
    """Vision API must never receive more images than max_frames."""
    img_counts: list[int] = []

    def capturing_vision_create(**kwargs):
        messages = kwargs.get("messages", [])
        content = messages[0].get("content", []) if messages else []
        img_counts.append(sum(1 for c in content if c.get("type") == "image_url"))
        choice = MagicMock()
        choice.message.content = "text"
        return MagicMock(choices=[choice])

    vision_client = MagicMock()
    vision_client.chat.completions.create.side_effect = capturing_vision_create

    # sample_fn returns 10 frames, but max_frames=3
    provider = GroqProvider(
        api_key="fake",
        max_frames=3,
        groq_audio_client=_audio_client(),
        groq_vision_client=vision_client,
        sample_fn=_sample_fn(10),
    )
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        with patch("fme.evidence.subprocess.run"):
            provider.gather(Path(f.name))

    assert img_counts, "vision was never called"
    assert max(img_counts) <= 3


def test_groq_provider_max_frames_capped_at_5():
    """max_frames > 5 is silently clamped to 5."""
    provider = GroqProvider(api_key="fake", max_frames=99)
    assert provider._max_frames == 5


# ---------------------------------------------------------------------------
# GroqProvider.gather — partial failures stay in Evidence.errors
# ---------------------------------------------------------------------------

def test_groq_provider_audio_error_captured_not_raised():
    """Audio crash → errors list; onscreen still returned."""
    audio_client = MagicMock()
    audio_client.audio.transcriptions.create.side_effect = RuntimeError("audio boom")

    provider = GroqProvider(
        api_key="fake",
        groq_audio_client=audio_client,
        groq_vision_client=_vision_client("some text"),
        sample_fn=_sample_fn(2),
    )
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        with patch("fme.evidence.subprocess.run"):
            evidence = provider.gather(Path(f.name))

    assert evidence.transcript == ""
    assert evidence.onscreen == "some text"
    assert len(evidence.errors) == 1
    assert "transcript" in evidence.errors[0]


def test_groq_provider_vision_error_captured_not_raised():
    """Vision crash → errors list; transcript still returned."""
    vision_client = MagicMock()
    vision_client.chat.completions.create.side_effect = RuntimeError("vision boom")

    provider = GroqProvider(
        api_key="fake",
        groq_audio_client=_audio_client("hello"),
        groq_vision_client=vision_client,
        sample_fn=_sample_fn(2),
    )
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        with patch("fme.evidence.subprocess.run"):
            evidence = provider.gather(Path(f.name))

    assert evidence.transcript == "hello"
    assert evidence.onscreen == ""
    assert len(evidence.errors) == 1
    assert "onscreen" in evidence.errors[0]


def test_groq_provider_both_errors_returns_empty_evidence():
    """Both failures → errors list with 2 entries, transcript and onscreen empty."""
    audio_client = MagicMock()
    audio_client.audio.transcriptions.create.side_effect = RuntimeError("a")
    vision_client = MagicMock()
    vision_client.chat.completions.create.side_effect = RuntimeError("v")

    provider = GroqProvider(
        api_key="fake",
        groq_audio_client=audio_client,
        groq_vision_client=vision_client,
        sample_fn=_sample_fn(1),
    )
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        with patch("fme.evidence.subprocess.run"):
            evidence = provider.gather(Path(f.name))

    assert evidence.transcript == ""
    assert evidence.onscreen == ""
    assert len(evidence.errors) == 2


# ---------------------------------------------------------------------------
# Whisper no_speech_prob segment filtering
# ---------------------------------------------------------------------------

def test_groq_provider_filters_high_no_speech_segments():
    """Segments with no_speech_prob >= 0.8 are dropped."""
    segments = [
        {"text": "keep this", "no_speech_prob": 0.1},
        {"text": "drop this", "no_speech_prob": 0.9},
    ]
    provider = GroqProvider(
        api_key="fake",
        groq_audio_client=_audio_client("fallback", segments=segments),
        groq_vision_client=_vision_client(),
        sample_fn=_sample_fn(1),
    )
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        with patch("fme.evidence.subprocess.run"):
            evidence = provider.gather(Path(f.name))

    assert "keep this" in evidence.transcript
    assert "drop this" not in evidence.transcript


# ---------------------------------------------------------------------------
# GeminiVideoProvider
# ---------------------------------------------------------------------------

def _gemini_model(response_text: str) -> MagicMock:
    """Fake GenerativeModel."""
    model = MagicMock()
    response = MagicMock()
    response.text = response_text
    model.generate_content.return_value = response
    return model


def test_gemini_provider_defaults():
    model = _gemini_model(json.dumps({"spoken": "", "lyrics_heard": "no", "onscreen": ""}))
    provider = GeminiVideoProvider("key", gemini_model=model)
    assert provider.name == "gemini"


def test_gemini_provider_happy_path(tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"x" * 100)

    model = _gemini_model(json.dumps({
        "spoken": "this song is incredible",
        "lyrics_heard": "no",
        "onscreen": "Fade Into You - Mazzy Star",
    }))
    provider = GeminiVideoProvider("key", gemini_model=model)
    ev = provider.gather(video, hints="mazzy star")

    assert ev.transcript == "this song is incredible"
    assert ev.onscreen == "Fade Into You - Mazzy Star"
    assert ev.provider == "gemini"
    assert ev.errors == []


def test_gemini_provider_error_returns_evidence_with_errors(tmp_path):
    """API crash → Evidence with errors list, empty transcript."""
    video = tmp_path / "video.mp4"
    video.write_bytes(b"x" * 100)

    model = MagicMock()
    model.generate_content.side_effect = Exception("API error")

    provider = GeminiVideoProvider("key", gemini_model=model)
    ev = provider.gather(video)

    assert ev.errors != []
    assert ev.transcript == ""
    assert ev.provider == "gemini"


def test_gemini_provider_retries_on_resource_exhausted(tmp_path):
    """RESOURCE_EXHAUSTED → retried; second attempt succeeds."""
    video = tmp_path / "video.mp4"
    video.write_bytes(b"x" * 100)

    response = MagicMock()
    response.text = json.dumps({"spoken": "hello", "lyrics_heard": "no", "onscreen": ""})
    model = MagicMock()
    model.generate_content.side_effect = [
        Exception("RESOURCE_EXHAUSTED: quota exceeded"),
        response,
    ]

    provider = GeminiVideoProvider("key", gemini_model=model)
    with patch("fme.evidence.time.sleep"):
        ev = provider.gather(video)

    assert ev.transcript == "hello"
    assert ev.errors == []
    assert model.generate_content.call_count == 2


def test_gemini_provider_large_video_uses_upload_fn(tmp_path):
    """Files >= inline_max_bytes use the Files API upload path."""
    video = tmp_path / "video.mp4"
    video.write_bytes(b"x")

    file_ref = MagicMock()
    file_ref.state.name = "ACTIVE"
    upload_fn = MagicMock(return_value=file_ref)

    model = _gemini_model(json.dumps({
        "spoken": "big video content",
        "lyrics_heard": "no",
        "onscreen": "",
    }))
    # Set inline_max_bytes=1 so even a 1-byte file triggers the Files API path
    # (file is 1 byte, max is 0 → always upload)
    provider = GeminiVideoProvider(
        "key", gemini_model=model, upload_fn=upload_fn, inline_max_bytes=0
    )
    ev = provider.gather(video)

    upload_fn.assert_called_once()
    assert ev.transcript == "big video content"
    assert ev.errors == []


def test_gemini_provider_invalid_json_returns_errors(tmp_path):
    """Non-JSON response → errors list; partial evidence empty."""
    video = tmp_path / "video.mp4"
    video.write_bytes(b"x" * 100)

    model = _gemini_model("this is not json at all")
    provider = GeminiVideoProvider("key", gemini_model=model)
    ev = provider.gather(video)

    assert ev.errors != []
    assert ev.transcript == ""
