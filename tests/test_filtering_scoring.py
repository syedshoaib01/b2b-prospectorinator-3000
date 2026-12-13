"""Phase 4 tests: pure filtering, boutique tagging, and scoring boundary checks."""

from pathlib import Path

import pytest

from prospector.config import load_config
from prospector.filtering import evaluate_lead, is_high_value_boutique
from prospector.models import (
    CMS,
    HtmlSignals,
    Outcome,
    PageSpeedResult,
    ProbeResult,
    Source,
)
from prospector.scoring import score_lead


def _cfg():
    return load_config(Path("config"))


def test_filtering_order_and_rules() -> None:
    cfg = _cfg()

    # 1. CLOSED_PERMANENTLY wins even if blocklisted
    d1 = evaluate_lead(
        name="Closed Justdial",
        address="Jubilee Hills",
        website_url="https://www.justdial.com/x",
        business_status="CLOSED_PERMANENTLY",
        user_rating_count=1000,
        location_count=5,
        city="hyderabad",
        config=cfg,
    )
    assert d1.excluded is True
    assert d1.reason == "CLOSED_PERMANENTLY"

    # 2. Blocklist exact and subdomain match parsed from website_url directly
    for url in ("https://justdial.com/a", "https://hyd.justdial.com/a"):
        d2 = evaluate_lead(
            name="Listing",
            address="Hyderabad",
            website_url=url,
            business_status="OPERATIONAL",
            user_rating_count=50,
            location_count=1,
            city="hyderabad",
            config=cfg,
        )
        assert d2.excluded is True
        assert d2.reason == "BLOCKLIST_AGGREGATOR"

    # Houzz is in social_hosts, not blocklist
    d_houzz = evaluate_lead(
        name="Studio Houzz",
        address="Hyderabad",
        website_url="https://www.houzz.in/pro/studio",
        business_status="OPERATIONAL",
        user_rating_count=50,
        location_count=1,
        city="hyderabad",
        config=cfg,
    )
    assert d_houzz.excluded is False

    # 3. Chain boundaries: 800 vs 801
    d_800 = evaluate_lead(
        name="Mega Experience Centre",
        address="Hyderabad",
        website_url="https://mega.test",
        business_status="OPERATIONAL",
        user_rating_count=800,
        location_count=1,
        city="hyderabad",
        config=cfg,
    )
    assert d_800.excluded is False

    d_801_kw = evaluate_lead(
        name="Mega Experience Centre",
        address="Hyderabad",
        website_url="https://mega.test",
        business_status="OPERATIONAL",
        user_rating_count=801,
        location_count=1,
        city="hyderabad",
        config=cfg,
    )
    assert d_801_kw.excluded is True
    assert d_801_kw.reason == "ENTERPRISE_CHAIN"

    d_801_loc2 = evaluate_lead(
        name="Rao Design House",
        address="Begumpet",
        website_url="https://rao.test",
        business_status="OPERATIONAL",
        user_rating_count=801,
        location_count=2,
        city="hyderabad",
        config=cfg,
    )
    assert d_801_loc2.excluded is False

    d_801_loc3 = evaluate_lead(
        name="Rao Design House",
        address="Begumpet",
        website_url="https://rao.test",
        business_status="OPERATIONAL",
        user_rating_count=801,
        location_count=3,
        city="hyderabad",
        config=cfg,
    )
    assert d_801_loc3.excluded is True
    assert d_801_loc3.reason == "ENTERPRISE_CHAIN"


def test_boutique_word_boundaries_and_name_only_luxury() -> None:
    cfg = _cfg()
    # "Villa" in address does NOT trigger boutique
    assert (
        is_high_value_boutique(
            name="Plain Interiors",
            address="Villa No. 5, Begumpet, Hyderabad",
            city="hyderabad",
            config=cfg,
        )
        is False
    )
    # "Villa" in name DOES trigger boutique
    assert (
        is_high_value_boutique(
            name="Vista Villa Interiors",
            address="Tellapur, Hyderabad",
            city="hyderabad",
            config=cfg,
        )
        is True
    )
    # Locality in address triggers boutique
    assert (
        is_high_value_boutique(
            name="Plain Interiors",
            address="Road 10, Jubilee Hills, Hyderabad",
            city="hyderabad",
            config=cfg,
        )
        is True
    )


def _good_probe() -> ProbeResult:
    return ProbeResult(
        outcome=Outcome.LIVE,
        http_status=200,
        final_url="https://studio.test/",
        is_https=True,
        cms=CMS.CUSTOM,
        signals=HtmlSignals(
            has_whatsapp=True,
            has_enquiry_form=True,
            has_mobile_viewport=True,
        ),
    )


@pytest.mark.parametrize(
    ("perf", "expected_gap"),
    [
        (44, 2),
        (45, 1),
        (69, 1),
        (70, 0),
        (None, 1),
    ],
)
def test_website_gap_perf_boundaries(perf: int | None, expected_gap: int) -> None:
    cfg = _cfg()
    ps = PageSpeedResult(mobile_perf_score=perf) if perf is not None else None
    sc = score_lead(
        source=Source.CSV,
        business_status="OPERATIONAL",
        website_url="https://studio.test",
        rating=4.0,
        user_rating_count=10,
        high_value_boutique=False,
        probe=_good_probe(),
        pagespeed=ps,
        config=cfg,
    )
    assert sc is not None
    assert sc.website_gap == expected_gap


