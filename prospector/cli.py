"""CLI entrypoint for the B2B lead prospector."""

from pathlib import Path
from typing import Optional

import typer

from prospector.config import load_config
from prospector.models import Source
from prospector.settings import ConfigError, load_settings

app = typer.Typer(add_completion=False, help="Discover, audit, and score B2B leads.")


@app.command()
def main(
    niche: Optional[str] = typer.Option(None, "--niche", help="Target niche key from config."),
    city: Optional[str] = typer.Option(None, "--city", help="Target city key from config."),
    source: Source = typer.Option(
        Source.ALL,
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
    config_dir = Path("config")
    try:
        config = load_config(config_dir)
        settings = load_settings()
        if not purge_places:
            if not niche or not city:
                raise ConfigError("Both --niche and --city are required unless --purge-places is set.")
            config.validate_target(niche, city)
            settings.validate_for_source(source)
    except ConfigError as exc:
        typer.echo(f"Configuration error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    typer.echo(
        f"Configured run: niche={niche}, city={city}, source={source.value}, "
        f"rescore={rescore}, limit={limit}, purge_places={purge_places}"
    )
