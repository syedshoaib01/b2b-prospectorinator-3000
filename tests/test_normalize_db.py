"""Phase 2 tests: phone/domain normalization and SQLite storage."""

from pathlib import Path
import sqlite3

import pytest

from prospector.config import load_config
from prospector.db import (
    get_pending_leads,
    init_db,
    purge_expired_places,
    reset_for_rescore,
    save_audit,
    upsert_lead,
)
from prospector.models import (
    CMS,
    HtmlSignals,
    LeadIn,
    LeadStatus,
    Outcome,
    PageSpeedResult,
    ProbeResult,
    Score,
    Source,
)
from prospector.normalize import extract_domain_key, extract_host, normalize_phone


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("+91 98480 00001", "+919848000001"),
        ("9848000002", "+919848000002"),
        ("09848000003", "+919848000003"),
        ("0091-98480-00004", "+919848000004"),
        ("040-23351234", "+914023351234"),
        ("1800 123 456", None),
        ("1800 123 4567", None),
        ("1860 123 456", None),
        ("+1 415 555 0100", None),
        ("0000000000", None),
        ("12345", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_phone_table(raw: str | None, expected: str | None) -> None:
    assert normalize_phone(raw) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.nestatelier.test/", "nestatelier.test"),
        ("HTTP://Sub.NestAtelier.test:8080/contact?a=1", "nestatelier.test"),
        ("https://studio.co.in/about", "studio.co.in"),
        ("https://www.sub.studio.org.in/", "studio.org.in"),
        ("https://shop.firm.co.uk/items", "firm.co.uk"),
        ("https://a.b.com.au/", "b.com.au"),
        ("https://mystudio.wixsite.com/home", "mystudio.wixsite.com"),
        ("https://sites.google.com/view/my-studio/home", "sites.google.com/view/my-studio"),
        ("https://instagram.com/studiomarigold", None),
        ("https://www.houzz.com/pro/studio-one", None),
        ("https://www.houzz.in/professionals/studio-two", None),
        ("https://www.justdial.com/Hyderabad/listing", None),
        ("mailto:hello@studio.test", None),
        ("", None),
    ],
)
def test_extract_domain_key_table(url: str | None, expected: str | None) -> None:
    cfg = load_config(Path("config"))
    got = extract_domain_key(
        url,
        social_hosts=cfg.filtering.social_hosts,
        blocklist=cfg.blocklist,
        free_domain_suffixes=cfg.filtering.free_domain_suffixes,
    )
    assert got == expected


def test_extract_host_keeps_social_and_blocklist_hosts() -> None:
    assert extract_host("https://www.houzz.in/pro/alpha") == "houzz.in"
    assert extract_host("https://sub.justdial.com/hyderabad") == "sub.justdial.com"


def test_shared_social_and_houzz_hosts_do_not_merge(tmp_path: Path) -> None:
    cfg = load_config(Path("config"))
    conn = init_db(tmp_path / "prospector.sqlite3")
    try:
        urls = [
            ("Insta A", "https://instagram.com/studio_a"),
            ("Insta B", "https://instagram.com/studio_b"),
            ("Houzz Com A", "https://www.houzz.com/pro/studio-a"),
            ("Houzz Com B", "https://www.houzz.com/pro/studio-b"),
            ("Houzz In A", "https://www.houzz.in/pro/studio-c"),
            ("Houzz In B", "https://www.houzz.in/pro/studio-d"),
        ]
        ids = []
        for name, url in urls:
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
        assert len(set(ids)) == len(urls)
    finally:
        conn.close()


def test_three_key_dedupe_and_location_count(tmp_path: Path) -> None:
    conn = init_db(tmp_path / "prospector.sqlite3")
    try:
        # 1. Initial insert with domain + phone
        id1, dup1 = upsert_lead(
            conn,
            LeadIn(
                source=Source.CSV,
                niche="interior_design",
                city="hyderabad",
                name="Nest Studio Atelier",
                phone_raw="9848000001",
                phone_e164="+919848000001",
                website_url="https://nestatelier.test",
                domain_key="nestatelier.test",
            ),
        )
        assert dup1 is False

        # 2. Dedupe by domain_key with a different phone -> fills nothing already set, increments location_count
        id2, dup2 = upsert_lead(
            conn,
            LeadIn(
                source=Source.CSV,
                niche="interior_design",
                city="hyderabad",
                name="Nest Studio Branch 2",
                phone_raw="9848000010",
                phone_e164="+919848000010",
                website_url="http://nestatelier.test/contact",
                domain_key="nestatelier.test",
                address="Jubilee Hills",
            ),
        )
        assert dup2 is True
        assert id2 == id1

        # 3. Separate lead owns another phone; merging by place_id must not steal it
        other_id, _ = upsert_lead(
            conn,
            LeadIn(
                source=Source.CSV,
                niche="interior_design",
                city="hyderabad",
                name="Other Studio",
                phone_e164="+919848000099",
                domain_key="otherstudio.test",
            ),
        )
        assert other_id != id1

        # 4. Dedupe by phone_e164 adds place_id
        id3, dup3 = upsert_lead(
            conn,
            LeadIn(
                source=Source.PLACES,
                niche="interior_design",
                city="hyderabad",
                name="Ignored Override",
                place_id="place-nest-1",
                phone_e164="+919848000001",
            ),
        )
        assert dup3 is True
        assert id3 == id1

        # 5. Dedupe by place_id trying to copy other_id's domain_key must not overwrite or collide
        id4, dup4 = upsert_lead(
            conn,
            LeadIn(
                source=Source.PLACES,
                niche="interior_design",
                city="hyderabad",
                name="Nest Places",
                place_id="place-nest-1",
                domain_key="otherstudio.test",
            ),
        )
        assert dup4 is True
        assert id4 == id1

        row = conn.execute("SELECT * FROM leads WHERE id = ?", (id1,)).fetchone()
        assert row["name"] == "Nest Studio Atelier"
        assert row["address"] == "Jubilee Hills"
        assert row["place_id"] == "place-nest-1"
        assert row["domain_key"] == "nestatelier.test"
        assert row["location_count"] == 2
    finally:
        conn.close()


