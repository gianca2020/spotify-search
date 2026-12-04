"""
Spike 1 — can we read the "for my ears" collection, and what metadata comes back?

Run on YOUR machine (TikTok blocks most cloud/server IPs):

    python -m pip install -U "yt-dlp[default,curl-cffi]"
    python spike_tiktok.py

Optional flags:
    --cookies chrome      use your browser's TikTok login cookies if anonymous access fails
                          (also: firefox, edge, safari, brave)
    --no-impersonate      turn off browser impersonation (only if it errors)

Writes everything to ./spike_output/ — send back spike_output/report.json.
Nothing is downloaded except metadata (no video/audio files).
"""

import argparse
import json
import sys
import urllib.request
from pathlib import Path

import yt_dlp

COLLECTION = "https://vm.tiktok.com/ZN95M75m4wEM6-0pUDy/"
TEST_VIDEOS = [
    "https://vm.tiktok.com/ZN8xrj92X/",
    "https://vm.tiktok.com/ZN8xrUyP4/",
    "https://vm.tiktok.com/ZN8xrCTAb/",
]

OUT = Path("spike_output")
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
# Bulky fields we don't need to look at
DROP = {"formats", "thumbnails", "http_headers", "requested_formats",
        "requested_downloads", "subtitles", "automatic_captions"}


def resolve(url: str) -> str:
    """Follow a vm.tiktok.com short link to its full URL."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.geturl().split("?")[0]
    except Exception as e:  # noqa: BLE001
        print(f"  ! could not resolve {url}: {e}", file=sys.stderr)
        return url


def ydl_opts(args, flat: bool) -> dict:
    opts = {"quiet": True, "no_warnings": False, "skip_download": True}
    if flat:
        opts["extract_flat"] = "in_playlist"
    if args.cookies:
        opts["cookiesfrombrowser"] = (args.cookies,)
    if not args.no_impersonate:
        try:
            from yt_dlp.networking.impersonate import ImpersonateTarget
            opts["impersonate"] = ImpersonateTarget.from_str("chrome")
        except Exception:  # noqa: BLE001
            print("  ! impersonation unavailable (is curl-cffi installed?)", file=sys.stderr)
    return opts


def clean(info: dict) -> dict:
    return {k: v for k, v in info.items() if k not in DROP}


def song_fields(info: dict) -> dict:
    """The fields the pipeline will care about."""
    keys = ["id", "webpage_url", "uploader", "channel", "title", "description",
            "duration", "track", "artist", "artists", "album", "creator"]
    out = {k: info.get(k) for k in keys if info.get(k) is not None}
    # Anything else that looks music-related
    out["other_music_keys"] = {k: v for k, v in info.items()
                               if "music" in k.lower() and k not in out}
    return out


def test_collection(args, report):
    print("\n[1] Collection")
    url = resolve(COLLECTION)
    print(f"  resolved -> {url}")
    entry = {"input": COLLECTION, "resolved": url}
    try:
        with yt_dlp.YoutubeDL(ydl_opts(args, flat=True)) as ydl:
            info = ydl.extract_info(url, download=False)
        entries = list(info.get("entries") or [])
        entry.update({
            "ok": True,
            "extractor": info.get("extractor_key"),
            "title": info.get("title"),
            "count": len(entries),
            "sample_entries": [clean(e) for e in entries[:5]],
            "all_urls": [e.get("url") or e.get("webpage_url") for e in entries],
        })
        print(f"  extractor={entry['extractor']}  videos found={entry['count']}")
        if entry["extractor"] == "Generic":
            print("  ! fell through to the Generic extractor — yt-dlp doesn't "
                  "recognise collections; we'll need the fallback.")
    except Exception as e:  # noqa: BLE001
        entry.update({"ok": False, "error": str(e)})
        print(f"  FAILED: {e}")
    report["collection"] = entry


def test_videos(args, report):
    print("\n[2] Test videos")
    report["videos"] = []
    for i, short in enumerate(TEST_VIDEOS, 1):
        url = resolve(short)
        entry = {"input": short, "resolved": url}
        try:
            with yt_dlp.YoutubeDL(ydl_opts(args, flat=False)) as ydl:
                info = ydl.extract_info(url, download=False)
            (OUT / f"video_{i}_full.json").write_text(
                json.dumps(clean(info), indent=2, default=str), encoding="utf-8")
            entry.update({"ok": True, **song_fields(info)})
            print(f"  #{i} ok  track={info.get('track')!r}  "
                  f"artist={info.get('artist') or info.get('artists')!r}")
        except Exception as e:  # noqa: BLE001
            entry.update({"ok": False, "error": str(e)})
            print(f"  #{i} FAILED: {e}")
        report["videos"].append(entry)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cookies", help="browser to read TikTok cookies from, e.g. chrome")
    p.add_argument("--no-impersonate", action="store_true")
    args = p.parse_args()

    OUT.mkdir(exist_ok=True)
    report = {"yt_dlp_version": yt_dlp.version.__version__,
              "python": sys.version.split()[0],
              "used_cookies": bool(args.cookies)}

    test_collection(args, report)
    test_videos(args, report)

    path = OUT / "report.json"
    path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(f"\nDone. Send back: {path.resolve()}")


if __name__ == "__main__":
    main()
