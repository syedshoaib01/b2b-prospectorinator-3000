"""Phase 5 tests: HTML parsing, CMS detection, website probe, SSRF guard, and PageSpeed."""

import asyncio
import logging
from pathlib import Path
import shutil
import socket

import httpx
import pytest
import respx

from prospector.audit.html import detect_cms, extract_html_signals
from prospector.audit.pagespeed import PAGESPEED_URL, fetch_pagespeed
from prospector.audit.probe import (
    CONNECTIVITY_URL,
    ConnectivityChecker,
    ConnectivityOfflineError,
    probe_website,
)
from prospector.config import load_config
from prospector.models import CMS, Outcome


def _cfg(tmp_path: Path):
    cfg_dir = tmp_path / "config"
    shutil.copytree(Path("config"), cfg_dir)
    cfg = load_config(cfg_dir)
    cfg.pagespeed.backoff_base_seconds = 0
    return cfg


async def _public_resolver(host: str) -> list[str]:
    if host == "dead-site.test":
        raise socket.gaierror("DNS failure")
    if host == "internal.test":
        return ["127.0.0.1"]
    return ["93.184.216.34"]


def test_cms_detection_and_signals_and_forms() -> None:
    cases = [
        ("<html><head><meta name='generator' content='Wix.com Website Builder'></head></html>", {}, CMS.WIX),
        ("<html><body><script src='https://static1.squarespace.com/a.js'></script></body></html>", {}, CMS.SQUARESPACE),
        ("<html><body><link href='/wp-content/themes/a/style.css'></body></html>", {}, CMS.WORDPRESS),
        ("<html data-wf-site='123'></html>", {}, CMS.WEBFLOW),
        ("<html><body><script src='https://cdn.shopify.com/s/files/a.js'></script></body></html>", {}, CMS.SHOPIFY),
        ("<html><body><p>Custom</p></body></html>", {"x-wix-request-id": "abc"}, CMS.WIX),
        ("<html><body><p>Custom</p></body></html>", {}, CMS.CUSTOM),
    ]
    for html, headers, expected in cases:
        assert detect_cms(html, headers) == expected

    html = """
    <html>
      <head><meta name="viewport" content="width=device-width, initial-scale=1"></head>
      <body>
        <a href="tel:+919848000001">Call</a>
        <a href="https://wa.me/919848000001">WA</a>
        <a href="https://instagram.com/sharer/sharer.php?u=x">Share IG</a>
        <a href="https://instagram.com/realstudio">Real IG</a>
        <a href="https://www.linkedin.com/company/realstudio">LI</a>
        <a href="https://www.houzz.in/pro/realstudio">Houzz</a>
        <p>hello@example.com logo@site.png sentry@ingest.io studio@realstudio.test</p>
        <form class="search-form"><input type="text"><input type="email"></form>
        <form id="newsletter_signup"><input type="text"><input type="email"></form>
        <form id="subscribe-box"><input type="text"><input type="email"></form>
        <form id="quote"><input type="tel" name="phone"></form>
      </body>
    </html>
    """
    sig = extract_html_signals(html, base_url="https://realstudio.test/", is_homepage=True)
    assert sig.has_mobile_viewport is True
    assert sig.has_clickable_phone is True
    assert sig.has_whatsapp is True
    assert sig.has_email is True
    assert sig.has_enquiry_form is True
    assert sig.instagram_url == "https://instagram.com/realstudio"
    assert sig.linkedin_url == "https://www.linkedin.com/company/realstudio"
    assert sig.behance_or_houzz_url == "https://www.houzz.in/pro/realstudio"

    # Search/newsletter/subscribe forms alone do not count as enquiry forms.
    non_enquiry = """
    <html><body>
      <form class="search"><input type="text"><input type="email"></form>
      <form class="newsletter"><input type="text"><input type="email"></form>
      <form action="/subscribe"><input type="text"><input type="email"></form>
      <p>ignore@example.com avatar@site.jpg error@sentry.io</p>
    </body></html>
    """
    sig2 = extract_html_signals(non_enquiry, base_url="https://realstudio.test/", is_homepage=False)
    assert sig2.has_enquiry_form is False
    assert sig2.has_email is False
    assert sig2.has_mobile_viewport is False


