import os
import tempfile
from datetime import date
from pathlib import Path

import click
import httpx
from dotenv import load_dotenv

from fme.db import Database
from fme.evidence import NO_VIDEO_PROVIDER, AgyProvider, Evidence, NoVideoStreamError, download_video
from fme.extract import extract
from fme.match import find_match, find_collection_match
from fme.rules import resolve
from fme.tiktok import fetch_collection
from fme.spotify import SpotifyClient, SpotifyQuotaError
from fme.report import EvidenceLine, VideoReport, TrackAdded, TrackReview, write_report
from fme.verify import evidence_verified, quote_verified

_DB_PATH = "data/fme.db"
_DEFAULT_CONFIG = "config.toml"
_MAX_EVIDENCE_FAILURES = 3
_SLIDESHOW_NOTE = "no video (photo slideshow) — caption/TikTok audio only"


def _evidence_lines(evidence: list, texts: dict[str, str]) -> list[EvidenceLine]:
    """Turn an item's quotes into report lines, each marked verified or not."""
    return [
        EvidenceLine(ev.source, ev.quote, quote_verified(ev.source, ev.quote, **texts))
        for ev in evidence
    ]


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
    load_dotenv()


@main.command()
@click.option("--dry-run", is_flag=True, help="Save extraction audit results and evidence without Spotify writes or sync completion.")
@click.option("--limit", type=int, default=None, help="Process at most N videos.")
@click.option("--only", default=None, help="Process only the given video ID.")
@click.option("--redo", default=None, help="Re-process the given video ID.")
@click.option("--refetch", is_flag=True, help="Re-download evidence even if cached.")
@click.option("--config", default=_DEFAULT_CONFIG, show_default=True)
def sync(
    dry_run: bool,
    limit: int | None,
    only: str | None,
    redo: str | None,
    refetch: bool,
    config: str,
) -> None:
    """Process new videos and add songs to the Spotify playlist."""
    cfg = _load_config(config)
    collection_url: str = cfg["tiktok"]["collection_url"]
    llm_model: str = cfg.get("llm", {}).get("model", "sonnet")
    timeout_s: int = cfg.get("llm", {}).get("timeout_s", 60)

    ev_cfg: dict = cfg.get("evidence", {})
    provider_name: str = ev_cfg.get("provider", "agy")
    if provider_name not in ("agy", "off"):
        raise click.ClickException(
            f"Unknown evidence provider {provider_name!r} in config.toml. Use \"agy\" or \"off\"."
        )

    videos = fetch_collection(collection_url)

    if only:
        videos = [v for v in videos if v.id == only]

    os.makedirs("data", exist_ok=True)
    db = Database(_DB_PATH)

    if redo:
        if not dry_run:
            db.reset_video(redo)
        videos = [v for v in videos if v.id == redo]

    unseen_ids = [v.id for v in videos] if dry_run and redo else db.unseen_videos([v.id for v in videos])
    unseen_id_set = set(unseen_ids)
    unseen = [v for v in videos if v.id in unseen_id_set]
    skipped_count = len(videos) - len(unseen)

    if dry_run and skipped_count:
        click.echo(
            f"{skipped_count} previously processed video(s) skipped (done/review/skipped). "
            "To audit one without changing sync state, use --dry-run --redo VIDEO_ID."
        )

    if limit:
        unseen = unseen[:limit]

    if dry_run and redo:
        click.echo(f"{len(unseen)} video(s) selected for dry-run redo.")
    else:
        click.echo(f"{len(unseen)} new video(s) found.")

    # --- Spotify setup (non-dry-run only) ---
    spotify_client = None
    playlist_id = None
    playlist_is_new = False
    existing_track_ids: set[str] = set()

    if not dry_run:
        client_id = os.environ.get("SPOTIFY_CLIENT_ID", "")
        if not client_id:
            raise click.ClickException(
                "SPOTIFY_CLIENT_ID is not set. Add it to your .env file."
            )
        try:
            spotify_client = SpotifyClient.from_auth(client_id)
            configured_id: str = cfg["spotify"].get("playlist_id", "")
            if configured_id:
                # Never create or look up by name when an ID is configured.
                playlist_id = configured_id
                try:
                    existing_track_ids = spotify_client.playlist_track_ids(playlist_id)
                except httpx.HTTPStatusError as e:
                    if e.response.status_code == 404:
                        raise click.ClickException(
                            f"Playlist {playlist_id} (spotify.playlist_id) was not found. "
                            "Check config.toml; no playlist was created."
                        ) from e
                    raise
            else:
                playlist_name: str = cfg["spotify"]["playlist_name"]
                public: bool = cfg["spotify"].get("public", False)
                playlist_id, playlist_is_new = spotify_client.get_or_create_playlist(playlist_name, public)
                click.echo(
                    f"Resolved playlist '{playlist_name}' by name: {playlist_id}\n"
                    f'Set playlist_id = "{playlist_id}" under [spotify] in config.toml to pin it.'
                )
                existing_track_ids = spotify_client.playlist_track_ids(playlist_id)
        except SpotifyQuotaError as e:
            raise click.ClickException(str(e)) from e

    min_match_score: float = cfg.get("review", {}).get("min_match_score", 0.85)
    review_floor: float = cfg.get("review", {}).get("review_floor", 0.70)

    # None when provider = "off": extraction then uses caption and attached track only.
    evidence_provider = None
    if provider_name == "agy":
        evidence_provider = AgyProvider(
            command=ev_cfg.get("command", "agy"),
            model=ev_cfg.get("model") or None,
            timeout_s=ev_cfg.get("timeout_s", 180),
        )

    video_reports: list[VideoReport] = []
    evidence_failures = 0  # consecutive videos whose evidence gathering failed
    abort_message = ""
    run_id = None
    if dry_run:
        run_id = db.start_dry_run(cfg, dict(limit=limit, only=only, redo=redo, refetch=refetch))
        click.echo(f"Dry-run audit saved in {_DB_PATH} (run {run_id}).")

    for v in unseen:
        click.echo(f"\n  {v.id}  {v.url}")

        if dry_run:
            db.start_dry_run_video(run_id, v)
        else:
            db.mark_seen(v)

        try:
            # --- Evidence gathering ---
            transcript = ""
            onscreen_text = ""
            no_video = False
            if evidence_provider is not None:
                # Evidence isn't Spotify state: dry runs read and write the cache too.
                cached_ev = db.get_evidence(v.id)
                if cached_ev is not None and not cached_ev.errors and not refetch:
                    transcript = cached_ev.transcript
                    onscreen_text = cached_ev.onscreen
                    no_video = cached_ev.provider == NO_VIDEO_PROVIDER
                    evidence_failures = 0
                else:
                    if cached_ev is not None and cached_ev.errors and not refetch:
                        click.echo(f"    cached evidence had errors, retrying: {cached_ev.errors}")
                    hints = " ".join(filter(None, [v.description, v.track] + (v.artists or [])))
                    click.echo("    gathering evidence…", nl=False)
                    try:
                        with tempfile.TemporaryDirectory(prefix="fme-ev-") as tmp:
                            video_path = download_video(v.url, Path(tmp))
                            evidence = evidence_provider.gather(video_path, hints)
                    except NoVideoStreamError:
                        # Photo slideshow: no video will ever exist, so cache empty evidence
                        # (no errors, never refetched) and extract from caption/track only.
                        no_video = True
                        evidence = Evidence(provider=NO_VIDEO_PROVIDER)
                        click.echo(f" {_SLIDESHOW_NOTE}")
                    if evidence.errors:
                        # Don't extract from the caption alone: mark the video so the next run retries it.
                        reason = "; ".join(evidence.errors)
                        click.echo(f" failed: {reason}")
                        evidence_failures += 1
                        if dry_run:
                            db.save_dry_run_error(run_id, v.id, f"evidence: {reason}")
                        else:
                            db.update_status(v.id, "error", f"evidence: {reason}")
                            video_reports.append(VideoReport(
                                video_id=v.id, url=v.url, status="error", error=f"evidence: {reason}",
                            ))
                        if evidence_failures >= _MAX_EVIDENCE_FAILURES:
                            abort_message = (
                                f"Stopped: evidence failed for {evidence_failures} videos in a row "
                                f"(last error: {reason}). Likely the Antigravity quota (check `agy usage`) "
                                "or a login problem. Failed videos are marked error and retry on the next run."
                            )
                            break
                        continue
                    if not no_video:
                        evidence_failures = 0
                    transcript = evidence.transcript
                    onscreen_text = evidence.onscreen
                    if not no_video:
                        click.echo(" done" if (transcript or onscreen_text) else " skipped")
                    db.save_evidence(v.id, evidence)

            # --- Extraction + resolution ---
            result = extract(
                description=v.description or "",
                track=v.track or "",
                artists=v.artists or [],
                uploader=v.uploader or "",
                transcript=transcript,
                onscreen_text=onscreen_text,
                model=llm_model,
                timeout_s=timeout_s,
            )
            if dry_run:
                db.save_dry_run_result(run_id, v.id, result)
            queries = resolve(result, cfg)

            # Texts a quote can be checked against, keyed by evidence source.
            texts = dict(
                caption=v.description or "",
                track=" ".join(filter(None, [v.track] + (v.artists or []))),
                transcript=transcript,
                onscreen=onscreen_text,
            )

            if queries:
                for q in queries:
                    note = "" if evidence_verified(q.evidence, **texts) else "  [quote not found in evidence]"
                    click.echo(f"    → {q.kind}: {q.artist!r} — {q.title!r}{note}")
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

            # Record what was extracted before touching Spotify.
            db.save_findings(v.id, result.items)

            # --- Spotify matching ---

            tracks_added: list[TrackAdded] = []
            review_items: list[TrackReview] = []
            matched_ids: list[str] = []       # new tracks to add to the playlist
            existing_ids: list[str] = []      # matched tracks already in the playlist

            market: str = cfg.get("spotify", {}).get("market", "US")

            def _accept(track_id: str, added: TrackAdded) -> None:
                """Account for a matched track: queue it for adding, or note it's already there."""
                if track_id in matched_ids or track_id in existing_ids:
                    return  # same track matched twice within this video
                if track_id in existing_track_ids:
                    added.already_in_playlist = True
                    existing_ids.append(track_id)
                else:
                    existing_track_ids.add(track_id)
                    matched_ids.append(track_id)
                tracks_added.append(added)

            for query in queries:
                ev_lines = _evidence_lines(query.evidence, texts)

                if query.for_review:
                    review_items.append(TrackReview(
                        title=query.title,
                        artist=query.artist,
                        kind=query.kind,
                        reason="rule_review",
                        evidence=ev_lines,
                    ))
                    continue

                if not evidence_verified(query.evidence, **texts):
                    review_items.append(TrackReview(
                        title=query.title,
                        artist=query.artist,
                        kind=query.kind,
                        reason="quote_not_in_evidence",
                        evidence=ev_lines,
                    ))
                    continue

                if query.kind in ("album", "artist"):
                    cm = find_collection_match(
                        spotify_client,
                        query,
                        review_floor=review_floor,
                        min_match_score=min_match_score,
                        market=market,
                    )
                    if cm is None:
                        review_items.append(TrackReview(
                            title=query.title,
                            artist=query.artist,
                            kind=query.kind,
                            reason="no_match",
                            evidence=ev_lines,
                        ))
                    elif not cm.tracks:
                        reason = "low_confidence" if cm.score < min_match_score else "no_tracks"
                        review_items.append(TrackReview(
                            title=query.title,
                            artist=query.artist,
                            kind=query.kind,
                            reason=reason,
                            candidate_name=cm.entity_name,
                            candidate_artist=cm.entity_artist,
                            evidence=ev_lines,
                        ))
                    else:
                        via_label = f"{query.kind}: {cm.entity_name}"
                        for track in cm.tracks:
                            _accept(track.track_id, TrackAdded(
                                title=track.name,
                                artist=track.artist,
                                kind=query.kind,
                                evidence=ev_lines,
                                via=via_label,
                                spotify_name=track.name,
                                spotify_artist=track.artist,
                                score=cm.score,
                            ))
                    continue

                match = find_match(spotify_client, query, review_floor=review_floor)
                if match is not None and match.score >= min_match_score:
                    _accept(match.track_id, TrackAdded(
                        title=query.title,
                        artist=query.artist,
                        kind=query.kind,
                        evidence=ev_lines,
                        spotify_name=match.candidate_name,
                        spotify_artist=match.candidate_artist,
                        score=match.score,
                    ))
                elif match is not None:
                    review_items.append(TrackReview(
                        title=query.title,
                        artist=query.artist,
                        kind=query.kind,
                        reason="low_confidence",
                        candidate_name=match.candidate_name,
                        candidate_artist=match.candidate_artist,
                        evidence=ev_lines,
                    ))
                else:
                    review_items.append(TrackReview(
                        title=query.title,
                        artist=query.artist,
                        kind=query.kind,
                        reason="no_match",
                        evidence=ev_lines,
                    ))

            if matched_ids:
                spotify_client.add_tracks(playlist_id, matched_ids, playlist_is_new=playlist_is_new)
                playlist_is_new = False
                click.echo(f"    added {len(matched_ids)} track(s) to Spotify")
            # Record immediately: a crash after this point must not lose the tracks.
            # `added` means "tracks accounted for by a video", so tracks that were already
            # in the playlist are recorded too.
            if matched_ids or existing_ids:
                db.save_added(v.id, matched_ids + existing_ids)

            # Status rules (F10 fix)
            if result.video_type == "not_music_rec":
                status = "skipped"
                status_reason: str | None = None
            elif not queries:
                status = "review"
                status_reason = "nothing_extracted"
            elif tracks_added:
                status = "done"
                status_reason = None
            else:
                status = "review"
                status_reason = None
            db.update_status(v.id, status, status_reason)

            video_reports.append(VideoReport(
                video_id=v.id,
                url=v.url,
                status=status,
                added=tracks_added,
                review=review_items,
                caption=v.description or "",
                attached_track=" — ".join(filter(None, [v.track, ", ".join(v.artists or [])])),
                note=_SLIDESHOW_NOTE if no_video else "",
            ))

        except Exception as e:
            import traceback
            click.echo(f"    error: {e}")
            click.echo(traceback.format_exc())
            if dry_run:
                db.save_dry_run_error(run_id, v.id, str(e))
            else:
                db.update_status(v.id, "error", str(e))
                video_reports.append(VideoReport(
                    video_id=v.id, url=v.url, status="error", error=str(e),
                ))

    if dry_run:
        db.finish_dry_run(run_id, "aborted" if abort_message else "completed")

    unaccounted: list[str] = []
    if not dry_run:
        # Playlist tracks that no video accounts for (the tool never removes them).
        try:
            accounted = db.added_track_ids()
            unaccounted = [
                label for tid, label in spotify_client.playlist_tracks(playlist_id).items()
                if tid not in accounted
            ]
        except Exception as e:  # don't lose the run's report over this
            click.echo(f"\ncould not list unaccounted playlist tracks: {e}")

    if not dry_run and (video_reports or unaccounted):
        os.makedirs("reports", exist_ok=True)
        report_path = Path(f"reports/{date.today().isoformat()}.md")
        write_report(video_reports, report_path, unaccounted=unaccounted)
        click.echo(f"\nReport written to {report_path}")

    if abort_message:
        raise click.ClickException(abort_message)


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


