"""Unit tests for frames.py — no network, no Groq calls, no ffmpeg."""
from pathlib import Path
from unittest.mock import MagicMock
import base64
import tempfile

import pytest

from fme.frames import VideoFetcher, FrameSampler, GroqVisionReader, get_onscreen_text


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _fake_ydl_class(opts: dict):
    """Same pattern as transcript tests: writes a dummy mp4 on extract_info."""
    class FakeYDL:
        def __init__(self, o):
            self.opts = o
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def extract_info(self, url, download=True):
            dest = Path(self.opts["outtmpl"]).parent / "fakeid.mp4"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"fake-video")
            return {
                "id": "fakeid",
                "requested_downloads": [{"filepath": str(dest)}],
            }
    return FakeYDL(opts)


def _fake_sample_fn(video_path: Path, dest_dir: Path, n_frames: int) -> list[Path]:
    """Write N dummy JPEG files and return their paths."""
    frames = []
    for i in range(n_frames):
        p = dest_dir / f"frame_{i:03d}.jpg"
        # Minimal valid-ish JPEG bytes (just enough to open as bytes)
        p.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100 + b"\xff\xd9")
        frames.append(p)
    return frames


def _fake_groq_client(text: str = "The Rat - The Walkmen"):
    client = MagicMock()
    client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content=text))]
    )
    return client


# ---------------------------------------------------------------------------
# VideoFetcher
# ---------------------------------------------------------------------------

def test_video_fetcher_returns_mp4():
    fetcher = VideoFetcher(ydl_class=_fake_ydl_class)
    with tempfile.TemporaryDirectory() as tmp:
        path = fetcher.fetch("https://www.tiktok.com/fakevideo", Path(tmp))
    assert path.suffix == ".mp4"


def test_video_fetcher_requests_video_format():
    captured = {}
    def recording_ydl(opts):
        captured["opts"] = opts
        return _fake_ydl_class(opts)

    fetcher = VideoFetcher(ydl_class=recording_ydl)
    with tempfile.TemporaryDirectory() as tmp:
        fetcher.fetch("https://example.com/video", Path(tmp))

    fmt = captured["opts"].get("format", "")
    assert "video" in fmt or "mp4" in fmt or "worst" in fmt


# ---------------------------------------------------------------------------
# FrameSampler
# ---------------------------------------------------------------------------

def test_frame_sampler_returns_frame_list():
    sampler = FrameSampler(sample_fn=_fake_sample_fn)
    with tempfile.TemporaryDirectory() as tmp:
        video = Path(tmp) / "video.mp4"
        video.write_bytes(b"fake")
        dest = Path(tmp) / "frames"
        dest.mkdir()
        frames = sampler.sample(video, dest, n_frames=7)
    assert len(frames) == 7
    assert all(f.suffix == ".jpg" for f in frames)


def test_frame_sampler_respects_n_frames():
    sampler = FrameSampler(sample_fn=_fake_sample_fn)
    with tempfile.TemporaryDirectory() as tmp:
        video = Path(tmp) / "video.mp4"
        video.write_bytes(b"fake")
        dest = Path(tmp) / "frames"
        dest.mkdir()
        frames = sampler.sample(video, dest, n_frames=4)
    assert len(frames) == 4


# ---------------------------------------------------------------------------
# GroqVisionReader
# ---------------------------------------------------------------------------

def test_vision_reader_returns_text():
    with tempfile.TemporaryDirectory() as tmp:
        frames = _fake_sample_fn(Path(tmp), Path(tmp), n_frames=3)
        reader = GroqVisionReader(api_key="fake", client=_fake_groq_client("hello text"))
        result = reader.read_text(frames)
    assert "hello text" in result


def test_vision_reader_uses_vision_model():
    with tempfile.TemporaryDirectory() as tmp:
        frames = _fake_sample_fn(Path(tmp), Path(tmp), n_frames=2)
        fake_client = _fake_groq_client()
        reader = GroqVisionReader(api_key="fake", client=fake_client)
        reader.read_text(frames)
    call_kwargs = fake_client.chat.completions.create.call_args
    model = call_kwargs.kwargs.get("model") or call_kwargs.args[0]
    assert model  # just check a model was passed


def test_vision_reader_sends_images_as_base64():
    with tempfile.TemporaryDirectory() as tmp:
        frames = _fake_sample_fn(Path(tmp), Path(tmp), n_frames=2)
        fake_client = _fake_groq_client()
        reader = GroqVisionReader(api_key="fake", client=fake_client)
        reader.read_text(frames)
    messages = fake_client.chat.completions.create.call_args.kwargs.get("messages", [])
    content = messages[0]["content"]
    image_parts = [c for c in content if c.get("type") == "image_url"]
    assert len(image_parts) == 2
    for part in image_parts:
        assert part["image_url"]["url"].startswith("data:image/jpeg;base64,")


# ---------------------------------------------------------------------------
# get_onscreen_text — end-to-end with fakes
# ---------------------------------------------------------------------------

def test_get_onscreen_text_happy_path():
    fetcher = VideoFetcher(ydl_class=_fake_ydl_class)
    sampler = FrameSampler(sample_fn=_fake_sample_fn)
    reader = GroqVisionReader(api_key="fake", client=_fake_groq_client("Song Title - Artist"))

    text = get_onscreen_text(
        "https://www.tiktok.com/fakevideo",
        api_key="fake",
        fetcher=fetcher,
        sampler=sampler,
        reader=reader,
    )
    assert text == "Song Title - Artist"


def test_get_onscreen_text_returns_none_on_fetch_failure():
    class BrokenFetcher:
        def fetch(self, url, dest_dir):
            raise RuntimeError("network error")

    text = get_onscreen_text(
        "https://example.com",
        api_key="fake",
        fetcher=BrokenFetcher(),
        sampler=FrameSampler(sample_fn=_fake_sample_fn),
        reader=GroqVisionReader(api_key="fake", client=_fake_groq_client()),
    )
    assert text is None


def test_get_onscreen_text_returns_none_on_vision_failure():
    bad_client = MagicMock()
    bad_client.chat.completions.create.side_effect = Exception("API error")

    text = get_onscreen_text(
        "https://www.tiktok.com/fakevideo",
        api_key="fake",
        fetcher=VideoFetcher(ydl_class=_fake_ydl_class),
        sampler=FrameSampler(sample_fn=_fake_sample_fn),
        reader=GroqVisionReader(api_key="fake", client=bad_client),
    )
    assert text is None
