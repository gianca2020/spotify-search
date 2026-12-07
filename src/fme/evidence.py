"""Evidence pipeline: download a video once, then have the Antigravity CLI (`agy`) watch it."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Protocol, Type

from pydantic import BaseModel

_DOWNLOAD_FORMAT = (
    "best[height<=720][vcodec!=none][acodec!=none]/best[vcodec!=none][acodec!=none]"
)

_PROMPT = """\
Watch this video and return ONLY JSON (no markdown) in this exact shape:
{{"spoken": "...", "onscreen": "..."}}

"spoken": the creator's own speech only (voiceover), not lyrics or singing.
"onscreen": ALL text shown at any point in the video, verbatim and in order. \
Pay special attention to song titles, artist names and numbered or bulleted lists; \
include every entry, not just the first few.

Context for spelling (caption and attached track): {hints}

Video: @{filename}
"""


class Evidence(BaseModel):
    transcript: str = ""
    onscreen: str = ""
    provider: str
    errors: list[str] = []


class MediaProvider(Protocol):
    name: str

    def gather(self, video_path: Path, hints: str) -> Evidence: ...


# Evidence.provider stored for photo slideshows, so a cached row says "no video exists".
NO_VIDEO_PROVIDER = "no_video"


class NoVideoStreamError(RuntimeError):
    """The post has no video stream (a photo slideshow, or an audio-only download)."""


def download_video(
    url: str,
    dest_dir: Path,
    *,
    ydl_class: Type[Any] | None = None,
) -> Path:
    """Download video once to dest_dir (up to 720p, always with video and audio streams)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    opts: dict[str, Any] = {
        "format": _DOWNLOAD_FORMAT,
        "outtmpl": str(dest_dir / "%(id)s.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }

    if ydl_class is None:
        import yt_dlp
        ydl_class = yt_dlp.YoutubeDL

    with ydl_class(opts) as ydl:
        try:
            info = ydl.extract_info(url, download=True)
        except Exception as e:
            # Photo slideshows have no video: yt-dlp finds no format with video and audio.
            if "Requested format is not available" in str(e):
                raise NoVideoStreamError(f"no video stream available: {url}") from e
            raise

    try:
        download = info["requested_downloads"][0]
        path = Path(download["filepath"])
    except (KeyError, IndexError):
        download = {}
        path = None
    if download.get("vcodec") == "none":
        raise NoVideoStreamError(f"downloaded file has no video stream: {url}")
    if path is not None:
        return path

    fallback = dest_dir / f"{info.get('id', 'video')}.mp4"
    if fallback.exists():
        return fallback
    videos = list(dest_dir.glob("*.*"))
    if videos:
        return videos[0]
    raise FileNotFoundError(f"Could not locate downloaded video in {dest_dir}")


class AgyProvider:
    """Runs `agy -p` headless on the video; billed to the Google AI subscription login."""

    name = "agy"

    def __init__(
        self,
        command: str = "agy",
        model: str | None = None,
        timeout_s: int = 180,
        *,
        _run: Any = None,
    ) -> None:
        self._command = command
        self._model = model
        self._timeout_s = timeout_s
        self._run = _run or subprocess.run

    def gather(self, video_path: Path, hints: str = "") -> Evidence:
        """Never raises: failures are collected in Evidence.errors."""
        try:
            transcript, onscreen = self._ask(video_path, hints)
        except Exception as e:
            return Evidence(provider=self.name, errors=[str(e) or type(e).__name__])
        return Evidence(transcript=transcript, onscreen=onscreen, provider=self.name)

    def _ask(self, video_path: Path, hints: str) -> tuple[str, str]:
        prompt = _PROMPT.format(hints=hints or "(none)", filename=video_path.name)
        cmd = [
            self._command, "-p", prompt,
            "--output-format", "json",
            "--print-timeout", f"{self._timeout_s}s",
        ]
        if self._model:
            cmd += ["--model", self._model]

        try:
            proc = self._run(
                cmd,
                cwd=video_path.parent,  # agy only reads files inside its working directory
                capture_output=True,
                text=True,
                timeout=self._timeout_s + 10,
            )
        except FileNotFoundError as e:
            raise RuntimeError(f"agy not found ({self._command}): {e}") from e
        except subprocess.TimeoutExpired as e:
            raise RuntimeError(f"agy timed out after {self._timeout_s}s") from e

        if proc.returncode != 0:
            raise RuntimeError(f"agy exited {proc.returncode}: {proc.stderr[:200]}")

        try:
            envelope = json.loads(proc.stdout)
            status = envelope.get("status")
            response = envelope.get("response", "")
        except (ValueError, AttributeError) as e:
            raise RuntimeError(f"agy output unparseable: {proc.stdout[:200]!r}") from e
        if status != "SUCCESS":
            raise RuntimeError(f"agy status {status}: {str(response)[:200]}")

        return _parse_response(str(response))


def _parse_response(text: str) -> tuple[str, str]:
    """Parse the model's {"spoken", "onscreen"} JSON, tolerating code fences."""
    text = text.strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if m:
        text = m.group(1).strip()
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except ValueError as e:
        raise RuntimeError(f"agy response unparseable: {text[:200]!r}") from e
    return _as_text(data.get("spoken")), _as_text(data.get("onscreen"))


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "\n".join(str(v) for v in value)
    return str(value)
