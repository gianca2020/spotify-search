"""Video download (yt-dlp) + frame extraction (ffmpeg) + on-screen text (Groq vision)."""
from __future__ import annotations

import base64
import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Type

_DEFAULT_VISION_MODEL = "meta-llama/llama-4-scout-17b-16e-instruct"
_VISION_PROMPT = (
    "Look at these frames from a TikTok video. "
    "What text is displayed on screen? "
    "Return ONLY the text you can read, word for word — song names, artist names, "
    "text overlays, captions, and any other on-screen text. "
    "If no text is visible, return an empty string. "
    "Do not describe the images; just transcribe the text."
)


class VideoFetcher:
    """Download a video to an .mp4 file via yt-dlp."""

    def __init__(self, ydl_class: Type[Any] | None = None) -> None:
        self._ydl_class = ydl_class

    def fetch(self, url: str, dest_dir: Path) -> Path:
        dest_dir.mkdir(parents=True, exist_ok=True)
        opts: dict[str, Any] = {
            "format": "worstvideo[ext=mp4]/worst[ext=mp4]/worst",
            "outtmpl": str(dest_dir / "%(id)s.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
        }

        ydl_class = self._ydl_class
        if ydl_class is None:
            import yt_dlp
            ydl_class = yt_dlp.YoutubeDL

        with ydl_class(opts) as ydl:
            info = ydl.extract_info(url, download=True)

        try:
            return Path(info["requested_downloads"][0]["filepath"])
        except (KeyError, IndexError):
            fallback = dest_dir / f"{info.get('id', 'video')}.mp4"
            if fallback.exists():
                return fallback
            mp4s = list(dest_dir.glob("*.mp4"))
            if mp4s:
                return mp4s[0]
            raise FileNotFoundError(f"Could not locate downloaded video in {dest_dir}")


class FrameSampler:
    """Extract N evenly-spaced frames from a video file via ffmpeg."""

    def __init__(self, *, sample_fn: Callable | None = None) -> None:
        self._sample_fn = sample_fn

    def sample(self, video_path: Path, dest_dir: Path, n_frames: int = 7) -> list[Path]:
        if self._sample_fn is not None:
            return self._sample_fn(video_path, dest_dir, n_frames)
        return self._ffmpeg_sample(video_path, dest_dir, n_frames)

    def _ffmpeg_sample(self, video_path: Path, dest_dir: Path, n_frames: int) -> list[Path]:
        dest_dir.mkdir(parents=True, exist_ok=True)

        # Get video duration via ffprobe
        probe = subprocess.run(
            [
                "ffprobe", "-v", "quiet",
                "-print_format", "json",
                "-show_streams",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        info = json.loads(probe.stdout)
        duration = max(
            (float(s.get("duration", 0)) for s in info.get("streams", []) if s.get("duration")),
            default=30.0,
        )

        interval = max(duration / n_frames, 0.1)
        output_pattern = str(dest_dir / "frame_%03d.jpg")

        subprocess.run(
            [
                "ffmpeg", "-i", str(video_path),
                "-vf", f"fps=1/{interval:.3f},scale=640:-1",
                "-frames:v", str(n_frames),
                output_pattern, "-y",
            ],
            capture_output=True,
            timeout=60,
            check=True,
        )

        return sorted(dest_dir.glob("frame_*.jpg"))


class GroqVisionReader:
    """Read on-screen text from video frames using a Groq vision model."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = _DEFAULT_VISION_MODEL,
        client: Any = None,
    ) -> None:
        self._model = model
        if client is not None:
            self._client = client
        else:
            from groq import Groq
            self._client = Groq(api_key=api_key)

    def read_text(self, frame_paths: list[Path]) -> str:
        content: list[dict] = [{"type": "text", "text": _VISION_PROMPT}]
        for path in frame_paths:
            b64 = base64.b64encode(path.read_bytes()).decode()
            content.append(
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
            )
        response = self._client.chat.completions.create(
            model=self._model,
            messages=[{"role": "user", "content": content}],
        )
        return response.choices[0].message.content.strip()


def get_onscreen_text(
    url: str,
    api_key: str,
    *,
    fetcher: VideoFetcher | None = None,
    sampler: FrameSampler | None = None,
    reader: GroqVisionReader | None = None,
) -> str | None:
    """Download a video, sample frames, and return on-screen text via Groq vision."""
    if fetcher is None:
        fetcher = VideoFetcher()
    if sampler is None:
        sampler = FrameSampler()
    if reader is None:
        reader = GroqVisionReader(api_key=api_key)

    try:
        with tempfile.TemporaryDirectory(prefix="fme-frames-") as tmp:
            tmp_path = Path(tmp)
            video_path = fetcher.fetch(url, tmp_path / "video")
            frames_dir = tmp_path / "frames"
            frames_dir.mkdir()
            frames = sampler.sample(video_path, frames_dir)
            if not frames:
                return None
            return reader.read_text(frames) or None
    except Exception:
        return None
