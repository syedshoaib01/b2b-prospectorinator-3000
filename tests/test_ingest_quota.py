"""Phase 3 tests: CSV import, monthly quota guards, and Places ingestion."""

import asyncio
import logging
from pathlib import Path
import shutil

import httpx
import pytest
import respx

from prospector.config import load_config
from prospector.db import init_db
from prospector.ingest.csv_import import load_csv_leads
from prospector.ingest.places import (
    PLACES_FIELD_MASK,
    PLACES_TEXT_SEARCH_URL,
    fetch_places_leads,
)
from prospector.quota import get_usage, reserve_quota


def test_csv_import_bom_aliases_and_invalid_values(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    cfg = load_config(Path("config"))
    imports_dir = tmp_path / "imports"
    imports_dir.mkdir()
    csv_file = imports_dir / "leads.csv"
    csv_file.write_text(
        "\ufeffBusiness_Name,National_Phone,URL,Address,Rating,Reviews,Category,Business_Status\n"
        "Alpha Studio,9848000001,https://alpha.test,Jubilee Hills,4.6,15,Interior Designer,OPERATIONAL\n"
        ",9848000002,https://noname.test,Road 2,4.0,5,Interior Designer,OPERATIONAL\n"
        "Bad Values Studio,12345,http://badvals.test,Road 3,not-a-float,bad-int,,\n",
        encoding="utf-8",
    )

    with caplog.at_level(logging.WARNING):
        leads = load_csv_leads(imports_dir, niche="interior_design", city="hyderabad", config=cfg)

    assert len(leads) == 2
    assert leads[0].name == "Alpha Studio"
    assert leads[0].phone_e164 == "+919848000001"
    assert leads[0].domain_key == "alpha.test"
    assert leads[0].rating == 4.6
    assert leads[0].user_rating_count == 15

    assert leads[1].name == "Bad Values Studio"
    assert leads[1].phone_e164 is None
    assert leads[1].rating is None
    assert leads[1].user_rating_count == 0
    assert "missing business name" in caplog.text


def test_quota_month_rollover(tmp_path: Path) -> None:
    conn = init_db(tmp_path / "prospector.sqlite3")
    try:
        assert reserve_quota(conn, limit=2, month="2026-11") is True
        assert reserve_quota(conn, limit=2, month="2026-11") is True
        assert reserve_quota(conn, limit=2, month="2026-11") is False
        assert get_usage(conn, month="2026-11") == 2

        # New month starts at 0.
        assert get_usage(conn, month="2026-12") == 0
        assert reserve_quota(conn, limit=2, month="2026-12") is True
        assert get_usage(conn, month="2026-12") == 1
    finally:
        conn.close()


def _make_places_config(tmp_path: Path, *, max_calls: int = 850):
    cfg_dir = tmp_path / "config"
    shutil.copytree(Path("config"), cfg_dir)
    cfg = load_config(cfg_dir)
    cfg.places.max_enterprise_calls_per_month = max_calls
    cfg.niches["interior_design"].queries = ["interior designers in {locality}, {city}"]
    cfg.cities["hyderabad"].localities = ["Jubilee Hills"]
    return cfg


def test_places_field_mask_pagination_and_cap_halt(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _make_places_config(tmp_path, max_calls=850)
    conn = init_db(tmp_path / "prospector.sqlite3")
    conn.execute(
        "INSERT INTO api_usage (month, sku, request_count) VALUES ('2026-12', 'text_search_enterprise', 848)"
    )
    conn.commit()

    seen_headers: list[str] = []
    seen_tokens: list[str | None] = []

    async def _run() -> None:
        with respx.mock(assert_all_called=True) as mock:
            def handler(request: httpx.Request) -> httpx.Response:
                seen_headers.append(request.headers["X-Goog-FieldMask"])
                import json

                payload = json.loads(request.content.decode("utf-8"))
                seen_tokens.append(payload.get("pageToken"))
                return httpx.Response(
                    200,
                    json={
                        "places": [
                            {
                                "id": f"pid-{len(seen_headers)}",
                                "displayName": {"text": f"Studio {len(seen_headers)}"},
                                "formattedAddress": "Jubilee Hills, Hyderabad",
                                "businessStatus": "OPERATIONAL",
                                "types": ["interior_designer"],
                                "googleMapsUri": "https://maps.google.com/?cid=1",
                                "nationalPhoneNumber": f"984800000{len(seen_headers)}",
                                "websiteUri": f"https://studio{len(seen_headers)}.test",
                                "rating": 4.7,
                                "userRatingCount": 30,
                            }
                        ],
                        "nextPageToken": f"tok-{len(seen_headers)}",
                    },
                )

            route = mock.post(PLACES_TEXT_SEARCH_URL).mock(side_effect=handler)

            async with httpx.AsyncClient() as client:
                with caplog.at_level(logging.WARNING):
                    res1 = await fetch_places_leads(
                        client,
                        conn,
                        niche="interior_design",
                        city="hyderabad",
                        config=cfg,
                        api_key="DUMMY-SECRET-PLACES-KEY",
                        backoff_base_seconds=0.0,
                        month="2026-12",
                    )
                    assert res1.calls_made == 2
                    assert res1.quota_halted is True
                    assert len(res1.leads) == 2
                    assert get_usage(conn, month="2026-12") == 850
                    assert route.call_count == 2

                    # Rerun at cap makes 0 requests.
                    res2 = await fetch_places_leads(
                        client,
                        conn,
                        niche="interior_design",
                        city="hyderabad",
                        config=cfg,
                        api_key="DUMMY-SECRET-PLACES-KEY",
                        backoff_base_seconds=0.0,
                        month="2026-12",
                    )
                    assert res2.calls_made == 0
                    assert res2.quota_halted is True
                    assert route.call_count == 2

    try:
        asyncio.run(_run())
        assert seen_headers == [PLACES_FIELD_MASK, PLACES_FIELD_MASK]
        assert seen_tokens == [None, "tok-1"]
        assert "DUMMY-SECRET-PLACES-KEY" not in caplog.text
    finally:
        conn.close()


def test_places_429_retries_consume_quota_and_403_stops(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _make_places_config(tmp_path, max_calls=10)
    conn = init_db(tmp_path / "prospector.sqlite3")

    async def _run() -> None:
        with respx.mock(assert_all_called=True) as mock:
            mock.post(PLACES_TEXT_SEARCH_URL).mock(
                side_effect=[
                    httpx.Response(429, json={"error": {"message": "rate limit"}}),
                    httpx.Response(
                        200,
                        json={
                            "places": [
                                {
                                    "id": "pid-ok",
                                    "displayName": {"text": "Recovered Studio"},
                                }
                            ]
                        },
                    ),
                ]
            )
            async with httpx.AsyncClient() as client:
                res = await fetch_places_leads(
                    client,
                    conn,
                    niche="interior_design",
                    city="hyderabad",
                    config=cfg,
                    api_key="SECRET-KEY-999",
                    backoff_base_seconds=0.0,
                    month="2026-12",
                )
            assert res.calls_made == 2
            assert get_usage(conn, month="2026-12") == 2
            assert len(res.leads) == 1

        # Separate check: 403 stops without retrying and does not log key.
        with respx.mock(assert_all_called=True) as mock:
            route = mock.post(PLACES_TEXT_SEARCH_URL).mock(
                return_value=httpx.Response(403, json={"error": {"message": "forbidden"}})
            )
            async with httpx.AsyncClient() as client:
                with caplog.at_level(logging.ERROR):
                    res = await fetch_places_leads(
                        client,
                        conn,
                        niche="interior_design",
                        city="hyderabad",
                        config=cfg,
                        api_key="SECRET-KEY-999",
                        backoff_base_seconds=0.0,
                        month="2026-12",
                    )
            assert route.call_count == 1
            assert res.calls_made == 1
            assert res.leads == []

    try:
        asyncio.run(_run())
        assert "SECRET-KEY-999" not in caplog.text
    finally:
        conn.close()
