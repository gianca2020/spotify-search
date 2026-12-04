"""Unit tests for transcript.py — no network, no Groq calls."""
from pathlib import Path
from unittest.mock import MagicMock, patch
import tempfile

import pytest

from fme.transcript import AudioFetcher, GroqTranscriber, get_transcript


# ---------------------------------------------------------------------------
# AudioFetcher — fake yt-dlp
# ---------------------------------------------------------------------------

def _fake_ydl_class(opts: dict):
    """Returns a context-manager that writes a dummy mp3 when extract_info is called."""
    class FakeYDL:
        def __init__(self, o):
            self.opts = o
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def extract_info(self, url, download=True):
            # Write a dummy mp3 to the output template directory
            import os, re
            outtmpl = self.opts.get("outtmpl", "%(id)s.%(ext)s")
            dest = Path(outtmpl).parent / "fakeid.mp3"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"fake-audio")
            return {
                "id": "fakeid",
                "requested_downloads": [{"filepath": str(dest)}],
            }
    return FakeYDL(opts)


def test_audio_fetcher_returns_path():
    fetcher = AudioFetcher(ydl_class=_fake_ydl_class)
    with tempfile.TemporaryDirectory() as tmp:
        path = fetcher.fetch("https://www.tiktok.com/fakevideo", Path(tmp))
    assert path.suffix == ".mp3"


def test_audio_fetcher_uses_bestaudio_format():
    captured = {}

    def recording_ydl(opts):
        captured["opts"] = opts
        return _fake_ydl_class(opts)

    fetcher = AudioFetcher(ydl_class=recording_ydl)
    with tempfile.TemporaryDirectory() as tmp:
        fetcher.fetch("https://example.com/video", Path(tmp))

    assert "bestaudio" in captured["opts"].get("format", "")


# ---------------------------------------------------------------------------
# GroqTranscriber — fake Groq client
# ---------------------------------------------------------------------------

def _fake_groq_client(text: str = "voiceover: The Rat by The Walkmen is incredible"):
    client = MagicMock()
    client.audio.transcriptions.create.return_value = MagicMock(text=text)
    return client


def test_transcriber_returns_text():
    with tempfile.NamedTemporaryFile(suffix=".mp3") as f:
        Path(f.name).write_bytes(b"fake")
        transcriber = GroqTranscriber(api_key="fake", client=_fake_groq_client())
        text = transcriber.transcribe(Path(f.name))
    assert "The Rat" in text


def test_transcriber_uses_whisper_model():
    with tempfile.NamedTemporaryFile(suffix=".mp3") as f:
        Path(f.name).write_bytes(b"fake")
        fake_client = _fake_groq_client()
        transcriber = GroqTranscriber(api_key="fake", client=fake_client)
        transcriber.transcribe(Path(f.name))
    call_kwargs = fake_client.audio.transcriptions.create.call_args
    model = call_kwargs.kwargs.get("model") or call_kwargs.args[0]
    assert "whisper" in model.lower()


# ---------------------------------------------------------------------------
# get_transcript — end-to-end with fakes
# ---------------------------------------------------------------------------

def test_get_transcript_happy_path():
    fetcher = AudioFetcher(ydl_class=_fake_ydl_class)
    transcriber = GroqTranscriber(api_key="fake", client=_fake_groq_client("hello world"))

    text = get_transcript(
        "https://www.tiktok.com/fakevideo",
        api_key="fake",
        fetcher=fetcher,
        transcriber=transcriber,
    )
    assert text == "hello world"


def test_get_transcript_returns_none_on_fetch_failure():
    class BrokenFetcher:
        def fetch(self, url, dest_dir):
            raise RuntimeError("network error")

    text = get_transcript(
        "https://example.com",
        api_key="fake",
        fetcher=BrokenFetcher(),
        transcriber=GroqTranscriber(api_key="fake", client=_fake_groq_client()),
    )
    assert text is None


def test_get_transcript_returns_none_on_transcription_failure():
    bad_client = MagicMock()
    bad_client.audio.transcriptions.create.side_effect = Exception("API error")

    text = get_transcript(
        "https://www.tiktok.com/fakevideo",
        api_key="fake",
        fetcher=AudioFetcher(ydl_class=_fake_ydl_class),
        transcriber=GroqTranscriber(api_key="fake", client=bad_client),
    )
    assert text is None
