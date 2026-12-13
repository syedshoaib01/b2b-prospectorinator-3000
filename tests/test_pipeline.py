"""Phase 6 tests: pipeline orchestration, SQLite resume, rescore, limit, and exit codes."""

import asyncio
from pathlib import Path
import shutil
import socket

import httpx
import pytest
import respx
from typer.testing import CliRunner

from prospector.audit.pagespeed import PAGESPEED_URL
from prospector.audit.probe import CONNECTIVITY_URL, probe_website
from prospector.cli import app
from prospector.db import init_db
from prospector.models import Source
from prospector.pipeline import run_pipeline


class _AbortRunError(BaseException):
    """Custom BaseException simulating a mid-run process abort."""


async def _public_resolver(host: str) -> list[str]:
    if host == "dead.test":
        raise socket.gaierror("DNS failure")
    return ["93.184.216.34"]


def _setup_workspace(tmp_path: Path, rows_csv: str, *, concurrency: int = 5) -> tuple[Path, Path]:
    config_dir = tmp_path / "config"
    shutil.copytree(Path("config"), config_dir)
    cfg_path = config_dir / "config.yaml"
    text = cfg_path.read_text(encoding="utf-8")
    text = text.replace("concurrency: 5", f"concurrency: {concurrency}")
    text = text.replace("backoff_base_seconds: 2", "backoff_base_seconds: 0")
    cfg_path.write_text(text, encoding="utf-8")

    data_dir = tmp_path / "data"
    (data_dir / "imports").mkdir(parents=True)
    (data_dir / "exports").mkdir(parents=True)
    (data_dir / "db").mkdir(parents=True)
    (data_dir / "imports" / "leads.csv").write_text(rows_csv, encoding="utf-8")
    return data_dir, config_dir


def test_pipeline_resume_after_abort_and_rescore_and_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = ["name,phone,website,address,rating,reviews,category,business_status"]
    for idx in range(1, 8):
        rows.append(
            f"Studio {idx},98480000{idx:02d},https://studio{idx}.test,Hyderabad,4.5,20,Interior,OPERATIONAL"
        )
    data_dir, config_dir = _setup_workspace(tmp_path, "\n".join(rows) + "\n", concurrency=1)

    call_count = 0

    async def _flaky_probe(client, website_url, *, config, resolver=None, connectivity=None):
        nonlocal call_count
        call_count += 1
        if call_count == 5:
            raise _AbortRunError("Simulated crash on 5th lead")
        return await probe_website(
            client, website_url, config=config, resolver=resolver, connectivity=connectivity
        )

    monkeypatch.setattr("prospector.pipeline.probe_website", _flaky_probe)

    with respx.mock(assert_all_called=False) as mock:
        for idx in range(1, 8):
            mock.get(f"https://studio{idx}.test/").mock(
                return_value=httpx.Response(
                    200,
                    text="<html><head><meta name='viewport' content='width=device-width'></head></html>",
                )
            )
        mock.get(PAGESPEED_URL).mock(
            return_value=httpx.Response(
                200,
                json={"lighthouseResult": {"categories": {"performance": {"score": 0.8}, "seo": {"score": 0.9}}}},
            )
        )

        with pytest.raises(_AbortRunError):
            asyncio.run(
                run_pipeline(
                    niche="interior_design",
                    city="hyderabad",
                    source=Source.CSV,
                    data_dir=data_dir,
                    config_dir=config_dir,
                    resolver=_public_resolver,
                )
            )

    conn = init_db(data_dir / "db" / "prospector.sqlite3")
    before = {
        r["id"]: (r["status"], r["audited_at"])
        for r in conn.execute(
            "SELECT l.id, l.status, a.audited_at FROM leads l LEFT JOIN audits a ON a.lead_id = l.id ORDER BY l.id"
        ).fetchall()
    }
    conn.close()
    audited_before = {lid: ts for lid, (st, ts) in before.items() if st == "AUDITED"}
    assert len(audited_before) == 4

    # Restore real probe and rerun with --limit 2 first, then finish remaining 1.
    monkeypatch.setattr("prospector.pipeline.probe_website", probe_website)
    with respx.mock(assert_all_called=True) as mock:
        for idx in range(5, 7):
            mock.get(f"https://studio{idx}.test/").mock(
                return_value=httpx.Response(200, text="<html></html>")
            )
        mock.get(PAGESPEED_URL).mock(
            return_value=httpx.Response(200, json={"lighthouseResult": {"categories": {}}})
        )
        res_limit = asyncio.run(
            run_pipeline(
                niche="interior_design",
                city="hyderabad",
                source=Source.CSV,
                data_dir=data_dir,
                config_dir=config_dir,
                limit=2,
                resolver=_public_resolver,
            )
        )
        assert res_limit.audited == 2
        assert res_limit.duplicates == 7

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://studio7.test/").mock(
            return_value=httpx.Response(200, text="<html></html>")
        )
        mock.get(PAGESPEED_URL).mock(
            return_value=httpx.Response(200, json={"lighthouseResult": {"categories": {}}})
        )
        res_rest = asyncio.run(
            run_pipeline(
                niche="interior_design",
                city="hyderabad",
                source=Source.CSV,
                data_dir=data_dir,
                config_dir=config_dir,
                resolver=_public_resolver,
            )
        )
        assert res_rest.audited == 1

    conn = init_db(data_dir / "db" / "prospector.sqlite3")
    after = {
        r["id"]: (r["status"], r["audited_at"])
        for r in conn.execute(
            "SELECT l.id, l.status, a.audited_at FROM leads l LEFT JOIN audits a ON a.lead_id = l.id ORDER BY l.id"
        ).fetchall()
    }
    total_rows = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
    conn.close()
    assert total_rows == 7
    for lid, ts in audited_before.items():
        assert after[lid] == ("AUDITED", ts)

    # --rescore re-audits existing leads (limited to 1)
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://studio1.test/").mock(
            return_value=httpx.Response(200, text="<html></html>")
        )
        mock.get(PAGESPEED_URL).mock(
            return_value=httpx.Response(200, json={"lighthouseResult": {"categories": {}}})
        )
        res_rescore = asyncio.run(
            run_pipeline(
                niche="interior_design",
                city="hyderabad",
                source=Source.CSV,
                data_dir=data_dir,
                config_dir=config_dir,
                rescore=True,
                limit=1,
                resolver=_public_resolver,
            )
        )
        assert res_rescore.audited == 1


