"""TikTok collection fetcher — thin wrapper around yt-dlp."""
from __future__ import annotations

from typing import Any, Type

from pydantic import BaseModel, Field


class VideoMeta(BaseModel):
    id: str
    url: str
    uploader: str | None = None
    channel: str | None = None
    duration: int | None = None
    track: str | None = None
    artists: list[str] = Field(default_factory=list)
    description: str | None = None


def fetch_collection(
    url: str,
    *,
    ydl_class: Type[Any] | None = None,
) -> list[VideoMeta]:
    """Fetch all videos in a TikTok collection (flat, no downloads).

    ``ydl_class`` replaces ``yt_dlp.YoutubeDL`` for testing. When omitted,
    the real yt-dlp is imported at call time so the module loads without it.
    """
    if ydl_class is None:
        import yt_dlp  # type: ignore[import-untyped]

        try:
            from yt_dlp.utils import ImpersonateTarget  # type: ignore[import-untyped]
            impersonate = ImpersonateTarget("chrome")
        except ImportError:
            impersonate = None

        opts: dict[str, Any] = {
            "extract_flat": "in_playlist",
            "quiet": True,
            "no_warnings": True,
        }
        if impersonate is not None:
            opts["impersonate"] = impersonate

        ydl_class = yt_dlp.YoutubeDL

    else:
        opts = {
            "extract_flat": "in_playlist",
            "quiet": True,
        }

    with ydl_class(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    entries: list[dict[str, Any]] = info.get("entries") or []
    return [_entry_to_meta(e) for e in entries if e]


def _entry_to_meta(entry: dict[str, Any]) -> VideoMeta:
    artists_raw = entry.get("artists") or []
    if isinstance(artists_raw, str):
        artists_raw = [artists_raw]

    return VideoMeta(
        id=entry["id"],
        url=entry.get("webpage_url") or entry.get("url") or "",
        uploader=entry.get("uploader"),
        channel=entry.get("channel"),
        duration=entry.get("duration"),
        track=entry.get("track") or None,
        artists=list(artists_raw),
        description=entry.get("description"),
    )
