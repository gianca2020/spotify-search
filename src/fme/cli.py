import os
from datetime import date
from pathlib import Path

import click

from fme.db import Database
from fme.tiktok import fetch_collection
from fme.spotify import SpotifyClient, SpotifyQuotaError
from fme.report import VideoReport, TrackAdded, TrackReview, write_report

_DB_PATH = "data/fme.db"
_DEFAULT_CONFIG = "config.toml"


def _load_config(path: str) -> dict:
    try:
        import tomllib  # Python 3.11+
    except ImportError:
        import tomli as tomllib  # type: ignore[no-redef]

    with open(path, "rb") as f:
        return tomllib.load(f)


@click.group()
def main() -> None:
    """For My Ears: TikTok collection → Spotify playlist."""


@main.command()
@click.option("--dry-run", is_flag=True, help="Show new videos without writing to DB or Spotify.")
@click.option("--limit", type=int, default=None, help="Process at most N videos.")
@click.option("--only", default=None, help="Process only the given video ID.")
@click.option("--redo", default=None, help="Re-process the given video ID.")
@click.option("--config", default=_DEFAULT_CONFIG, show_default=True)
def sync(
    dry_run: bool,
    limit: int | None,
    only: str | None,
    redo: str | None,
    config: str,
) -> None:
    """Process new videos and add songs to the Spotify playlist."""
    if redo:
        raise click.UsageError("--redo is not implemented yet")

    cfg = _load_config(config)
    collection_url: str = cfg["tiktok"]["collection_url"]

    videos = fetch_collection(collection_url)

    if only:
        videos = [v for v in videos if v.id == only]

    os.makedirs("data", exist_ok=True)
    db = Database(_DB_PATH)
    unseen_ids = db.unseen_videos([v.id for v in videos])
    unseen = [v for v in videos if v.id in set(unseen_ids)]

    if limit:
        unseen = unseen[:limit]

    click.echo(f"{len(unseen)} new video(s) found.")

    # --- Spotify setup (non-dry-run only) ---
    spotify_client = None
    playlist_id = None
    existing_track_ids: set[str] = set()

    if not dry_run:
        client_id = os.environ.get("SPOTIFY_CLIENT_ID", "")
        if not client_id:
            raise click.ClickException(
                "SPOTIFY_CLIENT_ID is not set. Add it to your .env file."
            )
        try:
            spotify_client = SpotifyClient.from_auth(client_id)
            playlist_name: str = cfg["spotify"]["playlist_name"]
            public: bool = cfg["spotify"].get("public", False)
            playlist_id, playlist_is_new = spotify_client.get_or_create_playlist(playlist_name, public)
            existing_track_ids = spotify_client.playlist_track_ids(playlist_id)
        except SpotifyQuotaError as e:
            raise click.ClickException(str(e)) from e

    groq_key = os.environ.get("GROQ_API_KEY", "")
    min_match_score: float = cfg.get("review", {}).get("min_match_score", 0.85)

    video_reports: list[VideoReport] = []

    for v in unseen:
        click.echo(f"\n  {v.id}  {v.url}")

        # --- Evidence gathering ---
        transcript = ""
        onscreen_text = ""
        if groq_key:
            from fme.transcript import get_transcript
            from fme.frames import get_onscreen_text
            click.echo("    transcribing…", nl=False)
            transcript = get_transcript(v.url, groq_key) or ""
            click.echo(" done" if transcript else " skipped")
            click.echo("    reading frames…", nl=False)
            onscreen_text = get_onscreen_text(v.url, groq_key) or ""
            click.echo(" done" if onscreen_text else " skipped")

        # --- Extraction + resolution ---
        from fme.extract import extract
        from fme.rules import resolve

        result = extract(
            description=v.description or "",
            track=v.track or "",
            artists=v.artists or [],
            uploader=v.uploader or "",
            transcript=transcript,
            onscreen_text=onscreen_text,
        )
        queries = resolve(result, cfg)

        if queries:
            for q in queries:
                click.echo(f"    → {q.kind}: {q.artist!r} — {q.title!r}")
        else:
            click.echo(f"    → {result.video_type}")

        for item in result.items:
            for ev in item.evidence:
                if ev.source == "transcript":
                    click.echo(f"    voiceover: {ev.quote!r}")
                elif ev.source == "onscreen":
                    click.echo(f"    on-screen: {ev.quote!r}")

        if dry_run:
            continue

        # --- DB insert + Spotify matching ---
        db.mark_seen(v)

        from fme.match import find_match

        tracks_added: list[TrackAdded] = []
        review_items: list[TrackReview] = []
        matched_ids: list[str] = []

        best_ev = next(
            (ev for item in result.items for ev in item.evidence if ev.source != "track"),
            None,
        )

        for query in queries:
            matched_id = find_match(spotify_client, query, min_score=min_match_score)
            if matched_id and matched_id not in existing_track_ids:
                existing_track_ids.add(matched_id)
                matched_ids.append(matched_id)
                tracks_added.append(TrackAdded(
                    title=query.title,
                    artist=query.artist,
                    kind=query.kind,
                    evidence_source=best_ev.source if best_ev else "track",
                    evidence_quote=best_ev.quote if best_ev else query.title,
                ))
            elif not matched_id:
                review_items.append(TrackReview(
                    title=query.title,
                    artist=query.artist,
                    kind=query.kind,
                    reason="no_match",
                ))

        if matched_ids:
            spotify_client.add_tracks(playlist_id, matched_ids, playlist_is_new=playlist_is_new)
            playlist_is_new = False  # playlist has content after first add
            click.echo(f"    added {len(matched_ids)} track(s) to Spotify")

        # Persist to DB
        db.save_findings(v.id, result.items)
        db.save_added(v.id, matched_ids)
        status = "review" if review_items and not tracks_added else "done"
        db.update_status(v.id, status)

        video_reports.append(VideoReport(
            video_id=v.id,
            url=v.url,
            status=status,
            added=tracks_added,
            review=review_items,
        ))

    if not dry_run and video_reports:
        os.makedirs("reports", exist_ok=True)
        report_path = Path(f"reports/{date.today().isoformat()}.md")
        write_report(video_reports, report_path)
        click.echo(f"\nReport written to {report_path}")


