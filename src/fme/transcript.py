"""Audio download (yt-dlp) + Groq transcription — adapted from raw-media-parser."""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Callable, Type

_DEFAULT_MODEL = "whisper-large-v3-turbo"


class AudioFetcher:
    """Download audio from a URL to an .mp3 file via yt-dlp + ffmpeg."""

    def __init__(self, ydl_class: Type[Any] | None = None) -> None:
        self._ydl_class = ydl_class

    def fetch(self, url: str, dest_dir: Path) -> Path:
        """Download audio and return the path to the resulting .mp3 file."""
        dest_dir.mkdir(parents=True, exist_ok=True)
        opts: dict[str, Any] = {
            "format": "bestaudio/best",
            "outtmpl": str(dest_dir / "%(id)s.%(ext)s"),
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "64",
                }
            ],
            "postprocessor_args": {"FFmpegExtractAudio": ["-ac", "1", "-ar", "16000"]},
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

        # Locate the downloaded file
        try:
            return Path(info["requested_downloads"][0]["filepath"])
        except (KeyError, IndexError):
            fallback = dest_dir / f"{info.get('id', 'audio')}.mp3"
            if fallback.exists():
                return fallback
            mp3s = list(dest_dir.glob("*.mp3"))
            if mp3s:
                return mp3s[0]
            raise FileNotFoundError(f"Could not locate downloaded audio in {dest_dir}")


class GroqTranscriber:
    """Transcribe an audio file via Groq's hosted Whisper endpoint."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = _DEFAULT_MODEL,
        client: Any = None,
    ) -> None:
        self._model = model
        if client is not None:
            self._client = client
        else:
            from groq import Groq
            self._client = Groq(api_key=api_key)

    def transcribe(self, audio_path: Path) -> str:
        with open(audio_path, "rb") as f:
            response = self._client.audio.transcriptions.create(
                file=(audio_path.name, f.read()),
                model=self._model,
            )
        return response.text


def get_transcript(
    url: str,
    api_key: str,
    *,
    fetcher: AudioFetcher | None = None,
    transcriber: GroqTranscriber | None = None,
) -> str | None:
    """Download audio from a URL and return the transcript text, or None on failure."""
    if fetcher is None:
        fetcher = AudioFetcher()
    if transcriber is None:
        transcriber = GroqTranscriber(api_key=api_key)

    try:
        with tempfile.TemporaryDirectory(prefix="fme-") as tmp:
            audio_path = fetcher.fetch(url, Path(tmp))
            return transcriber.transcribe(audio_path)
    except Exception:
        return None
