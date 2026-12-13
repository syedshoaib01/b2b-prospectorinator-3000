"""Additional QA coverage for previously untested branches requested in review."""

import asyncio
from pathlib import Path
import shutil

import httpx
import pytest
import respx

from prospector.audit.probe import probe_website
from prospector.config import load_config
from prospector.models import CMS, HtmlSignals, Outcome, ProbeResult, Source
from prospector.scoring import score_lead
from tests.conftest import qa_test_resolver


def test_qa_probe_no_website_social_only_and_http_errors(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    shutil.copytree(Path("config"), cfg_dir)
    cfg = load_config(cfg_dir)

    async def _run() -> None:
        with respx.mock(assert_all_called=True) as mock:
            mock.get("https://notfound.test/").mock(return_value=httpx.Response(404))
            mock.get("https://servererr.test/").mock(return_value=httpx.Response(500))

            async with httpx.AsyncClient() as client:
                # NO_WEBSITE makes zero HTTP requests
                r_none = await probe_website(
                    client, None, config=cfg, resolver=qa_test_resolver
                )
                assert r_none.outcome == Outcome.NO_WEBSITE

                r_empty = await probe_website(
                    client, "   ", config=cfg, resolver=qa_test_resolver
                )
                assert r_empty.outcome == Outcome.NO_WEBSITE

                # SOCIAL_ONLY captures social URL and CMS.SOCIAL without making HTTP requests
                r_ig = await probe_website(
                    client,
                    "https://instagram.com/studiomarigold.test",
                    config=cfg,
                    resolver=qa_test_resolver,
                )
                assert r_ig.outcome == Outcome.SOCIAL_ONLY
                assert r_ig.cms == CMS.SOCIAL
                assert r_ig.signals.instagram_url == "https://instagram.com/studiomarigold.test"

                r_li = await probe_website(
                    client,
                    "https://www.linkedin.com/company/design.test",
                    config=cfg,
                    resolver=qa_test_resolver,
                )
                assert r_li.outcome == Outcome.SOCIAL_ONLY
                assert r_li.cms == CMS.SOCIAL
                assert r_li.signals.linkedin_url == "https://www.linkedin.com/company/design.test"

                # Non-WAF 404 and 500 map to HTTP_ERROR
                r_404 = await probe_website(
                    client,
                    "https://notfound.test/",
                    config=cfg,
                    resolver=qa_test_resolver,
                )
                assert r_404.outcome == Outcome.HTTP_ERROR
                assert r_404.http_status == 404

                r_500 = await probe_website(
                    client,
                    "https://servererr.test/",
                    config=cfg,
                    resolver=qa_test_resolver,
                )
                assert r_500.outcome == Outcome.HTTP_ERROR
                assert r_500.http_status == 500

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("outcome", "instagram_url", "reviews", "expected_activity"),
    [
        (Outcome.SOCIAL_ONLY, "https://instagram.com/studio.test", 15, 2),
        (Outcome.UNREACHABLE, "https://instagram.com/studio.test", 15, 2),
        (Outcome.SOCIAL_ONLY, None, 15, 1),
        (Outcome.SOCIAL_ONLY, "https://instagram.com/studio.test", 14, 1),
    ],
)
def test_qa_business_activity_instagram_branch(
    outcome: Outcome,
    instagram_url: str | None,
    reviews: int,
    expected_activity: int,
) -> None:
    cfg = load_config(Path("config"))
    probe = ProbeResult(
        outcome=outcome,
        cms=CMS.SOCIAL if outcome == Outcome.SOCIAL_ONLY else CMS.CUSTOM,
        signals=HtmlSignals(instagram_url=instagram_url),
    )
    sc = score_lead(
        source=Source.CSV,
        business_status="OPERATIONAL",
        website_url="https://instagram.com/studio.test" if instagram_url else None,
        rating=4.5,
        user_rating_count=reviews,
        high_value_boutique=False,
        probe=probe,
        pagespeed=None,
        config=cfg,
    )
    assert sc is not None
    assert sc.business_activity == expected_activity
