"""Pure deterministic 0-6 pre-scoring functions."""

from prospector.config import AppConfig
from prospector.models import (
    CMS,
    Outcome,
    PageSpeedResult,
    ProbeResult,
    Score,
    Source,
)
from prospector.normalize import extract_host, is_host_in_set


def _has_custom_domain(
    website_url: str | None,
    probe: ProbeResult,
    config: AppConfig,
) -> bool:
    if not website_url or probe.outcome in (Outcome.NO_WEBSITE, Outcome.SOCIAL_ONLY):
        return False
    host = extract_host(website_url)
    if not host or "." not in host:
        return False
    if is_host_in_set(host, config.filtering.social_hosts):
        return False
    if is_host_in_set(host, config.blocklist):
        return False
    if is_host_in_set(host, config.filtering.free_domain_suffixes):
        return False
    return True


def _is_operational(
    *,
    source: Source,
    business_status: str | None,
    config: AppConfig,
) -> bool:
    if business_status and business_status.strip():
        return business_status.strip().upper() == "OPERATIONAL"
    return source == Source.CSV and config.scoring.csv_missing_status_is_operational


def score_lead(
    *,
    source: Source,
    business_status: str | None,
    website_url: str | None,
    rating: float | None,
    user_rating_count: int,
    high_value_boutique: bool,
    probe: ProbeResult,
    pagespeed: PageSpeedResult | None,
    config: AppConfig,
) -> Score | None:
    """Compute the 0-6 auto-score and audit findings, or None if BOT_BLOCKED."""
    if probe.outcome == Outcome.BOT_BLOCKED:
        return None

    sc = config.scoring
    findings: list[str] = []
    perf = pagespeed.mobile_perf_score if pagespeed is not None else None

    # 1. Website gap (0-2)
    if probe.outcome == Outcome.NO_WEBSITE:
        website_gap = 2
        findings.append("No website")
    elif probe.outcome == Outcome.SOCIAL_ONLY:
        website_gap = 2
        findings.append("Social/link-hub only")
    elif probe.outcome == Outcome.UNREACHABLE:
        website_gap = 2
        findings.append("Website unreachable")
    elif probe.outcome == Outcome.HTTP_ERROR:
        website_gap = 2
        status_label = f" ({probe.http_status})" if probe.http_status is not None else ""
        findings.append(f"HTTP error{status_label}")
    elif not probe.is_https:
        website_gap = 2
        findings.append("Not HTTPS")
    elif perf is not None and perf < sc.perf_poor_below:
        website_gap = 2
        findings.append(f"Poor mobile performance ({perf})")
    elif (
        (perf is not None and perf < sc.perf_good_from)
        or not probe.signals.has_mobile_viewport
        or (not probe.signals.has_whatsapp and not probe.signals.has_enquiry_form)
        or perf is None
    ):
        website_gap = 1
        if perf is None:
            findings.append("Mobile performance unavailable (PERF_UNKNOWN)")
        elif perf < sc.perf_good_from:
            findings.append(f"Moderate mobile performance ({perf})")
        if not probe.signals.has_mobile_viewport:
            findings.append("Missing mobile viewport")
        if not probe.signals.has_whatsapp and not probe.signals.has_enquiry_form:
            findings.append("No WhatsApp or enquiry form")
    else:
        website_gap = 0

    if probe.outcome == Outcome.LIVE and probe.cms != CMS.CUSTOM:
        findings.append(f"CMS: {probe.cms.value}")

    # 2. Business activity (0-2)
    operational = _is_operational(
        source=source,
        business_status=business_status,
        config=config,
    )
    has_presence = probe.outcome == Outcome.LIVE or bool(probe.signals.instagram_url)
    if not operational:
        business_activity = 0
        findings.append("Not confirmed operational")
    elif user_rating_count >= sc.reviews_active and has_presence:
        business_activity = 2
    elif sc.reviews_some <= user_rating_count < sc.reviews_active:
        business_activity = 1
    elif user_rating_count >= sc.reviews_active and not has_presence:
        business_activity = sc.active_without_presence_points
        findings.append("Active reviews without website or Instagram")
    else:
        business_activity = 0

    # 3. Ability to pay (0-2)
    custom_domain = _has_custom_domain(website_url, probe, config)
    if not custom_domain:
        ability_to_pay = 0
    elif high_value_boutique or (
        rating is not None
        and rating >= sc.pay_min_rating
        and user_rating_count >= sc.pay_min_reviews
    ):
        ability_to_pay = 2
    else:
        ability_to_pay = 1

    if high_value_boutique:
        findings.append("High-value boutique")

    return Score(
        website_gap=website_gap,
        business_activity=business_activity,
        ability_to_pay=ability_to_pay,
        auto_score=website_gap + business_activity + ability_to_pay,
        findings=findings,
    )
