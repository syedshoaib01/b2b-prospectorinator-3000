"""Shared offline QA test harness per .agents/workflows/qa-audit.md Step 3."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import shutil
import socket

import httpx
import pytest
import respx

from prospector.audit.pagespeed import PAGESPEED_URL
from prospector.audit.probe import CONNECTIVITY_URL

FIXTURE_CSV = Path(__file__).parent / "fixtures" / "mock_leads.csv"

GOOD_HTML = (
    "<html>"
    "<head><meta name='viewport' content='width=device-width, initial-scale=1'></head>"
    "<body>"
    "<a href='https://wa.me/919848000001'>WhatsApp</a>"
    "<form id='enquiry'>"
    "<input type='text' name='name'>"
    "<input type='tel' name='phone'>"
    "</form>"
    "</body>"
    "</html>"
)


@pytest.fixture(autouse=True)
def _block_real_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure no test accidentally performs a real DNS lookup via socket.getaddrinfo."""

    def _forbid_getaddrinfo(*args: object, **kwargs: object) -> object:
        raise AssertionError(f"Live DNS lookup attempted in offline test: {args!r}")

    monkeypatch.setattr(socket, "getaddrinfo", _forbid_getaddrinfo)


async def qa_test_resolver(host: str) -> list[str]:
    """Return a public IP for .test hosts and fail DNS for dreamspaces-dead.test."""
    if host.lower() == "dreamspaces-dead.test":
        raise socket.gaierror("Simulated DNS failure for dreamspaces-dead.test")
    if host.lower().endswith(".test"):
        return ["93.184.216.34"]
    raise AssertionError(f"Unexpected non-.test host passed to qa_test_resolver: {host}")


@dataclass
class QAWorkspace:
    """Paths for an isolated QA run."""

    root: Path
    config_dir: Path
    data_dir: Path


@pytest.fixture
def qa_workspace(tmp_path: Path) -> QAWorkspace:
    """Copy config/ (with backoff_base_seconds: 0) and mock_leads.csv into tmp_path."""
    config_dir = tmp_path / "config"
    shutil.copytree(Path("config"), config_dir)
    cfg_path = config_dir / "config.yaml"
    text = cfg_path.read_text(encoding="utf-8")
    text = text.replace("backoff_base_seconds: 2", "backoff_base_seconds: 0")
    cfg_path.write_text(text, encoding="utf-8")

    data_dir = tmp_path / "data"
    (data_dir / "imports").mkdir(parents=True)
    (data_dir / "exports").mkdir(parents=True)
    (data_dir / "db").mkdir(parents=True)
    shutil.copy2(FIXTURE_CSV, data_dir / "imports" / "mock_leads.csv")
    return QAWorkspace(root=tmp_path, config_dir=config_dir, data_dir=data_dir)


def _psi_json(perf_score: int) -> dict[str, object]:
    return {
        "lighthouseResult": {
            "categories": {
                "performance": {"score": perf_score / 100.0},
                "seo": {"score": 0.90},
            },
            "audits": {
                "largest-contentful-paint": {"numericValue": 2200.0},
            },
        }
    }


@pytest.fixture
def qa_mock_network() -> Callable[[respx.MockRouter], None]:
    """Configure respx routes for the 15-row Step 3 mock matrix."""

    def _register(mock: respx.MockRouter) -> None:
        mock.get(CONNECTIVITY_URL).mock(return_value=httpx.Response(204))

        # Row 1: Nest Studio Atelier
        mock.get("https://www.nestatelier.test/").mock(
            return_value=httpx.Response(200, text=GOOD_HTML)
        )
        # Row 4: Urban Shield Designs (WAF challenge)
        mock.get("https://urbanshield.test/").mock(
            return_value=httpx.Response(
                403,
                headers={"server": "cloudflare", "cf-mitigated": "challenge"},
                text="<html><title>Just a moment...</title>cf-chl</html>",
            )
        )
        # Row 5: Home Canvas (Wix generator, viewport, tel: only)
        mock.get("https://homecanvas.test/").mock(
            return_value=httpx.Response(
                200,
                text=(
                    "<html><head>"
                    "<meta name='generator' content='Wix.com Website Builder'>"
                    "<meta name='viewport' content='width=device-width, initial-scale=1'>"
                    "</head><body>"
                    "<a href='tel:+919848000005'>Call</a>"
                    "</body></html>"
                ),
            )
        )
        # Row 8: Rao Design House (viewport, enquiry form, no WhatsApp)
        mock.get("https://raodesign.test/").mock(
            return_value=httpx.Response(
                200,
                text=(
                    "<html><head>"
                    "<meta name='viewport' content='width=device-width, initial-scale=1'>"
                    "</head><body>"
                    "<form id='contact'><input type='text' name='name'><input type='tel' name='phone'></form>"
                    "</body></html>"
                ),
            )
        )
        # Row 11: Linea Works (WhatsApp and form, no viewport)
        mock.get("https://lineaworks.test/").mock(
            return_value=httpx.Response(
                200,
                text=(
                    "<html><body>"
                    "<a href='https://wa.me/919848000011'>WA</a>"
                    "<form id='lead'><input type='text' name='name'><input type='tel' name='phone'></form>"
                    "</body></html>"
                ),
            )
        )
        # Row 13: Teak and Tile (HTTPS ConnectError -> HTTP good)
        mock.get("https://teaktile.test/").mock(
            side_effect=httpx.ConnectError("TLS refused")
        )
        mock.get("http://teaktile.test/").mock(
            return_value=httpx.Response(200, text=GOOD_HTML)
        )
        # Row 14: Courtyard Concepts (404)
        mock.get("https://courtyard.test/").mock(return_value=httpx.Response(404))
        # Row 15: Vista Villa Interiors (good)
        mock.get("https://vistavilla.test/").mock(
            return_value=httpx.Response(200, text=GOOD_HTML)
        )

        # PageSpeed Insights responses keyed by URL query param
        psi_scores: dict[str, int] = {
            "https://www.nestatelier.test": 85,
            "https://homecanvas.test": 32,
            "https://raodesign.test": 75,
            "https://lineaworks.test": 78,
            "http://teaktile.test": 80,
        }

        def _psi_handler(request: httpx.Request) -> httpx.Response:
            target = request.url.params.get("url", "").rstrip("/")
            if target == "https://vistavilla.test":
                raise httpx.ReadTimeout("Simulated PSI timeout")
            if target in psi_scores:
                return httpx.Response(200, json=_psi_json(psi_scores[target]))
            raise AssertionError(f"Unexpected PSI call for {target!r}")

        mock.get(PAGESPEED_URL).mock(side_effect=_psi_handler)

    return _register
