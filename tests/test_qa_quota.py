"""QA Audit Step 4.4: Places quota halt, field mask, pagination max_pages=3, and queries x localities."""

import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import shutil

import httpx
import pytest
import respx
from typer.testing import CliRunner

from prospector.cli import app
from prospector.config import load_config
from prospector.db import init_db
from prospector.ingest.places import PLACES_TEXT_SEARCH_URL, fetch_places_leads
from prospector.quota import get_usage, reserve_quota
from tests.conftest import QAWorkspace

EXACT_FIELD_MASK = (
    "places.id,places.displayName,places.formattedAddress,places.businessStatus,"
    "places.types,places.googleMapsUri,places.nationalPhoneNumber,places.websiteUri,"
    "places.rating,places.userRatingCount,nextPageToken"
)


def test_qa_places_quota_halt_cli_and_rerun_and_rollover_and_429(
    qa_workspace: QAWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.chdir(qa_workspace.root)
    monkeypatch.setenv("GOOGLE_PLACES_API_KEY", "QA-DUMMY-PLACES-KEY")

    current_month = datetime.now(timezone.utc).strftime("%Y-%m")
    conn = init_db(qa_workspace.data_dir / "db" / "prospector.sqlite3")
    conn.execute(
        "INSERT INTO api_usage (month, sku, request_count) VALUES (?, 'text_search_enterprise', 848)",
        (current_month,),
    )
    conn.commit()
    conn.close()

    seen_masks: list[str] = []

    def _places_handler(request: httpx.Request) -> httpx.Response:
        seen_masks.append(request.headers["X-Goog-FieldMask"])
        n = len(seen_masks)
        return httpx.Response(
            200,
            json={
                "places": [
                    {
                        "id": f"qa-pid-{n}",
                        "displayName": {"text": f"QA Places Studio {n}"},
                        "formattedAddress": "Jubilee Hills, Hyderabad",
                        "businessStatus": "OPERATIONAL",
                        "types": ["interior_designer"],
                        "googleMapsUri": f"https://maps.google.com/?cid={n}",
                        "nationalPhoneNumber": f"984810000{n}",
                        "websiteUri": None,
                        "rating": 4.5,
                        "userRatingCount": 20,
                    }
                ],
                "nextPageToken": f"next-tok-{n}",
            },
        )

    runner = CliRunner()
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(PLACES_TEXT_SEARCH_URL).mock(side_effect=_places_handler)
        with caplog.at_level(logging.WARNING):
            res1 = runner.invoke(
                app,
                ["--niche", "interior_design", "--city", "hyderabad", "--source", "places"],
            )

    assert res1.exit_code == 0, res1.output
    assert route.call_count == 2
    assert seen_masks == [EXACT_FIELD_MASK, EXACT_FIELD_MASK]
    assert "850" in caplog.text and "halting Places calls" in caplog.text
    assert "QA-DUMMY-PLACES-KEY" not in caplog.text

    conn = init_db(qa_workspace.data_dir / "db" / "prospector.sqlite3")
    try:
        assert get_usage(conn, month=current_month) == 850
    finally:
        conn.close()

    exports_after_first = list((qa_workspace.data_dir / "exports").glob("*.xlsx"))
    assert len(exports_after_first) == 1

    # Rerun at cap: 0 HTTP requests made, exit 0
    with respx.mock(assert_all_called=False) as mock:
        rerun_route = mock.post(PLACES_TEXT_SEARCH_URL).mock(
            side_effect=AssertionError("Must not call Places API when quota is exhausted")
        )
        res2 = runner.invoke(
            app,
            ["--niche", "interior_design", "--city", "hyderabad", "--source", "places"],
        )
        assert rerun_route.call_count == 0
    assert res2.exit_code == 0, res2.output

    # New month starts at 0 and 429 retry consumes quota
    conn = init_db(qa_workspace.data_dir / "db" / "prospector.sqlite3")
    try:
        assert get_usage(conn, month="2099-01") == 0
        assert reserve_quota(conn, limit=850, month="2099-01") is True
        assert get_usage(conn, month="2099-01") == 1

        cfg = load_config(qa_workspace.config_dir)
        cfg.niches["interior_design"].queries = ["interior designers in {locality}, {city}"]
        cfg.cities["hyderabad"].localities = ["Jubilee Hills"]

        async def _run_429() -> None:
            with respx.mock(assert_all_called=True) as mock:
                mock.post(PLACES_TEXT_SEARCH_URL).mock(
                    side_effect=[
                        httpx.Response(429, json={"error": {"message": "rate limit"}}),
                        httpx.Response(
                            200,
                            json={
                                "places": [
                                    {"id": "pid-429-ok", "displayName": {"text": "Retry OK"}}
                                ]
                            },
                        ),
                    ]
                )
                async with httpx.AsyncClient() as client:
                    out = await fetch_places_leads(
                        client,
                        conn,
                        niche="interior_design",
                        city="hyderabad",
                        config=cfg,
                        api_key="QA-DUMMY-PLACES-KEY",
                        backoff_base_seconds=0.0,
                        month="2099-02",
                    )
                    assert out.calls_made == 2
                    assert len(out.leads) == 1

        asyncio.run(_run_429())
        assert get_usage(conn, month="2099-02") == 2
    finally:
        conn.close()


def test_qa_places_max_pages_3_and_all_queries_x_localities(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    shutil.copytree(Path("config"), cfg_dir)
    cfg = load_config(cfg_dir)
    cfg.niches["interior_design"].queries = [
        "q1 in {locality}, {city}",
        "q2 in {locality}, {city}",
    ]
    cfg.cities["hyderabad"].localities = ["Jubilee Hills", "Banjara Hills"]

    conn = init_db(tmp_path / "prospector.sqlite3")
    seen_requests: list[tuple[str, str | None, str]] = []

    async def _run() -> None:
        with respx.mock(assert_all_called=True) as mock:
            def _handler(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode("utf-8"))
                idx = len(seen_requests) + 1
                seen_requests.append(
                    (
                        body["textQuery"],
                        body.get("pageToken"),
                        request.headers["X-Goog-FieldMask"],
                    )
                )
                # Always return nextPageToken so pagination must stop solely due to max_pages=3
                return httpx.Response(
                    200,
                    json={
                        "places": [
                            {
                                "id": f"pid-multi-{idx}",
                                "displayName": {"text": f"Studio Multi {idx}"},
                            }
                        ],
                        "nextPageToken": f"tok-always-{idx}",
                    },
                )

            mock.post(PLACES_TEXT_SEARCH_URL).mock(side_effect=_handler)
            async with httpx.AsyncClient() as client:
                res = await fetch_places_leads(
                    client,
                    conn,
                    niche="interior_design",
                    city="hyderabad",
                    config=cfg,
                    api_key="QA-DUMMY-PLACES-KEY",
                    backoff_base_seconds=0.0,
                    month="2026-12",
                )
                assert res.quota_halted is False
                assert res.calls_made == 12  # 2 queries x 2 localities x 3 max_pages
                assert len(res.leads) == 12

    try:
        asyncio.run(_run())
    finally:
        conn.close()

    expected_queries = [
        "q1 in Jubilee Hills, Hyderabad",
        "q1 in Banjara Hills, Hyderabad",
        "q2 in Jubilee Hills, Hyderabad",
        "q2 in Banjara Hills, Hyderabad",
    ]
    assert [q for q, _, _ in seen_requests] == [
        q for q in expected_queries for _ in range(3)
    ]
    for i in range(4):
        chunk = seen_requests[i * 3 : (i + 1) * 3]
        assert chunk[0][1] is None
        assert chunk[1][1] is not None
        assert chunk[2][1] is not None
        assert all(mask == EXACT_FIELD_MASK for _, _, mask in chunk)
