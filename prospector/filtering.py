"""Pure filtering and high-value boutique classification rules."""

from collections.abc import Sequence
from dataclasses import dataclass
import re

from prospector.config import AppConfig
from prospector.normalize import extract_host, is_host_in_set


@dataclass(frozen=True, slots=True)
class FilterDecision:
    """Result of applying exclusion rules and boutique tagging to a lead."""

    excluded: bool
    reason: str | None
    high_value_boutique: bool


def _word_boundary_match(text: str | None, terms: Sequence[str]) -> bool:
    if not text:
        return False
    for raw_term in terms:
        term = raw_term.strip()
        if not term:
            continue
        if re.search(rf"\b{re.escape(term)}\b", text, flags=re.IGNORECASE):
            return True
    return False


def is_high_value_boutique(
    *,
    name: str,
    address: str | None,
    city: str,
    config: AppConfig,
) -> bool:
    """Tag boutique leads via locality (name/address) or luxury keyword (name only)."""
    localities = config.cities[city].localities
    if _word_boundary_match(name, localities) or _word_boundary_match(address, localities):
        return True
    return _word_boundary_match(name, config.filtering.luxury_keywords)


def evaluate_lead(
    *,
    name: str,
    address: str | None,
    website_url: str | None,
    business_status: str | None,
    user_rating_count: int,
    location_count: int,
    city: str,
    config: AppConfig,
) -> FilterDecision:
    """Apply ordered exclusion rules and boutique tagging without I/O."""
    boutique = is_high_value_boutique(
        name=name,
        address=address,
        city=city,
        config=config,
    )

    if business_status and business_status.strip().upper() == "CLOSED_PERMANENTLY":
        return FilterDecision(
            excluded=True,
            reason="CLOSED_PERMANENTLY",
            high_value_boutique=boutique,
        )

    # Always parse host directly from website_url (never from domain_key).
    host = extract_host(website_url)
    if is_host_in_set(host, config.blocklist):
        return FilterDecision(
            excluded=True,
            reason="BLOCKLIST_AGGREGATOR",
            high_value_boutique=boutique,
        )

    name_lower = name.lower()
    has_chain_keyword = any(
        kw.strip().lower() in name_lower
        for kw in config.filtering.chain_keywords
        if kw.strip()
    )
    if user_rating_count > config.filtering.chain_review_threshold and (
        has_chain_keyword or location_count >= config.filtering.chain_min_locations
    ):
        return FilterDecision(
            excluded=True,
            reason="ENTERPRISE_CHAIN",
            high_value_boutique=boutique,
        )

    return FilterDecision(
        excluded=False,
        reason=None,
        high_value_boutique=boutique,
    )
