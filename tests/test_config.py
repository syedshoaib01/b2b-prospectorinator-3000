"""Phase 1 tests: contracts, settings, and config validation."""

from pathlib import Path
import shutil

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from prospector.cli import app
from prospector.config import load_config
from prospector.models import LeadIn, Source
from prospector.settings import ConfigError, Settings, load_settings


def test_config_loads_repo_files() -> None:
    cfg = load_config(Path("config"))
    assert "interior_design" in cfg.niches
    assert "hyderabad" in cfg.cities
    assert "houzz.com" in cfg.filtering.social_hosts
    assert "houzz.in" in cfg.filtering.social_hosts
    assert "houzz.in" not in cfg.blocklist
    assert "justdial.com" in cfg.blocklist


def test_config_rejects_extra_yaml_key(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    shutil.copytree(Path("config"), cfg_dir)
    yaml_path = cfg_dir / "config.yaml"
    yaml_path.write_text(yaml_path.read_text(encoding="utf-8") + "\nunexpected_key: true\n", encoding="utf-8")

    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_unknown_niche_or_city_fails(tmp_path: Path) -> None:
    cfg = load_config(Path("config"))
    with pytest.raises(ConfigError, match="Unknown niche"):
        cfg.validate_target("plumbing", "hyderabad")
    with pytest.raises(ConfigError, match="Unknown city"):
        cfg.validate_target("interior_design", "atlantis")


def test_cli_unknown_niche_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_PLACES_API_KEY", raising=False)
    runner = CliRunner()
    result = runner.invoke(app, ["--niche", "invalid", "--city", "hyderabad", "--source", "csv"])
    assert result.exit_code == 2


def test_places_key_required_for_places_and_all_but_not_csv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_PLACES_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_PLACES_API_KEY", "")
    settings = load_settings(env_file=None)
    assert settings.google_places_api_key is None

    settings.validate_for_source(Source.CSV)
    with pytest.raises(ConfigError):
        settings.validate_for_source(Source.PLACES)
    with pytest.raises(ConfigError):
        settings.validate_for_source(Source.ALL)


def test_secrets_masked_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_PLACES_API_KEY", "super-secret-places-key-123")
    monkeypatch.setenv("PAGESPEED_API_KEY", "super-secret-psi-key-456")
    settings = load_settings(env_file=None)
    rendered = repr(settings)
    assert "super-secret-places-key-123" not in rendered
    assert "super-secret-psi-key-456" not in rendered
    assert isinstance(settings, Settings)


def test_lead_in_strict_validation() -> None:
    lead = LeadIn(
        source=Source.CSV,
        niche="interior_design",
        city="hyderabad",
        name="  Studio One  ",
        phone_e164="+919848012345",
        rating=4.5,
        user_rating_count=10,
    )
    assert lead.name == "Studio One"
    with pytest.raises(ValidationError):
        LeadIn(
            source=Source.CSV,
            niche="interior_design",
            city="hyderabad",
            name="Bad Phone",
            phone_e164="9848012345",
        )