@main.command("spotify-top-tracks-check")
@click.option("--artist", "artist_name", default="Mazzy Star", show_default=True,
              help="Artist to look up.")
@click.option("--n", default=5, show_default=True, help="Number of top tracks to fetch.")
def spotify_top_tracks_check(artist_name: str, n: int) -> None:
    """Verify that artist_top_tracks works for this app in Spotify's development mode."""
    client_id = os.environ.get("SPOTIFY_CLIENT_ID", "")
    if not client_id:
        raise click.ClickException(
            "SPOTIFY_CLIENT_ID is not set. Add it to your .env file."
        )
    try:
        client = SpotifyClient.from_auth(client_id)

        click.echo(f"Searching for artist '{artist_name}'…")
        artists = client.search_artist(artist_name)
        if not artists:
            raise click.ClickException(f"No artist found for '{artist_name}'.")

        artist = artists[0]
        click.echo(f"Found: {artist['name']} (id={artist['id']})")

        click.echo(f"Fetching top {n} tracks…")
        tracks = client.artist_top_tracks(artist["id"], n=n)
        if not tracks:
            click.echo(
                "⚠  artist_top_tracks returned no tracks (likely 403 in dev mode).\n"
                "   Auto-adding artist queries will be skipped until the app leaves dev mode.\n"
                "   Artist items will be routed to the review report instead."
            )
        else:
            click.echo(f"\nTop {len(tracks)} track(s) for {artist['name']}:")
            for t in tracks:
                click.echo(f"  {t['name']}  ({', '.join(t['artists'])})")

    except SpotifyQuotaError as e:
        raise click.ClickException(str(e)) from e


