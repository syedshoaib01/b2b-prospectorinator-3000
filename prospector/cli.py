"""CLI entrypoint for the B2B lead prospector."""

import asyncio
import logging
from pathlib import Path
from typing import Optional

import typer

from prospector.audit.probe import ConnectivityOfflineError
from prospector.config import load_config
from prospector.db import init_db, purge_expired_places
from prospector.models import Source
from prospector.pipeline import run_pipeline
from prospector.settings import ConfigError, load_settings

app = typer.Typer(add_completion=False, help="Discover, audit, and score B2B leads.")


def _default_data_dir() -> Path:
    if Path("/.dockerenv").exists() and Path("/data").is_dir():
        return Path("/data")
    return Path("data")


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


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
    _configure_logging()
    config_dir = Path("config")
    data_dir = _default_data_dir()

    try:
        config = load_config(config_dir)
        if purge_places:
            conn = init_db(data_dir / "db" / "prospector.sqlite3")
            try:
                purged = purge_expired_places(
                    conn, retention_days=config.places.content_retention_days
                )
            finally:
                conn.close()
            typer.echo(f"Purged {purged} expired Places leads.")
            return

        if not niche or not city:
            raise ConfigError(
                "Both --niche and --city are required unless --purge-places is set."
            )
        config.validate_target(niche, city)
        settings = load_settings()
        settings.validate_for_source(source)

        summary = asyncio.run(
            run_pipeline(
                niche=niche,
                city=city,
                source=source,
                data_dir=data_dir,
                config_dir=config_dir,
                rescore=rescore,
                limit=limit,
            )
        )
        typer.echo(
            f"Done: ingested={summary.ingested} duplicates={summary.duplicates} "
            f"audited={summary.audited} blocked={summary.blocked} "
            f"filtered={summary.filtered} errors={summary.errors}"
        )
    except ConfigError as exc:
        typer.echo(f"Configuration error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except ConnectivityOfflineError as exc:
        typer.echo(f"Host network offline: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    except KeyboardInterrupt as exc:
        typer.echo("Interrupted.", err=True)
        raise typer.Exit(code=130) from exc
