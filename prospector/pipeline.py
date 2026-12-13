"""Async prospecting pipeline orchestration."""

import asyncio
from collections.abc import Awaitable, Callable
import logging
from pathlib import Path
import resource
import sqlite3

import httpx

from prospector.audit.pagespeed import fetch_pagespeed
from prospector.audit.probe import (
    ConnectivityChecker,
    ConnectivityOfflineError,
    Resolver,
    probe_website,
)
from prospector.config import AppConfig, load_config
from prospector.db import (
    get_pending_leads,
    init_db,
    reset_for_rescore,
    save_audit,
    upsert_lead,
)
from prospector.export import export_batch
from prospector.filtering import evaluate_lead
from prospector.ingest.csv_import import load_csv_leads
from prospector.ingest.places import fetch_places_leads
from prospector.models import LeadStatus, Outcome, RunSummary, Source
from prospector.scoring import score_lead
from prospector.settings import load_settings

logger = logging.getLogger(__name__)


async def _process_one_lead(
    row: sqlite3.Row,
    *,
    sem: asyncio.Semaphore,
    client: httpx.AsyncClient,
    conn: sqlite3.Connection,
    config: AppConfig,
    city: str,
    psi_api_key: str | None,
    resolver: Resolver | None,
    connectivity: ConnectivityChecker,
    summary: RunSummary,
) -> None:
    async with sem:
        lead_id = int(row["id"])
        name = str(row["name"] or "")
        address = row["address"]
        website_url = row["website_url"]
        business_status = row["business_status"]
        rating = float(row["rating"]) if row["rating"] is not None else None
        user_rating_count = int(row["user_rating_count"] or 0)
        location_count = int(row["location_count"] or 1)
        lead_source = Source(str(row["source"]))

        decision = evaluate_lead(
            name=name,
            address=address,
            website_url=website_url,
            business_status=business_status,
            user_rating_count=user_rating_count,
            location_count=location_count,
            city=city,
            config=config,
        )
        if decision.excluded:
            save_audit(
                conn,
                lead_id,
                status=LeadStatus.FILTERED,
                exclusion_reason=decision.reason,
                high_value_boutique=decision.high_value_boutique,
            )
            summary.filtered += 1
            return

        try:
            probe = await probe_website(
                client,
                website_url,
                config=config,
                resolver=resolver,
                connectivity=connectivity,
            )
            if probe.outcome == Outcome.BOT_BLOCKED:
                save_audit(
                    conn,
                    lead_id,
                    status=LeadStatus.BLOCKED,
                    high_value_boutique=decision.high_value_boutique,
                    probe=probe,
                )
                summary.blocked += 1
                return

            pagespeed = None
            if probe.outcome == Outcome.LIVE:
                target_url = probe.final_url or website_url
                if target_url:
                    pagespeed = await fetch_pagespeed(
                        client,
                        target_url,
                        config=config.pagespeed,
                        api_key=psi_api_key,
                    )

            score = score_lead(
                source=lead_source,
                business_status=business_status,
                website_url=website_url,
                rating=rating,
                user_rating_count=user_rating_count,
                high_value_boutique=decision.high_value_boutique,
                probe=probe,
                pagespeed=pagespeed,
                config=config,
            )
            save_audit(
                conn,
                lead_id,
                status=LeadStatus.AUDITED,
                high_value_boutique=decision.high_value_boutique,
                probe=probe,
                pagespeed=pagespeed,
                score=score,
            )
            summary.audited += 1
        except ConnectivityOfflineError:
            raise
        except Exception as exc:
            logger.warning(
                "Lead %d failed during audit: %s", lead_id, type(exc).__name__
            )
            save_audit(
                conn,
                lead_id,
                status=LeadStatus.ERROR,
                high_value_boutique=decision.high_value_boutique,
                error=type(exc).__name__,
            )
            summary.errors += 1


async def run_pipeline(
    *,
    niche: str,
    city: str,
    source: Source,
    data_dir: Path,
    config_dir: Path,
    rescore: bool = False,
    limit: int | None = None,
    resolver: Callable[[str], Awaitable[list[str]]] | None = None,
) -> RunSummary:
    """Execute ingestion, deduplication, filtering, audit, scoring, and export."""
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    config = load_config(config_dir)
    config.validate_target(niche, city)
    settings = load_settings()
    settings.validate_for_source(source)

    summary = RunSummary()
    conn = init_db(data_dir / "db" / "prospector.sqlite3")
    try:
        async with httpx.AsyncClient() as client:
            if source in (Source.CSV, Source.ALL):
                csv_leads = load_csv_leads(
                    data_dir / "imports",
                    niche=niche,
                    city=city,
                    config=config,
                )
                for lead in csv_leads:
                    _, is_dup = upsert_lead(conn, lead)
                    if is_dup:
                        summary.duplicates += 1
                    else:
                        summary.ingested += 1

            if source in (Source.PLACES, Source.ALL):
                assert settings.google_places_api_key is not None
                places_res = await fetch_places_leads(
                    client,
                    conn,
                    niche=niche,
                    city=city,
                    config=config,
                    api_key=settings.google_places_api_key.get_secret_value(),
                )
                summary.places_calls = places_res.calls_made
                summary.quota_halted = places_res.quota_halted
                for lead in places_res.leads:
                    _, is_dup = upsert_lead(conn, lead)
                    if is_dup:
                        summary.duplicates += 1
                    else:
                        summary.ingested += 1

            if rescore:
                reset_for_rescore(conn, niche=niche, city=city)

            pending_rows = get_pending_leads(
                conn, niche=niche, city=city, limit=limit
            )
            sem = asyncio.Semaphore(config.audit.concurrency)
            connectivity = ConnectivityChecker()
            psi_key = (
                settings.pagespeed_api_key.get_secret_value()
                if settings.pagespeed_api_key is not None
                else None
            )

            queue: asyncio.Queue[sqlite3.Row] = asyncio.Queue()
            for row in pending_rows:
                queue.put_nowait(row)

            async def _worker() -> None:
                while True:
                    try:
                        row = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    try:
                        await _process_one_lead(
                            row,
                            sem=sem,
                            client=client,
                            conn=conn,
                            config=config,
                            city=city,
                            psi_api_key=psi_key,
                            resolver=resolver,
                            connectivity=connectivity,
                            summary=summary,
                        )
                    finally:
                        queue.task_done()

            worker_count = min(config.audit.concurrency, len(pending_rows))
            tasks = [asyncio.create_task(_worker()) for _ in range(worker_count)]
            if tasks:
                try:
                    await asyncio.gather(*tasks)
                except BaseException:
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    raise

            xlsx_path, csv_path = export_batch(
                conn,
                niche=niche,
                city=city,
                exports_dir=data_dir / "exports",
            )
            summary.xlsx_path = xlsx_path
            summary.csv_path = csv_path
    finally:
        conn.close()

    peak_rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    logger.info(
        "Run complete: ingested=%d duplicates=%d audited=%d blocked=%d "
        "filtered=%d errors=%d places_calls=%d quota_halted=%s peak_rss_mb=%.1f",
        summary.ingested,
        summary.duplicates,
        summary.audited,
        summary.blocked,
        summary.filtered,
        summary.errors,
        summary.places_calls,
        summary.quota_halted,
        peak_rss_mb,
    )
    return summary