@main.command()
@click.option("--fixture", default="tests/fixtures/collection_labeled.csv", show_default=True)
@click.option("--config", default=_DEFAULT_CONFIG, show_default=True)
@click.option("--min-score", type=float, default=0.75, show_default=True,
              help="Minimum fuzzy score (title+artist avg) to count as a match.")
@click.option("--with-evidence", "use_evidence", is_flag=True,
              help="Load cached transcript+onscreen from DB for each fixture row.")
def eval(fixture: str, config: str, min_score: float, use_evidence: bool) -> None:
    """Score extraction accuracy against the labeled fixture (no Spotify writes)."""
    import csv

    from fme.match import fuzzy_score

    cfg = _load_config(config)
    llm_model: str = cfg.get("llm", {}).get("model", "sonnet")
    timeout_s: int = cfg.get("llm", {}).get("timeout_s", 60)

    with open(fixture, newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("confidence") == "high"]

    if not rows:
        raise click.ClickException(f"No high-confidence rows found in {fixture}.")

    db = Database(_DB_PATH) if use_evidence else None

    matched = 0
    misses = []

    for row in rows:
        transcript = ""
        onscreen_text = ""
        if db is not None:
            cached_ev = db.get_evidence(row["video_id"])
            if cached_ev is not None:
                transcript = cached_ev.transcript or ""
                onscreen_text = cached_ev.onscreen or ""

        artists = [a for a in row["artists"].split("|") if a]
        result = extract(
            description=row["description"],
            track=row["track"],
            artists=artists,
            uploader=row["uploader"],
            transcript=transcript,
            onscreen_text=onscreen_text,
            model=llm_model,
            timeout_s=timeout_s,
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
