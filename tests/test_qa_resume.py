"""QA Audit Step 4.3: SQLite resume on BaseException and full-batch export."""

import asyncio
import csv
from pathlib import Path

from openpyxl import load_workbook
import pytest
import respx

from prospector.audit.probe import probe_website
from prospector.db import init_db
from prospector.models import Source
from prospector.pipeline import run_pipeline
from tests.conftest import QAWorkspace, qa_test_resolver


class _SimulatedCrash(BaseException):
    """Custom BaseException simulating mid-run process interruption."""


def test_qa_sqlite_resume_and_full_batch_export(
    qa_workspace: QAWorkspace,
    qa_mock_network,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = qa_workspace.config_dir / "config.yaml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8").replace("concurrency: 5", "concurrency: 1"),
        encoding="utf-8",
    )

    probe_calls = 0

    async def _crash_on_fifth(client, website_url, *, config, resolver=None, connectivity=None):
        nonlocal probe_calls
        probe_calls += 1
        if probe_calls == 5:
            raise _SimulatedCrash("Crash on 5th lead reaching probe")
        return await probe_website(
            client, website_url, config=config, resolver=resolver, connectivity=connectivity
        )

    monkeypatch.setattr("prospector.pipeline.probe_website", _crash_on_fifth)

    with respx.mock(assert_all_called=False) as mock:
        qa_mock_network(mock)
        with pytest.raises(_SimulatedCrash):
            asyncio.run(
                run_pipeline(
                    niche="interior_design",
                    city="hyderabad",
                    source=Source.CSV,
                    data_dir=qa_workspace.data_dir,
                    config_dir=qa_workspace.config_dir,
                    resolver=qa_test_resolver,
                )
            )

    conn = init_db(qa_workspace.data_dir / "db" / "prospector.sqlite3")
    try:
        before_rows = conn.execute(
            """
            SELECT l.id, l.name, l.status, a.audited_at
            FROM leads l
            LEFT JOIN audits a ON a.lead_id = l.id
            ORDER BY l.id
            """
        ).fetchall()
    finally:
        conn.close()

    audited_before = {
        r["id"]: (r["name"], r["status"], r["audited_at"])
        for r in before_rows
        if r["status"] in ("AUDITED", "BLOCKED", "FILTERED")
    }
    pending_before = [r["name"] for r in before_rows if r["status"] == "PENDING"]
    assert len(audited_before) >= 4
    assert len(pending_before) > 0

    # Restore real probe and rerun; already-processed leads must NOT be requested again.
    already_done_urls = {
        "https://www.nestatelier.test/",
        "https://urbanshield.test/",
    }
    probed_on_rerun: list[str | None] = []

    async def _recording_probe(client, website_url, *, config, resolver=None, connectivity=None):
        probed_on_rerun.append(website_url)
        return await probe_website(
            client, website_url, config=config, resolver=resolver, connectivity=connectivity
        )

    monkeypatch.setattr("prospector.pipeline.probe_website", _recording_probe)

    with respx.mock(assert_all_called=False) as mock:
        qa_mock_network(mock)
        summary = asyncio.run(
            run_pipeline(
                niche="interior_design",
                city="hyderabad",
                source=Source.CSV,
                data_dir=qa_workspace.data_dir,
                config_dir=qa_workspace.config_dir,
                resolver=qa_test_resolver,
            )
        )

    assert not any(u in already_done_urls for u in probed_on_rerun)

    assert summary.duplicates == 15
    assert summary.ingested == 0
    assert summary.errors == 0

    conn = init_db(qa_workspace.data_dir / "db" / "prospector.sqlite3")
    try:
        total_leads = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
        after_rows = {
            r["id"]: (r["name"], r["status"], r["audited_at"])
            for r in conn.execute(
                """
                SELECT l.id, l.name, l.status, a.audited_at
                FROM leads l
                LEFT JOIN audits a ON a.lead_id = l.id
                """
            ).fetchall()
        }
    finally:
        conn.close()

    assert total_leads == 13
    for lead_id, snapshot in audited_before.items():
        assert after_rows[lead_id] == snapshot

    # Resumed run export must contain ALL stored leads for niche + city, not just resumed ones.
    assert summary.xlsx_path is not None and summary.xlsx_path.exists()
    assert summary.csv_path is not None and summary.csv_path.exists()

    wb = load_workbook(summary.xlsx_path, data_only=False)
    assert wb["Actionable Shortlist"].max_row == 11  # header + all 10 AUDITED leads
    assert wb["Manual Check (WAF Blocked)"].max_row == 2
    assert wb["Filtered & Chains"].max_row == 3

    with summary.csv_path.open("r", encoding="utf-8", newline="") as handle:
        csv_rows = list(csv.DictReader(handle))
    assert len(csv_rows) == 10
