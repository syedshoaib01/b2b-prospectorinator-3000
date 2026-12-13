"""QA Audit Step 4.2: Parsing, normalization, dedupe, and HTML signal checks."""

import asyncio
from pathlib import Path

import httpx
import respx

from prospector.audit.html import extract_html_signals
from prospector.audit.probe import probe_website
from prospector.config import load_config
from prospector.db import init_db, upsert_lead
from prospector.models import LeadIn, Outcome, Source
from prospector.normalize import extract_domain_key, normalize_phone
from tests.conftest import qa_test_resolver


def test_qa_phone_and_domain_parsing() -> None:
    cfg = load_config(Path("config"))

    assert normalize_phone("+91 98480 00001") == "+919848000001"
    assert normalize_phone("9848000002") == "+919848000002"
    assert normalize_phone("09848000003") == "+919848000003"
    assert normalize_phone("0091-98480-00004") == "+919848000004"
    assert normalize_phone("040-23351234") == "+914023351234"
    assert normalize_phone("1800-123-4567") is None
    assert normalize_phone("+1 415 555 0100") is None

    assert (
        extract_domain_key(
            "https://www.nestatelier.test/portfolio",
            social_hosts=cfg.filtering.social_hosts,
            blocklist=cfg.blocklist,
            free_domain_suffixes=cfg.filtering.free_domain_suffixes,
        )
        == "nestatelier.test"
    )
    assert (
        extract_domain_key(
            "https://sub.studio.co.in/contact",
            social_hosts=cfg.filtering.social_hosts,
            blocklist=cfg.blocklist,
            free_domain_suffixes=cfg.filtering.free_domain_suffixes,
        )
        == "studio.co.in"
    )
    assert (
        extract_domain_key(
            "https://sites.google.com/view/hyd-studio/home",
            social_hosts=cfg.filtering.social_hosts,
            blocklist=cfg.blocklist,
            free_domain_suffixes=cfg.filtering.free_domain_suffixes,
        )
        == "sites.google.com/view/hyd-studio"
    )
    assert (
        extract_domain_key(
            "https://instagram.com/studiomarigold.test",
            social_hosts=cfg.filtering.social_hosts,
            blocklist=cfg.blocklist,
            free_domain_suffixes=cfg.filtering.free_domain_suffixes,
        )
        is None
    )
    assert (
        extract_domain_key(
            "https://www.justdial.com/Hyderabad/listing",
            social_hosts=cfg.filtering.social_hosts,
            blocklist=cfg.blocklist,
            free_domain_suffixes=cfg.filtering.free_domain_suffixes,
        )
        is None
    )


def test_qa_social_and_aggregator_listings_stay_separate(tmp_path: Path) -> None:
    cfg = load_config(Path("config"))
    conn = init_db(tmp_path / "prospector.sqlite3")
    try:
        entries = [
            ("Insta Studio One", "https://instagram.com/studio_one.test"),
            ("Insta Studio Two", "https://instagram.com/studio_two.test"),
            ("Justdial Listing One", "https://www.justdial.com/Hyderabad/one"),
            ("Justdial Listing Two", "https://www.justdial.com/Hyderabad/two"),
        ]
        ids: list[int] = []
        for name, url in entries:
            dk = extract_domain_key(
                url,
                social_hosts=cfg.filtering.social_hosts,
                blocklist=cfg.blocklist,
                free_domain_suffixes=cfg.filtering.free_domain_suffixes,
            )
            assert dk is None
            lead_id, is_dup = upsert_lead(
                conn,
                LeadIn(
                    source=Source.CSV,
                    niche="interior_design",
                    city="hyderabad",
                    name=name,
                    website_url=url,
                    domain_key=dk,
                ),
            )
            assert is_dup is False
            ids.append(lead_id)
        assert len(set(ids)) == 4
    finally:
        conn.close()


def test_qa_newsletter_search_forms_rejected_and_contact_whatsapp_detected(
    tmp_path: Path,
) -> None:
    cfg = load_config(Path("config"))

    html = """
    <html><body>
      <form class="search-form"><input type="text"><input type="email"></form>
      <form id="newsletter-signup"><input type="text"><input type="email"></form>
    </body></html>
    """
    sig = extract_html_signals(html, base_url="https://studio.test/", is_homepage=True)
    assert sig.has_enquiry_form is False

    async def _run() -> None:
        with respx.mock(assert_all_called=True) as mock:
            mock.get("https://studio.test/").mock(
                return_value=httpx.Response(
                    200,
                    text=(
                        "<html><head><meta name='viewport' content='width=device-width'></head>"
                        "<body><a href='/contact-us'>Contact</a></body></html>"
                    ),
                )
            )
            mock.get("https://studio.test/contact-us").mock(
                return_value=httpx.Response(
                    200,
                    text="<html><body><a href='https://wa.me/919848000001'>Chat</a></body></html>",
                )
            )
            async with httpx.AsyncClient() as client:
                res = await probe_website(
                    client,
                    "https://studio.test/",
                    config=cfg,
                    resolver=qa_test_resolver,
                )
                assert res.outcome == Outcome.LIVE
                assert res.signals.has_mobile_viewport is True
                assert res.signals.has_whatsapp is True

    asyncio.run(_run())
