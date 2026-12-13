"""Safe async website probing with SSRF IP validation, WAF detection, and connectivity checks."""

import asyncio
from collections.abc import Awaitable, Callable
import ipaddress
import socket
import ssl
import time
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from prospector.audit.html import (
    detect_cms,
    extract_html_signals,
    find_followup_url,
    merge_signals,
)
from prospector.config import AppConfig
from prospector.models import CMS, HtmlSignals, Outcome, ProbeResult
from prospector.normalize import extract_host, is_host_in_set

Resolver = Callable[[str], Awaitable[list[str]]]

CONNECTIVITY_URL = "https://www.google.com/generate_204"
CONNECTIVITY_CACHE_SECONDS = 30.0
_WAF_STATUS_CODES = frozenset({401, 403, 429})
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})


class ConnectivityOfflineError(RuntimeError):
    """Raised when the host appears offline during the generate_204 check."""


class NonGlobalAddressError(ValueError):
    """Raised when a target host resolves to a non-global IP address."""


async def default_resolver(host: str) -> list[str]:
    """Resolve hostname to IP address strings via asyncio's loop.getaddrinfo."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        addr = info[4][0]
        if isinstance(addr, str) and addr not in ips:
            ips.append(addr)
    if not ips:
        raise socket.gaierror(f"No address resolved for {host}")
    return ips


def _is_global_ip(ip_str: str) -> bool:
    ip_obj = ipaddress.ip_address(ip_str.split("%", 1)[0])
    return (
        ip_obj.is_global
        and not ip_obj.is_private
        and not ip_obj.is_loopback
        and not ip_obj.is_link_local
        and not ip_obj.is_multicast
        and not ip_obj.is_reserved
        and not ip_obj.is_unspecified
    )


async def _validate_url_target(url: str, resolver: Resolver) -> None:
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise NonGlobalAddressError("Unsupported URL scheme or missing host")

    host = parsed.hostname
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        ips = await resolver(host)
        if not ips or not all(_is_global_ip(ip) for ip in ips):
            raise NonGlobalAddressError(f"Non-global IP refused for {host}")
    else:
        if not _is_global_ip(host):
            raise NonGlobalAddressError(f"Non-global IP literal refused: {host}")


class ConnectivityChecker:
    """Checks internet connectivity via google.com/generate_204 with a 30 s positive cache."""

    def __init__(self, cache_ttl: float = CONNECTIVITY_CACHE_SECONDS) -> None:
        self._cache_ttl = cache_ttl
        self._last_online_at: float | None = None

    async def ensure_online(self, client: httpx.AsyncClient) -> None:
        """Verify internet reachability or raise ConnectivityOfflineError."""
        now = time.monotonic()
        if (
            self._last_online_at is not None
            and (now - self._last_online_at) < self._cache_ttl
        ):
            return
        try:
            resp = await client.get(CONNECTIVITY_URL, timeout=5.0, follow_redirects=False)
        except httpx.RequestError as exc:
            raise ConnectivityOfflineError("Host network connectivity check failed") from exc
        if resp.status_code >= 400:
            raise ConnectivityOfflineError(
                f"Connectivity check returned HTTP {resp.status_code}"
            )
        self._last_online_at = time.monotonic()


def _is_waf_blocked(
    status_code: int,
    headers: httpx.Headers,
    html: str,
) -> bool:
    if status_code in _WAF_STATUS_CODES:
        return True
    if headers.get("cf-mitigated", "").strip().lower() == "challenge":
        return True
    html_lower = html.lower()
    if "<title>just a moment" in html_lower and "cf-chl" in html_lower:
        return True
    if "_incapsula_resource" in html_lower or "sucuri website firewall" in html_lower:
        return True
    return False


def _social_probe_result(website_url: str, host: str) -> ProbeResult:
    is_https = urlsplit(website_url).scheme.lower() == "https"
    signals = HtmlSignals(
        instagram_url=website_url if is_host_in_set(host, ("instagram.com",)) else None,
        linkedin_url=website_url if is_host_in_set(host, ("linkedin.com",)) else None,
        behance_or_houzz_url=(
            website_url
            if is_host_in_set(host, ("behance.net", "houzz.com", "houzz.in"))
            else None
        ),
    )
    return ProbeResult(
        outcome=Outcome.SOCIAL_ONLY,
        final_url=website_url,
        is_https=is_https,
        cms=CMS.SOCIAL,
        signals=signals,
    )


def _with_scheme(raw_url: str, scheme: str) -> str:
    cleaned = raw_url.strip()
    if "://" not in cleaned:
        return f"{scheme}://{cleaned}"
    parsed = urlsplit(cleaned)
    return urlunsplit((scheme, parsed.netloc, parsed.path, parsed.query, ""))


async def _fetch_with_redirects(
    client: httpx.AsyncClient,
    start_url: str,
    *,
    config: AppConfig,
    resolver: Resolver,
) -> tuple[int, httpx.Headers, str, str, int]:
    current_url = start_url
    start_ts = time.monotonic()

    for hop in range(config.audit.max_redirects + 1):
        await _validate_url_target(current_url, resolver)

        async with client.stream(
            "GET",
            current_url,
            headers={"User-Agent": config.audit.user_agent},
            timeout=config.audit.timeout_seconds,
            follow_redirects=False,
        ) as resp:
            if resp.status_code in _REDIRECT_STATUS_CODES and "location" in resp.headers:
                if hop >= config.audit.max_redirects:
                    raise httpx.TooManyRedirects("Exceeded max redirects", request=resp.request)
                current_url = urljoin(current_url, resp.headers["location"])
                continue

            chunks: list[bytes] = []
            remaining = config.audit.max_html_bytes
            async for chunk in resp.aiter_bytes():
                if remaining <= 0:
                    break
                if len(chunk) > remaining:
                    chunks.append(chunk[:remaining])
                    remaining = 0
                    break
                chunks.append(chunk)
                remaining -= len(chunk)

            elapsed_ms = int((time.monotonic() - start_ts) * 1000)
            encoding = resp.encoding or "utf-8"
            html = b"".join(chunks).decode(encoding, errors="replace")
            return resp.status_code, resp.headers, html, str(resp.url), elapsed_ms

    raise httpx.TooManyRedirects("Exceeded max redirects")


async def _try_https_then_http(
    client: httpx.AsyncClient,
    website_url: str,
    *,
    config: AppConfig,
    resolver: Resolver,
) -> tuple[int, httpx.Headers, str, str, int]:
    https_url = _with_scheme(website_url, "https")
    try:
        return await _fetch_with_redirects(
            client, https_url, config=config, resolver=resolver
        )
    except (httpx.ConnectError, ssl.SSLError):
        http_url = _with_scheme(website_url, "http")
        return await _fetch_with_redirects(
            client, http_url, config=config, resolver=resolver
        )


async def probe_website(
    client: httpx.AsyncClient,
    website_url: str | None,
    *,
    config: AppConfig,
    resolver: Resolver | None = None,
    connectivity: ConnectivityChecker | None = None,
) -> ProbeResult:
    """Probe a lead website safely and extract CMS and HTML conversion signals."""
    if not website_url or not website_url.strip():
        return ProbeResult(outcome=Outcome.NO_WEBSITE)

    raw_url = website_url.strip()
    host = extract_host(raw_url)
    if not host:
        return ProbeResult(outcome=Outcome.NO_WEBSITE)

    if is_host_in_set(host, config.filtering.social_hosts):
        return _social_probe_result(raw_url, host)

    active_resolver = resolver or default_resolver
    conn_checker = connectivity or ConnectivityChecker()

    try:
        status_code, headers, html, final_url, elapsed_ms = await _try_https_then_http(
            client, raw_url, config=config, resolver=active_resolver
        )
    except NonGlobalAddressError as exc:
        return ProbeResult(outcome=Outcome.UNREACHABLE, error=str(exc))
    except (socket.gaierror, httpx.RequestError, ssl.SSLError, OSError) as exc:
        await conn_checker.ensure_online(client)
        return ProbeResult(outcome=Outcome.UNREACHABLE, error=type(exc).__name__)

    is_https = urlsplit(final_url).scheme.lower() == "https"

    if _is_waf_blocked(status_code, headers, html):
        return ProbeResult(
            outcome=Outcome.BOT_BLOCKED,
            http_status=status_code,
            final_url=final_url,
            is_https=is_https,
            response_time_ms=elapsed_ms,
            error=f"WAF blocked (HTTP {status_code})",
        )

    if status_code >= 400:
        return ProbeResult(
            outcome=Outcome.HTTP_ERROR,
            http_status=status_code,
            final_url=final_url,
            is_https=is_https,
            response_time_ms=elapsed_ms,
            error=f"HTTP {status_code}",
        )

    cms = detect_cms(html, headers)
    signals = extract_html_signals(html, base_url=final_url, is_homepage=True)

    followup_url = find_followup_url(html, final_url)
    if followup_url:
        try:
            sub_status, _sub_headers, sub_html, sub_final, _ = await _fetch_with_redirects(
                client, followup_url, config=config, resolver=active_resolver
            )
            if sub_status < 400 and not _is_waf_blocked(sub_status, _sub_headers, sub_html):
                sub_signals = extract_html_signals(
                    sub_html, base_url=sub_final, is_homepage=False
                )
                signals = merge_signals(signals, sub_signals)
        except (NonGlobalAddressError, socket.gaierror, httpx.RequestError, ssl.SSLError, OSError):
            pass

    return ProbeResult(
        outcome=Outcome.LIVE,
        http_status=status_code,
        final_url=final_url,
        is_https=is_https,
        response_time_ms=elapsed_ms,
        cms=cms,
        signals=signals,
    )
