"""CSV lead importer with BOM support and alias-based column mapping."""

import csv
import logging
from pathlib import Path

from prospector.config import AppConfig
from prospector.models import LeadIn, Source
from prospector.normalize import extract_domain_key, normalize_phone

logger = logging.getLogger(__name__)


def _build_field_map(
    headers: list[str] | None,
    aliases: dict[str, list[str]],
) -> dict[str, str]:
    if not headers:
        return {}
    lower_to_actual: dict[str, str] = {}
    for header in headers:
        key = header.strip().lower()
        if key and key not in lower_to_actual:
            lower_to_actual[key] = header

    mapping: dict[str, str] = {}
    for canonical, candidates in aliases.items():
        for alias in candidates:
            actual = lower_to_actual.get(alias.strip().lower())
            if actual is not None:
                mapping[canonical] = actual
                break
    return mapping


def _parse_rating(raw: str | None) -> float | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if 0.0 <= val <= 5.0:
        return val
    return None


def _parse_count(raw: str | None) -> int:
    if not raw:
        return 0
    cleaned = raw.strip().replace(",", "")
    if not cleaned:
        return 0
    try:
        val = int(float(cleaned))
    except ValueError:
        return 0
    return max(0, val)


def _clean_text(raw: str | None) -> str | None:
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped if stripped else None


def load_csv_leads(
    imports_dir: Path,
    *,
    niche: str,
    city: str,
    config: AppConfig,
) -> list[LeadIn]:
    """Load and normalize leads from all CSV files inside imports_dir."""
    if not imports_dir.is_dir():
        return []

    aliases = config.csv.aliases.model_dump()
    leads: list[LeadIn] = []

    for csv_path in sorted(imports_dir.glob("*.csv")):
        with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            field_map = _build_field_map(reader.fieldnames, aliases)
            if "name" not in field_map:
                logger.warning("Skipping %s: no matching name column.", csv_path.name)
                continue

            for row_idx, row in enumerate(reader, start=2):
                name = _clean_text(row.get(field_map["name"]))
                if not name:
                    logger.warning(
                        "Skipping row %d in %s: missing business name.",
                        row_idx,
                        csv_path.name,
                    )
                    continue

                phone_raw = _clean_text(
                    row.get(field_map["phone"]) if "phone" in field_map else None
                )
                phone_e164 = normalize_phone(phone_raw)
                website_url = _clean_text(
                    row.get(field_map["website"]) if "website" in field_map else None
                )
                domain_key = extract_domain_key(
                    website_url,
                    social_hosts=config.filtering.social_hosts,
                    blocklist=config.blocklist,
                    free_domain_suffixes=config.filtering.free_domain_suffixes,
                )
                address = _clean_text(
                    row.get(field_map["address"]) if "address" in field_map else None
                )
                rating = _parse_rating(
                    row.get(field_map["rating"]) if "rating" in field_map else None
                )
                user_rating_count = _parse_count(
                    row.get(field_map["user_rating_count"])
                    if "user_rating_count" in field_map
                    else None
                )
                category = _clean_text(
                    row.get(field_map["category"]) if "category" in field_map else None
                )
                business_status = _clean_text(
                    row.get(field_map["business_status"])
                    if "business_status" in field_map
                    else None
                )

                leads.append(
                    LeadIn(
                        source=Source.CSV,
                        niche=niche,
                        city=city,
                        name=name[:300],
                        address=address,
                        phone_raw=phone_raw,
                        phone_e164=phone_e164,
                        website_url=website_url,
                        domain_key=domain_key,
                        business_status=business_status,
                        rating=rating,
                        user_rating_count=user_rating_count,
                        category=category,
                    )
                )

    return leads
