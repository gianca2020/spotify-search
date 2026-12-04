import click

from fme.db import Database
from fme.tiktok import fetch_collection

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

    import os
    os.makedirs("data", exist_ok=True)
    db = Database(_DB_PATH)
    unseen_ids = db.unseen_videos([v.id for v in videos])
    unseen = [v for v in videos if v.id in set(unseen_ids)]

    if limit:
        unseen = unseen[:limit]

    click.echo(f"{len(unseen)} new video(s) found.")
    for v in unseen:
        click.echo(f"  {v.id}  {v.url}")

    if dry_run:
        return

    for v in unseen:
        db.mark_seen(v)
