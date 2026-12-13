"""CLI entrypoint for the B2B lead prospector."""

from enum import StrEnum
from typing import Optional

import typer


class SourceOption(StrEnum):
    """CLI input source selector."""

    PLACES = "places"
    CSV = "csv"
    ALL = "all"


app = typer.Typer(add_completion=False, help="Discover, audit, and score B2B leads.")


@app.command()
def main(
    niche: Optional[str] = typer.Option(None, "--niche", help="Target niche key from config."),
    city: Optional[str] = typer.Option(None, "--city", help="Target city key from config."),
    source: SourceOption = typer.Option(
        SourceOption.ALL,
        "--source",
        case_sensitive=False,
        help="Lead ingestion source.",
    ),
    rescore: bool = typer.Option(
        False,
        "--rescore",
        help="Re-audit existing leads for this niche and city.",
    ),
    limit: Optional[int] = typer.Option(
        None,
        "--limit",
        min=1,
        help="Audit at most N pending leads.",
    ),
    purge_places: bool = typer.Option(
        False,
        "--purge-places",
        help="Null expired Google Places content, then exit.",
    ),
) -> None:
    """Run the B2B prospecting pipeline."""
    typer.echo(
        f"Stub CLI: niche={niche}, city={city}, source={source.value}, "
        f"rescore={rescore}, limit={limit}, purge_places={purge_places}"
    )
