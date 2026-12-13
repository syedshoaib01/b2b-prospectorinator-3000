"""QA Audit Step 4.6: SSRF private-IP refusal, offline exit 3, log sanitization, and --purge-places."""

import asyncio
import logging
from pathlib import Path
import shutil

import httpx
import pytest
import respx
from typer.testing import CliRunner

from prospector.audit.pagespeed import PAGESPEED_URL, fetch_pagespeed
from prospector.audit.probe import CONNECTIVITY_URL, probe_website
from prospector.cli import app
from prospector.config import load_config
from prospector.db import init_db, save_audit, upsert_lead
from prospector.models import LeadIn, LeadStatus, Outcome, ProbeResult, Score, Source
from tests.conftest import QAWorkspace


def test_qa_ssrf_refuses_loopback_and_private_redirects(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    shutil.copytree(Path("config"), cfg_dir)
    cfg = load_config(cfg_dir)

    async def _resolver(host: str) -> list[str]:
        if host == "loopback-target.test":
            return ["127.0.0.1"]
        if host == "private-target.test":
            return ["10.0.0.1"]
        return ["93.184.216.34"]

    async def _run() -> None:
        with respx.mock(assert_all_called=True) as mock:
            mock.get("https://redir-loopback.test/").mock(
                return_value=httpx.Response(302, headers={"Location": "http://127.0.0.1/admin"})
            )
            mock.get("https://redir-private-host.test/").mock(
                return_value=httpx.Response(
                    302, headers={"Location": "https://private-target.test/internal"}
                )
            )
            async with httpx.AsyncClient() as client:
                r1 = await probe_website(
                    client, "https://redir-loopback.test/", config=cfg, resolver=_resolver
                )
                assert r1.outcome == Outcome.UNREACHABLE
                assert "Non-global" in (r1.error or "")

                r2 = await probe_website(
                    client,
                    "https://redir-private-host.test/",
                    config=cfg,
                    resolver=_resolver,
                )
                assert r2.outcome == Outcome.UNREACHABLE
                assert "Non-global" in (r2.error or "")

                r3 = await probe_website(
                    client, "https://loopback-target.test/", config=cfg, resolver=_resolver
                )
                assert r3.outcome == Outcome.UNREACHABLE
                assert "Non-global" in (r3.error or "")

    asyncio.run(_run())


def test_qa_offline_connectivity_leaves_pending_and_exits_3(
    qa_workspace: QAWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Keep only a single failing-DNS lead in imports
    (qa_workspace.data_dir / "imports" / "mock_leads.csv").write_text(
        "name,phone,website,address,rating,reviews,category,business_status\n"
        "Dream Spaces,09848000003,http://dreamspaces-dead.test,Miyapur,3.9,8,Interior,OPERATIONAL\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(qa_workspace.root)

    from tests.conftest import qa_test_resolver

    monkeypatch.setattr("prospector.audit.probe.default_resolver", qa_test_resolver)

    runner = CliRunner()
    with respx.mock(assert_all_called=True) as mock:
        mock.get(CONNECTIVITY_URL).mock(side_effect=httpx.ConnectError("offline"))
        result = runner.invoke(
            app,
            ["--niche", "interior_design", "--city", "hyderabad", "--source", "csv"],
        )

    assert result.exit_code == 3

    conn = init_db(qa_workspace.data_dir / "db" / "prospector.sqlite3")
    try:
        row = conn.execute("SELECT status FROM leads WHERE name = 'Dream Spaces'").fetchone()
        assert row is not None
        assert row["status"] == LeadStatus.PENDING.value
    finally:
        conn.close()


def test_qa_sentinel_api_keys_never_appear_in_logs(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cfg_dir = tmp_path / "config"
    shutil.copytree(Path("config"), cfg_dir)
    cfg = load_config(cfg_dir)
    cfg.pagespeed.backoff_base_seconds = 0

    sentinel_psi = "QA-SENTINEL-PSI-SECRET-XYZ"

    async def _run() -> None:
        with respx.mock(assert_all_called=True) as mock:
            mock.get(PAGESPEED_URL).mock(return_value=httpx.Response(500))
            async with httpx.AsyncClient() as client:
                with caplog.at_level(logging.DEBUG):
                    await fetch_pagespeed(
                        client,
                        "https://example.test/",
                        config=cfg.pagespeed,
                        api_key=sentinel_psi,
                    )

    asyncio.run(_run())
    assert sentinel_psi not in caplog.text


def test_qa_purge_places_cli_keeps_place_id_and_clears_content(
    qa_workspace: QAWorkspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = init_db(qa_workspace.data_dir / "db" / "prospector.sqlite3")
    try:
        lead_id, _ = upsert_lead(
            conn,
            LeadIn(
                source=Source.PLACES,
                niche="interior_design",
                city="hyderabad",
                name="Expired Places Studio",
                place_id="qa-place-keep-1",
                address="Road No 1, Jubilee Hills",
                phone_raw="9848000077",
                phone_e164="+919848000077",
                website_url="https://expiredplaces.test",
                domain_key="expiredplaces.test",
                maps_uri="https://maps.google.com/?cid=77",
                business_status="OPERATIONAL",
                rating=4.6,
                user_rating_count=45,
            ),
        )
        save_audit(
            conn,
            lead_id,
            status=LeadStatus.AUDITED,
            probe=ProbeResult(
                outcome=Outcome.LIVE,
                final_url="https://expiredplaces.test/",
                is_https=True,
            ),
            score=Score(website_gap=1, business_activity=2, ability_to_pay=2, auto_score=5),
        )
        conn.execute(
            "UPDATE leads SET places_fetched_at = datetime('now', '-31 days') WHERE id = ?",
            (lead_id,),
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.chdir(qa_workspace.root)
    runner = CliRunner()
    res = runner.invoke(app, ["--purge-places"])
    assert res.exit_code == 0, res.output
    assert "Purged 1" in res.output

    conn = init_db(qa_workspace.data_dir / "db" / "prospector.sqlite3")
    try:
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        audit = conn.execute("SELECT * FROM audits WHERE lead_id = ?", (lead_id,)).fetchone()
        assert row["place_id"] == "qa-place-keep-1"
        assert row["status"] == LeadStatus.PURGED.value
        assert row["name"] is None
        assert row["address"] is None
        assert row["phone_raw"] is None
        assert row["phone_e164"] is None
        assert row["website_url"] is None
        assert row["domain_key"] is None
        assert row["maps_uri"] is None
        assert row["rating"] is None
        assert row["user_rating_count"] == 0
        assert audit["final_url"] is None
    finally:
        conn.close()
