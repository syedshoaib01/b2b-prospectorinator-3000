"""Google PageSpeed Insights v5 async client."""

import asyncio
import logging
import random

import httpx

from prospector.config import PageSpeedConfig
from prospector.models import PageSpeedResult

logger = logging.getLogger(__name__)

PAGESPEED_URL = "https://pagespeedonline.googleapis.com/pagespeedonline/v5/runPagespeed"


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        delay = float(header_value.strip())
    except ValueError:
        return None
    return max(0.0, delay)


def _extract_metrics(payload: dict[str, object]) -> PageSpeedResult:
    lighthouse = payload.get("lighthouseResult")
    if not isinstance(lighthouse, dict):
        return PageSpeedResult()

    categories = lighthouse.get("categories")
    perf_score: int | None = None
    seo_score: int | None = None
    if isinstance(categories, dict):
        perf = categories.get("performance")
        if isinstance(perf, dict) and isinstance(perf.get("score"), (int, float)):
            perf_score = max(0, min(100, round(float(perf["score"]) * 100)))
        seo = categories.get("seo")
        if isinstance(seo, dict) and isinstance(seo.get("score"), (int, float)):
            seo_score = max(0, min(100, round(float(seo["score"]) * 100)))

    lcp_seconds: float | None = None
    audits = lighthouse.get("audits")
    if isinstance(audits, dict):
        lcp = audits.get("largest-contentful-paint")
        if isinstance(lcp, dict) and isinstance(lcp.get("numericValue"), (int, float)):
            lcp_seconds = round(float(lcp["numericValue"]) / 1000.0, 2)

    return PageSpeedResult(
        mobile_perf_score=perf_score,
        mobile_seo_score=seo_score,
        lcp_seconds=lcp_seconds,
    )


async def fetch_pagespeed(
    client: httpx.AsyncClient,
    target_url: str,
    *,
    config: PageSpeedConfig,
    api_key: str | None = None,
) -> PageSpeedResult:
    """Fetch mobile PageSpeed Insights metrics; return all-None result on failure."""
    params: dict[str, str | list[str]] = {
        "url": target_url,
        "strategy": "MOBILE",
        "category": ["PERFORMANCE", "SEO"],
    }
    if api_key:
        params["key"] = api_key

    max_attempts = config.max_retries + 1
    for attempt in range(max_attempts):
        try:
            resp = await client.get(
                PAGESPEED_URL,
                params=params,
                timeout=config.timeout_seconds,
            )
        except httpx.TimeoutException:
            logger.warning("PageSpeed Insights timed out.")
            return PageSpeedResult()
        except httpx.RequestError as exc:
            logger.warning("PageSpeed Insights request failed: %s", type(exc).__name__)
            return PageSpeedResult()

        if resp.status_code == 429:
            if attempt >= config.max_retries:
                logger.warning("PageSpeed Insights rate-limited after retries.")
                return PageSpeedResult()
            retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
            if retry_after is not None:
                delay = retry_after
            elif config.backoff_base_seconds > 0:
                delay = config.backoff_base_seconds * (2**attempt) + random.uniform(
                    0.0, 0.25
                )
            else:
                delay = 0.0
            if delay > 0:
                await asyncio.sleep(delay)
            continue

        if resp.status_code >= 400:
            logger.warning("PageSpeed Insights returned HTTP %d.", resp.status_code)
            return PageSpeedResult()

        payload = resp.json()
        if isinstance(payload, dict):
            return _extract_metrics(payload)
        return PageSpeedResult()

    return PageSpeedResult()