def test_probe_redirects_http_fallback_contact_merge_and_body_cap(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.audit.max_html_bytes = 500

    async def _run() -> None:
        with respx.mock(assert_all_called=True) as mock:
            # HTTPS fails with ConnectError -> HTTP redirects -> final page links to /contact
            mock.get("https://fallback.test/").mock(side_effect=httpx.ConnectError("TLS refused"))
            mock.get("http://fallback.test/").mock(
                return_value=httpx.Response(301, headers={"Location": "http://fallback.test/home"})
            )
            mock.get("http://fallback.test/home").mock(
                return_value=httpx.Response(
                    200,
                    headers={"server": "cloudflare"},
                    text="<html><head><meta name='viewport' content='width=device-width'></head>"
                    "<body><a href='/contact'>Contact Us</a></body></html>",
                )
            )
            mock.get("http://fallback.test/contact").mock(
                return_value=httpx.Response(
                    200,
                    text="<html><body><a href='https://wa.me/919848000001'>WhatsApp</a></body></html>",
                )
            )

            # Large body truncated at max_html_bytes
            big_body = "<html><body>" + ("x" * 2000) + "<a href='https://wa.me/911'>WA</a></body></html>"
            mock.get("https://big.test/").mock(return_value=httpx.Response(200, text=big_body))

            async with httpx.AsyncClient() as client:
                res = await probe_website(
                    client,
                    "http://fallback.test",
                    config=cfg,
                    resolver=_public_resolver,
                )
                assert res.outcome == Outcome.LIVE
                assert res.is_https is False
                assert res.final_url == "http://fallback.test/home"
                assert res.signals.has_mobile_viewport is True
                assert res.signals.has_whatsapp is True

                res_big = await probe_website(
                    client,
                    "https://big.test",
                    config=cfg,
                    resolver=_public_resolver,
                )
                assert res_big.outcome == Outcome.LIVE
                assert res_big.signals.has_whatsapp is False

    asyncio.run(_run())


def test_probe_waf_vs_ordinary_cloudflare_and_ssrf_and_offline(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)

    async def _run() -> None:
        with respx.mock(assert_all_called=True) as mock:
            mock.get("https://waf.test/").mock(
                return_value=httpx.Response(
                    403,
                    headers={"server": "cloudflare", "cf-mitigated": "challenge"},
                    text="<html><title>Just a moment...</title>cf-chl</html>",
                )
            )
            mock.get("https://cf-ok.test/").mock(
                return_value=httpx.Response(
                    200,
                    headers={"server": "cloudflare"},
                    text="<html><body>Normal CF site</body></html>",
                )
            )
            mock.get("https://redir-private.test/").mock(
                return_value=httpx.Response(
                    302, headers={"Location": "http://127.0.0.1/secret"}
                )
            )
            mock.get(CONNECTIVITY_URL).mock(side_effect=httpx.ConnectError("offline"))

            async with httpx.AsyncClient() as client:
                waf = await probe_website(
                    client, "https://waf.test", config=cfg, resolver=_public_resolver
                )
                assert waf.outcome == Outcome.BOT_BLOCKED

                cf_ok = await probe_website(
                    client, "https://cf-ok.test", config=cfg, resolver=_public_resolver
                )
                assert cf_ok.outcome == Outcome.LIVE

                # Direct non-global IP and redirect to 127.0.0.1 are refused with no request to 127.0.0.1
                priv1 = await probe_website(
                    client, "https://internal.test", config=cfg, resolver=_public_resolver
                )
                assert priv1.outcome == Outcome.UNREACHABLE
                assert "Non-global" in (priv1.error or "")

                priv2 = await probe_website(
                    client, "https://redir-private.test", config=cfg, resolver=_public_resolver
                )
                assert priv2.outcome == Outcome.UNREACHABLE
                assert "Non-global" in (priv2.error or "")

                # DNS failure + offline generate_204 raises ConnectivityOfflineError
                with pytest.raises(ConnectivityOfflineError):
                    await probe_website(
                        client,
                        "https://dead-site.test",
                        config=cfg,
                        resolver=_public_resolver,
                        connectivity=ConnectivityChecker(),
                    )

    asyncio.run(_run())


def test_pagespeed_429_retry_and_timeout_and_no_key_in_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _cfg(tmp_path)

    async def _run() -> None:
        with respx.mock(assert_all_called=True) as mock:
            mock.get(PAGESPEED_URL).mock(
                side_effect=[
                    httpx.Response(429, headers={"Retry-After": "0"}),
                    httpx.Response(
                        200,
                        json={
                            "lighthouseResult": {
                                "categories": {
                                    "performance": {"score": 0.85},
                                    "seo": {"score": 0.92},
                                },
                                "audits": {
                                    "largest-contentful-paint": {"numericValue": 2450.0}
                                },
                            }
                        },
                    ),
                ]
            )
            async with httpx.AsyncClient() as client:
                ps = await fetch_pagespeed(
                    client,
                    "https://good.test/",
                    config=cfg.pagespeed,
                    api_key="PSI-SECRET-KEY",
                )
                assert ps.mobile_perf_score == 85
                assert ps.mobile_seo_score == 92
                assert ps.lcp_seconds == 2.45

        with respx.mock(assert_all_called=True) as mock:
            mock.get(PAGESPEED_URL).mock(side_effect=httpx.ReadTimeout("timeout"))
            async with httpx.AsyncClient() as client:
                with caplog.at_level(logging.WARNING):
                    ps_timeout = await fetch_pagespeed(
                        client,
                        "https://slow.test/",
                        config=cfg.pagespeed,
                        api_key="PSI-SECRET-KEY",
                    )
                assert ps_timeout.mobile_perf_score is None
                assert ps_timeout.mobile_seo_score is None
                assert ps_timeout.lcp_seconds is None

    asyncio.run(_run())
    assert "PSI-SECRET-KEY" not in caplog.text