@main.command("spotify-check")
@click.option("--playlist", default="fme test", show_default=True, help="Name of the test playlist.")
def spotify_check(playlist: str) -> None:
    """Verify Spotify auth and add Mazzy Star 'Fade Into You' to a test playlist."""
    client_id = os.environ.get("SPOTIFY_CLIENT_ID", "")
    if not client_id:
        raise click.ClickException(
            "SPOTIFY_CLIENT_ID is not set. Add it to your .env file."
        )

    click.echo("Connecting to Spotify…")
    try:
        client = SpotifyClient.from_auth(client_id)

        click.echo(f"Getting or creating playlist '{playlist}'…")
        playlist_id, playlist_is_new = client.get_or_create_playlist(playlist, public=False)

        existing = client.playlist_track_ids(playlist_id)

        track_id = client.search_track("Fade Into You", "Mazzy Star")
        if not track_id:
            raise click.ClickException("Could not find 'Fade Into You' by Mazzy Star on Spotify.")

        if track_id in existing:
            click.echo("'Fade Into You' by Mazzy Star is already in the playlist — nothing added.")
        else:
            client.add_tracks(playlist_id, [track_id], playlist_is_new=playlist_is_new)
            click.echo(
                f"Added 'Fade Into You' by Mazzy Star to playlist '{playlist}'.\n"
                f"https://open.spotify.com/playlist/{playlist_id}"
            )
    except SpotifyQuotaError as e:
        raise click.ClickException(str(e)) from e


@main.command()
@click.option("--fixture", default="tests/fixtures/collection_labeled.csv", show_default=True)
@click.option("--config", default=_DEFAULT_CONFIG, show_default=True)
@click.option("--min-score", type=float, default=0.75, show_default=True,
              help="Minimum fuzzy score (title+artist avg) to count as a match.")
def eval(fixture: str, config: str, min_score: float) -> None:
    """Score extraction accuracy against the labeled fixture (no Spotify writes)."""
    import csv

    from fme.extract import extract
    from fme.match import fuzzy_score
    from fme.rules import resolve

    cfg = _load_config(config)

    with open(fixture, newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("confidence") == "high"]

    if not rows:
        raise click.ClickException(f"No high-confidence rows found in {fixture}.")

    matched = 0
    misses = []

    for row in rows:
        artists = [a for a in row["artists"].split("|") if a]
        result = extract(
            description=row["description"],
            track=row["track"],
            artists=artists,
            uploader=row["uploader"],
        )
        queries = resolve(result, cfg)

        expected_title = row["expected_title"]
        expected_artist = row["expected_artist"]

        best = 0.0
        best_found = ""
        for q in queries:
            score = (fuzzy_score(q.title, expected_title) + fuzzy_score(q.artist, expected_artist)) / 2
            if score > best:
                best = score
                best_found = f"{q.artist} - {q.title}"

        if best >= min_score:
            matched += 1
        else:
            misses.append({
                "id": row["video_id"],
                "expected": f"{expected_artist} - {expected_title}",
                "got": best_found or "(nothing)",
                "score": round(best, 2),
            })

    total = len(rows)
    pct = matched / total * 100
    click.echo(f"Result: {matched}/{total} ({pct:.0f}%)")

    if misses:
        click.echo("\nMisses:")
        for m in misses:
            click.echo(f"  {m['id'][:12]}  expected={m['expected']!r}  got={m['got']!r}  score={m['score']}")

    if pct < 90:
        raise click.ClickException(f"Below 90% threshold ({pct:.0f}%)")