def test_save_audit_atomic_rollback_leaves_lead_pending(tmp_path: Path) -> None:
    conn = init_db(tmp_path / "prospector.sqlite3")
    try:
        lead_id, _ = upsert_lead(
            conn,
            LeadIn(
                source=Source.CSV,
                niche="interior_design",
                city="hyderabad",
                name="Atomic Studio",
                domain_key="atomic.test",
            ),
        )
        # Force the second statement inside save_audit (INSERT INTO audits) to fail.
        conn.execute(
            """
            CREATE TRIGGER fail_audit_insert BEFORE INSERT ON audits
            BEGIN
              SELECT RAISE(ABORT, 'forced failure');
            END;
            """
        )
        with pytest.raises(sqlite3.IntegrityError, match="forced failure"):
            save_audit(
                conn,
                lead_id,
                status=LeadStatus.AUDITED,
                probe=ProbeResult(outcome=Outcome.LIVE, is_https=True, cms=CMS.CUSTOM, signals=HtmlSignals()),
                pagespeed=PageSpeedResult(mobile_perf_score=80, mobile_seo_score=90, lcp_seconds=2.1),
                score=Score(website_gap=0, business_activity=1, ability_to_pay=1, auto_score=2),
            )
        row = conn.execute("SELECT status FROM leads WHERE id = ?", (lead_id,)).fetchone()
        assert row["status"] == LeadStatus.PENDING.value
        assert conn.execute("SELECT COUNT(*) FROM audits").fetchone()[0] == 0
    finally:
        conn.close()


def test_rescore_and_purge_places(tmp_path: Path) -> None:
    conn = init_db(tmp_path / "prospector.sqlite3")
    try:
        lead_id, _ = upsert_lead(
            conn,
            LeadIn(
                source=Source.PLACES,
                niche="interior_design",
                city="hyderabad",
                name="Old Places Studio",
                place_id="place-old-1",
                address="Road 1",
                phone_e164="+919848000055",
                website_url="https://oldplaces.test",
                domain_key="oldplaces.test",
                maps_uri="https://maps.google.com/?cid=1",
                business_status="OPERATIONAL",
                rating=4.5,
                user_rating_count=20,
            ),
        )
        save_audit(
            conn,
            lead_id,
            status=LeadStatus.AUDITED,
            probe=ProbeResult(
                outcome=Outcome.LIVE,
                final_url="https://oldplaces.test/",
                is_https=True,
                signals=HtmlSignals(instagram_url="https://instagram.com/old"),
            ),
            score=Score(website_gap=1, business_activity=2, ability_to_pay=2, auto_score=5),
        )
        assert len(get_pending_leads(conn, niche="interior_design", city="hyderabad")) == 0

        reset_count = reset_for_rescore(conn, niche="interior_design", city="hyderabad")
        assert reset_count == 1
        assert len(get_pending_leads(conn, niche="interior_design", city="hyderabad")) == 1

        # Backdate places_fetched_at to 31 days ago and purge.
        conn.execute(
            "UPDATE leads SET places_fetched_at = datetime('now', '-31 days') WHERE id = ?",
            (lead_id,),
        )
        purged = purge_expired_places(conn, retention_days=30)
        assert purged == 1
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        assert row["place_id"] == "place-old-1"
        assert row["status"] == LeadStatus.PURGED.value
        assert row["name"] is None
        assert row["domain_key"] is None
        assert row["phone_e164"] is None

        # A later Places hit refreshes the purged row back to PENDING.
        refreshed_id, is_dup = upsert_lead(
            conn,
            LeadIn(
                source=Source.PLACES,
                niche="interior_design",
                city="hyderabad",
                name="Refreshed Studio",
                place_id="place-old-1",
            ),
        )
        assert refreshed_id == lead_id
        assert is_dup is True
        refreshed = conn.execute("SELECT status, name FROM leads WHERE id = ?", (lead_id,)).fetchone()
        assert refreshed["status"] == LeadStatus.PENDING.value
        assert refreshed["name"] == "Refreshed Studio"
    finally:
        conn.close()
