import click


@click.group()
def main() -> None:
    """For My Ears: TikTok collection → Spotify playlist."""


@main.command()
@click.option("--dry-run", is_flag=True, help="Fetch and show new videos without writing to DB or Spotify.")
@click.option("--limit", type=int, default=None, help="Process at most N videos.")
@click.option("--only", default=None, help="Process only the given video ID.")
@click.option("--redo", default=None, help="Re-process the given video ID.")
def sync(dry_run: bool, limit: int | None, only: str | None, redo: str | None) -> None:
    """Process new videos and add songs to the Spotify playlist."""
    click.echo("sync: not yet implemented")
