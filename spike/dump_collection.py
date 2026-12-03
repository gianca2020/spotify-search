"""
Spike 3 — dump every video in "for my ears" so we can label them.

    python -m pip install -U "yt-dlp[default,curl-cffi]"
    python dump_collection.py

Writes spike_output/collection.json (all fields) and spike_output/collection.csv
(the columns we'll label). Metadata only — nothing is downloaded.
"""

import csv
import json
import sys
from pathlib import Path

import yt_dlp

COLLECTION = "https://www.tiktok.com/@giancarloforero2/collection/For-my-ears-7551179966172498710"
OUT = Path("spike_output")


def is_creator_audio(e: dict) -> bool:
    """True when the 'sound' is the creator's own audio, not a real released track.
    TikTok localises 'original sound' (e.g. 'origineel geluid'), so we also check
    whether the credited artist is just the uploader."""
    track = (e.get("track") or "").lower()
    artists = [a.lower() for a in (e.get("artists") or [])]
    names = {(e.get("channel") or "").lower(), (e.get("uploader") or "").lower()}
    return (
        not track
        or "original sound" in track
        or "origineel geluid" in track
        or "sonido original" in track
        or "son original" in track
        or bool(names & set(artists))
    )


def main():
    OUT.mkdir(exist_ok=True)
    opts = {"quiet": True, "skip_download": True, "extract_flat": "in_playlist"}
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget
        opts["impersonate"] = ImpersonateTarget.from_str("chrome")
    except Exception:  # noqa: BLE001
        pass

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(COLLECTION, download=False)
    entries = [dict(e) for e in (info.get("entries") or [])]
    print(f"{len(entries)} videos", file=sys.stderr)

    (OUT / "collection.json").write_text(
        json.dumps(entries, indent=2, default=str), encoding="utf-8")

    cols = ["n", "url", "uploader", "duration", "track", "artists",
            "creator_audio", "description",
            # leave these blank — they're for labeling
            "label_type", "label_songs"]
    with open(OUT / "collection.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for i, e in enumerate(entries, 1):
            w.writerow({
                "n": i,
                "url": e.get("url") or e.get("webpage_url"),
                "uploader": e.get("uploader"),
                "duration": e.get("duration"),
                "track": e.get("track"),
                "artists": "; ".join(e.get("artists") or []),
                "creator_audio": is_creator_audio(e),
                "description": (e.get("description") or "").replace("\n", " "),
                "label_type": "",
                "label_songs": "",
            })

    n_real = sum(not is_creator_audio(e) for e in entries)
    print(f"{n_real} of {len(entries)} have a real track attached", file=sys.stderr)
    print(f"Send back: {(OUT / 'collection.csv').resolve()}", file=sys.stderr)


if __name__ == "__main__":
    main()
