"""Single-download evidence pipeline: video → Groq transcript + on-screen text."""
from __future__ import annotations

import json
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Protocol, Type

from pydantic import BaseModel

_DEFAULT_WHISPER_MODEL = "whisper-large-v3-turbo"
_MAX_NO_SPEECH_PROB = 0.8


class Evidence(BaseModel):
    transcript: str = ""
    onscreen: str = ""
    provider: str
    errors: list[str] = []


class MediaProvider(Protocol):
    name: str

    def gather(self, video_path: Path, hints: str) -> Evidence: ...


def download_video(
    url: str,
    dest_dir: Path,
    *,
    ydl_class: Type[Any] | None = None,
) -> Path:
    """Download video once to dest_dir using best quality up to 720p."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    opts: dict[str, Any] = {
        "format": "best[height<=720][ext=mp4]/best[ext=mp4]/best",
        "outtmpl": str(dest_dir / "%(id)s.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }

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
        videos = list(dest_dir.glob("*.*"))
        if videos:
            return videos[0]
        raise FileNotFoundError(f"Could not locate downloaded video in {dest_dir}")


class GroqProvider:
    name = "groq"

    def __init__(
        self,
        api_key: str,
        max_frames: int = 5,
        *,
        groq_audio_client: Any = None,
        groq_vision_client: Any = None,
        sample_fn: Any = None,
    ) -> None:
        self._api_key = api_key
        self._max_frames = min(max_frames, 5)
        self._groq_audio_client = groq_audio_client
        self._groq_vision_client = groq_vision_client
        self._sample_fn = sample_fn

    def gather(self, video_path: Path, hints: str = "") -> Evidence:
        errors: list[str] = []
        transcript = ""
        onscreen = ""

        try:
            transcript = self._transcribe(video_path, hints)
        except Exception as e:
            errors.append(f"transcript: {e}")

        try:
            onscreen = self._read_frames(video_path)
        except Exception as e:
            errors.append(f"onscreen: {e}")

        return Evidence(
            transcript=transcript,
            onscreen=onscreen,
            provider=self.name,
            errors=errors,
        )

    def _transcribe(self, video_path: Path, hints: str) -> str:
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            audio_path = Path(tmp.name)

        subprocess.run(
            [
                "ffmpeg", "-i", str(video_path),
                "-vn", "-ac", "1", "-ar", "16000",
                str(audio_path), "-y",
            ],
            capture_output=True,
            timeout=120,
            check=True,
        )

        client = self._groq_audio_client
        if client is None:
            from groq import Groq
            client = Groq(api_key=self._api_key, max_retries=5)

        with open(audio_path, "rb") as f:
            resp = client.audio.transcriptions.create(
                model=_DEFAULT_WHISPER_MODEL,
                file=(audio_path.name, f.read()),
                prompt=hints,
                response_format="verbose_json",
            )

        segments = getattr(resp, "segments", None) or []
        kept = [
            (s.get("text", "") if isinstance(s, dict) else getattr(s, "text", ""))
            for s in segments
            if (
                s.get("no_speech_prob", 0) if isinstance(s, dict)
                else getattr(s, "no_speech_prob", 0)
            ) < _MAX_NO_SPEECH_PROB
        ]
        return (" ".join(kept).strip() or getattr(resp, "text", "")).strip()

    def _read_frames(self, video_path: Path) -> str:
        from fme.frames import FrameSampler, GroqVisionReader

        sampler = FrameSampler(sample_fn=self._sample_fn)

        client = self._groq_vision_client
        if client is None:
            from groq import Groq
            client = Groq(api_key=self._api_key, max_retries=5)

        reader = GroqVisionReader(api_key=self._api_key, client=client)

        with tempfile.TemporaryDirectory(prefix="fme-frames-") as tmp:
            frames = sampler.sample(video_path, Path(tmp), n_frames=self._max_frames)
            if not frames:
                return ""
            return reader.read_text(frames[: self._max_frames]) or ""


_GEMINI_PROMPT = """\
Watch this video and return a JSON object with three keys:
- "spoken": the creator's spoken words only (not song lyrics, not singing)
- "lyrics_heard": "yes" or "no"
- "onscreen": any text visible on screen (overlays, captions, signs, song title/artist cards)
If nothing is spoken, return "spoken": "".
Hints about expected content: {hints}
Return ONLY the JSON object, no markdown, no explanation."""


class GeminiVideoProvider:
    """Evidence provider that sends the whole video to Gemini in one call."""

    name = "gemini"
    _INLINE_MAX_BYTES_DEFAULT = 20 * 1024 * 1024  # 20 MB

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-1.5-flash",
        *,
        gemini_model: Any = None,
        upload_fn: Any = None,
        inline_max_bytes: int | None = None,
    ) -> None:
        self._inline_max = (
            inline_max_bytes
            if inline_max_bytes is not None
            else self._INLINE_MAX_BYTES_DEFAULT
        )
        if gemini_model is None:
            try:
                import google.generativeai as genai
            except ImportError as exc:
                raise ImportError(
                    "google-generativeai is required for GeminiVideoProvider. "
                    "Install it with: pip install google-generativeai"
                ) from exc
            genai.configure(api_key=api_key)
            self._model = genai.GenerativeModel(model)
            self._upload_fn = upload_fn or genai.upload_file
        else:
            self._model = gemini_model
            self._upload_fn = upload_fn

    def gather(self, video_path: Path, hints: str = "") -> Evidence:
        errors: list[str] = []
        try:
            size = video_path.stat().st_size
            if size > self._inline_max:
                content = self._upload_video(video_path, errors)
                if content is None:
                    return Evidence(provider=self.name, errors=errors)
            else:
                with open(video_path, "rb") as fh:
                    content = {"mime_type": "video/mp4", "data": fh.read()}

            prompt = _GEMINI_PROMPT.format(hints=hints or "none given")
            raw = self._generate_with_retry([content, prompt])
            data = json.loads(raw)

            return Evidence(
                transcript=data.get("spoken", ""),
                onscreen=data.get("onscreen", ""),
                provider=self.name,
                errors=errors,
            )
        except Exception as e:
            errors.append(f"gemini error: {e}")
            return Evidence(provider=self.name, errors=errors)

    def _upload_video(self, video_path: Path, errors: list[str]) -> Any:
        try:
            file_ref = self._upload_fn(str(video_path), mime_type="video/mp4")
            # Poll until the file is ready (ACTIVE) or give up after ~30 s
            for _ in range(6):
                state = getattr(getattr(file_ref, "state", None), "name", "ACTIVE")
                if state != "PROCESSING":
                    break
                time.sleep(5)
            state = getattr(getattr(file_ref, "state", None), "name", "ACTIVE")
            if state != "ACTIVE":
                errors.append(f"Gemini file upload stalled in state {state}")
                return None
            return file_ref
        except Exception as e:
            errors.append(f"gemini upload error: {e}")
            return None

    def _generate_with_retry(self, contents: list, max_retries: int = 5) -> str:
        last_exc: Exception | None = None
        for attempt in range(max_retries):
            try:
                response = self._model.generate_content(contents)
                return response.text
            except Exception as exc:
                last_exc = exc
                msg = str(exc)
                if "RESOURCE_EXHAUSTED" in msg or "429" in msg:
                    time.sleep(2 ** attempt)
                    continue
                raise
        assert last_exc is not None
        raise last_exc
