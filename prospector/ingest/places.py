"""Google Places API (New) Text Search ingestion."""

import asyncio
from dataclasses import dataclass, field
import logging
import sqlite3

import httpx

from prospector.config import AppConfig
from prospector.models import LeadIn, Source
from prospector.normalize import extract_domain_key, normalize_phone
from prospector.quota import reserve_quota

logger = logging.getLogger(__name__)

# Suppress httpx/httpcore INFO logging to avoid leaking URLs or keys.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

PLACES_TEXT_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
PLACES_FIELD_MASK = (
    "places.id,places.displayName,places.formattedAddress,places.businessStatus,"
    "places.types,places.googleMapsUri,places.nationalPhoneNumber,places.websiteUri,"
    "places.rating,places.userRatingCount,nextPageToken"
)


@dataclass(slots=True)
class PlacesIngestResult:
    """Result returned by Places ingestion."""

    leads: list[LeadIn] = field(default_factory=list)
    calls_made: int = 0
    quota_halted: bool = False


def _parse_place_item(
    item: dict[str, object],
    *,
    niche: str,
    city: str,
    config: AppConfig,
) -> LeadIn | None:
    display_name = item.get("displayName")
    raw_name = display_name.get("text") if isinstance(display_name, dict) else None
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None

    place_id = item.get("id")
    address = item.get("formattedAddress")
    business_status = item.get("businessStatus")
    maps_uri = item.get("googleMapsUri")
    phone_raw = item.get("nationalPhoneNumber")
    website_url = item.get("websiteUri")
    raw_types = item.get("types")
    types = [str(t) for t in raw_types] if isinstance(raw_types, list) else []

    raw_rating = item.get("rating")
    rating: float | None = None
    if isinstance(raw_rating, (int, float)) and 0.0 <= float(raw_rating) <= 5.0:
        rating = float(raw_rating)

    raw_count = item.get("userRatingCount")
    user_rating_count = int(raw_count) if isinstance(raw_count, int) and raw_count >= 0 else 0

    phone_str = phone_raw.strip() if isinstance(phone_raw, str) and phone_raw.strip() else None
    website_str = (
        website_url.strip() if isinstance(website_url, str) and website_url.strip() else None
    )

    return LeadIn(
        source=Source.PLACES,
        niche=niche,
        city=city,
        name=raw_name.strip()[:300],
        place_id=place_id.strip() if isinstance(place_id, str) and place_id.strip() else None,
        address=address.strip() if isinstance(address, str) and address.strip() else None,
        phone_raw=phone_str,
        phone_e164=normalize_phone(phone_str),
        website_url=website_str,
        domain_key=extract_domain_key(
            website_str,
            social_hosts=config.filtering.social_hosts,
            blocklist=config.blocklist,
            free_domain_suffixes=config.filtering.free_domain_suffixes,
        ),
        maps_uri=maps_uri.strip() if isinstance(maps_uri, str) and maps_uri.strip() else None,
        business_status=(
            business_status.strip()
            if isinstance(business_status, str) and business_status.strip()
            else None
        ),
        types=types,
        rating=rating,
        user_rating_count=user_rating_count,
        category=types[0] if types else None,
    )


async def fetch_places_leads(
    client: httpx.AsyncClient,
    conn: sqlite3.Connection,
    *,
    niche: str,
    city: str,
    config: AppConfig,
    api_key: str,
    backoff_base_seconds: float = 1.0,
    month: str | None = None,
) -> PlacesIngestResult:
    """Query Places Text Search for each niche query template x city locality."""
    result = PlacesIngestResult()
    niche_cfg = config.niches[niche]
    city_cfg = config.cities[city]

    headers = {
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": PLACES_FIELD_MASK,
        "Content-Type": "application/json",
    }

    for template in niche_cfg.queries:
        for locality in city_cfg.localities:
            text_query = template.format(locality=locality, city=city_cfg.display_name)
            page_token: str | None = None

            for _page in range(config.places.max_pages):
                body: dict[str, object] = {
                    "textQuery": text_query,
                    "pageSize": config.places.page_size,
                    "regionCode": "IN",
                    "languageCode": "en",
                }
                if page_token is not None:
                    body["pageToken"] = page_token

                response: httpx.Response | None = None
                for attempt in range(3):
                    if not reserve_quota(
                        conn,
                        limit=config.places.max_enterprise_calls_per_month,
                        month=month,
                    ):
                        logger.warning(
                            "Monthly Places enterprise cap (%d) reached; halting Places calls.",
                            config.places.max_enterprise_calls_per_month,
                        )
                        result.quota_halted = True
                        return result

                    result.calls_made += 1
                    try:
                        response = await client.post(
                            PLACES_TEXT_SEARCH_URL,
                            headers=headers,
                            json=body,
                            timeout=15.0,
                        )
                    except httpx.RequestError as exc:
                        logger.warning(
                            "Places request transport error (%s) on attempt %d.",
                            type(exc).__name__,
                            attempt + 1,
                        )
                        response = None
                        if attempt < 2:
                            await asyncio.sleep(backoff_base_seconds * (2**attempt))
                        continue

                    if response.status_code in (400, 403):
                        logger.error(
                            "Places API rejected request with HTTP %d; stopping Places ingestion.",
                            response.status_code,
                        )
                        return result

                    if response.status_code == 429 or response.status_code >= 500:
                        logger.warning(
                            "Places API returned HTTP %d on attempt %d.",
                            response.status_code,
                            attempt + 1,
                        )
                        if attempt < 2:
                            await asyncio.sleep(backoff_base_seconds * (2**attempt))
                        continue

                    break

                if response is None or response.status_code >= 400:
                    break

                payload = response.json()
                for raw_place in payload.get("places") or []:
                    if isinstance(raw_place, dict):
                        lead = _parse_place_item(
                            raw_place, niche=niche, city=city, config=config
                        )
                        if lead is not None:
                            result.leads.append(lead)

                next_token = payload.get("nextPageToken")
                if not isinstance(next_token, str) or not next_token:
                    break
                page_token = next_token

    return result