@pytest.mark.parametrize(
    ("outcome", "is_https", "viewport", "whatsapp", "form", "expected_gap"),
    [
        (Outcome.NO_WEBSITE, False, False, False, False, 2),
        (Outcome.SOCIAL_ONLY, True, False, False, False, 2),
        (Outcome.UNREACHABLE, False, False, False, False, 2),
        (Outcome.HTTP_ERROR, True, False, False, False, 2),
        (Outcome.LIVE, False, True, True, True, 2),
        (Outcome.LIVE, True, False, True, True, 1),
        (Outcome.LIVE, True, True, False, False, 1),
        (Outcome.LIVE, True, True, True, False, 0),
        (Outcome.LIVE, True, True, False, True, 0),
    ],
)
def test_website_gap_conditions(
    outcome: Outcome,
    is_https: bool,
    viewport: bool,
    whatsapp: bool,
    form: bool,
    expected_gap: int,
) -> None:
    cfg = _cfg()
    probe = ProbeResult(
        outcome=outcome,
        is_https=is_https,
        signals=HtmlSignals(
            has_mobile_viewport=viewport,
            has_whatsapp=whatsapp,
            has_enquiry_form=form,
        ),
    )
    sc = score_lead(
        source=Source.CSV,
        business_status="OPERATIONAL",
        website_url="https://studio.test" if outcome != Outcome.NO_WEBSITE else None,
        rating=4.0,
        user_rating_count=10,
        high_value_boutique=False,
        probe=probe,
        pagespeed=PageSpeedResult(mobile_perf_score=85) if outcome == Outcome.LIVE else None,
        config=cfg,
    )
    assert sc is not None
    assert sc.website_gap == expected_gap


@pytest.mark.parametrize(
    ("reviews", "has_presence", "status", "source", "expected_activity"),
    [
        (2, True, "OPERATIONAL", Source.CSV, 0),
        (3, True, "OPERATIONAL", Source.CSV, 1),
        (14, True, "OPERATIONAL", Source.CSV, 1),
        (15, True, "OPERATIONAL", Source.CSV, 2),
        (15, False, "OPERATIONAL", Source.CSV, 1),
        (30, True, None, Source.CSV, 2),
        (30, True, None, Source.PLACES, 0),
        (30, True, "CLOSED_TEMPORARILY", Source.PLACES, 0),
    ],
)
def test_business_activity_boundaries(
    reviews: int,
    has_presence: bool,
    status: str | None,
    source: Source,
    expected_activity: int,
) -> None:
    cfg = _cfg()
    probe = (
        _good_probe()
        if has_presence
        else ProbeResult(outcome=Outcome.NO_WEBSITE, signals=HtmlSignals())
    )
    sc = score_lead(
        source=source,
        business_status=status,
        website_url="https://studio.test" if has_presence else None,
        rating=4.0,
        user_rating_count=reviews,
        high_value_boutique=False,
        probe=probe,
        pagespeed=PageSpeedResult(mobile_perf_score=85) if has_presence else None,
        config=cfg,
    )
    assert sc is not None
    assert sc.business_activity == expected_activity


@pytest.mark.parametrize(
    ("website_url", "outcome", "boutique", "rating", "reviews", "expected_pay"),
    [
        (None, Outcome.NO_WEBSITE, True, 4.9, 100, 0),
        ("https://instagram.com/a", Outcome.SOCIAL_ONLY, True, 4.9, 100, 0),
        ("https://studio.wixsite.com/a", Outcome.LIVE, True, 4.9, 100, 0),
        ("https://studio.test", Outcome.LIVE, False, 4.29, 25, 1),
        ("https://studio.test", Outcome.LIVE, False, 4.3, 24, 1),
        ("https://studio.test", Outcome.LIVE, False, 4.3, 25, 2),
        ("https://studio.test", Outcome.LIVE, True, 3.5, 1, 2),
        ("https://studio.test", Outcome.HTTP_ERROR, True, None, 2, 2),
    ],
)
def test_ability_to_pay_boundaries(
    website_url: str | None,
    outcome: Outcome,
    boutique: bool,
    rating: float | None,
    reviews: int,
    expected_pay: int,
) -> None:
    cfg = _cfg()
    probe = ProbeResult(outcome=outcome, is_https=True, signals=HtmlSignals())
    sc = score_lead(
        source=Source.CSV,
        business_status="OPERATIONAL",
        website_url=website_url,
        rating=rating,
        user_rating_count=reviews,
        high_value_boutique=boutique,
        probe=probe,
        pagespeed=PageSpeedResult(mobile_perf_score=85) if outcome == Outcome.LIVE else None,
        config=cfg,
    )
    assert sc is not None
    assert sc.ability_to_pay == expected_pay


def test_bot_blocked_returns_none() -> None:
    cfg = _cfg()
    sc = score_lead(
        source=Source.CSV,
        business_status="OPERATIONAL",
        website_url="https://blocked.test",
        rating=4.5,
        user_rating_count=40,
        high_value_boutique=False,
        probe=ProbeResult(outcome=Outcome.BOT_BLOCKED, http_status=403),
        pagespeed=None,
        config=cfg,
    )
    assert sc is None