def test_pipeline_lead_exception_sets_error_and_offline_exits_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv_text = (
        "name,phone,website,address,rating,reviews,category,business_status\n"
        "Boom Studio,9848000001,https://boom.test,Hyderabad,4.5,20,Interior,OPERATIONAL\n"
        "Good Studio,9848000002,,Hyderabad,4.5,20,Interior,OPERATIONAL\n"
    )
    data_dir, config_dir = _setup_workspace(tmp_path, csv_text, concurrency=1)

    async def _boom_probe(client, website_url, *, config, resolver=None, connectivity=None):
        if website_url == "https://boom.test":
            raise RuntimeError("unexpected parser bug")
        return await probe_website(
            client, website_url, config=config, resolver=resolver, connectivity=connectivity
        )

    monkeypatch.setattr("prospector.pipeline.probe_website", _boom_probe)
    summary = asyncio.run(
        run_pipeline(
            niche="interior_design",
            city="hyderabad",
            source=Source.CSV,
            data_dir=data_dir,
            config_dir=config_dir,
            resolver=_public_resolver,
        )
    )
    assert summary.errors == 1
    assert summary.audited == 1

    # CLI exit code 3 when offline, and --purge-places exit code 0
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    (data_dir / "imports" / "leads.csv").write_text(
        "name,phone,website,address,rating,reviews,category,business_status\n"
        "Offline Studio,9848000099,https://dead.test,Hyderabad,4.5,20,Interior,OPERATIONAL\n",
        encoding="utf-8",
    )

    async def _always_dead_probe(client, website_url, *, config, resolver=None, connectivity=None):
        return await probe_website(
            client,
            website_url,
            config=config,
            resolver=_public_resolver,
            connectivity=connectivity,
        )

    monkeypatch.setattr("prospector.pipeline.probe_website", _always_dead_probe)
    with respx.mock(assert_all_called=True) as mock:
        mock.get(CONNECTIVITY_URL).mock(side_effect=httpx.ConnectError("offline"))
        result = runner.invoke(
            app,
            ["--niche", "interior_design", "--city", "hyderabad", "--source", "csv"],
        )
        assert result.exit_code == 3

    purge_result = runner.invoke(app, ["--purge-places"])
    assert purge_result.exit_code == 0
