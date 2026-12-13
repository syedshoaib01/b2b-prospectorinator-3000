"""YAML configuration and blocklist loader with strict Pydantic validation."""

from pathlib import Path

import yaml
from pydantic import Field, ValidationError

from prospector.models import Strict
from prospector.settings import ConfigError


class NicheConfig(Strict):
    """Search query templates for a target niche."""

    queries: list[str] = Field(min_length=1)


class CityConfig(Strict):
    """Display name and target localities for a city."""

    display_name: str = Field(min_length=1)
    localities: list[str] = Field(min_length=1)


class PlacesConfig(Strict):
    """Google Places API quota and retention settings."""

    max_enterprise_calls_per_month: int = Field(ge=0)
    page_size: int = Field(ge=1, le=20)
    max_pages: int = Field(ge=1)
    content_retention_days: int = Field(ge=1)


class AuditConfig(Strict):
    """Website HTTP probe settings."""

    concurrency: int = Field(ge=1)
    timeout_seconds: float = Field(gt=0)
    max_redirects: int = Field(ge=0)
    max_html_bytes: int = Field(ge=1)
    user_agent: str = Field(min_length=1)


class PageSpeedConfig(Strict):
    """PageSpeed Insights v5 client settings."""

    timeout_seconds: float = Field(gt=0)
    max_retries: int = Field(ge=0)
    backoff_base_seconds: float = Field(ge=0)


class FilteringConfig(Strict):
    """Rules and host lists for filtering and boutique tagging."""

    chain_review_threshold: int = Field(ge=0)
    chain_min_locations: int = Field(ge=1)
    chain_keywords: list[str]
    luxury_keywords: list[str]
    social_hosts: list[str]
    free_domain_suffixes: list[str]


class ScoringConfig(Strict):
    """Thresholds for deterministic 0-6 lead pre-scoring."""

    perf_poor_below: int = Field(ge=0, le=100)
    perf_good_from: int = Field(ge=0, le=100)
    reviews_active: int = Field(ge=0)
    reviews_some: int = Field(ge=0)
    pay_min_rating: float = Field(ge=0, le=5)
    pay_min_reviews: int = Field(ge=0)
    active_without_presence_points: int = Field(ge=0, le=2)
    csv_missing_status_is_operational: bool


class CsvAliasesConfig(Strict):
    """Case-insensitive CSV column aliases per logical field."""

    name: list[str] = Field(min_length=1)
    phone: list[str]
    website: list[str]
    address: list[str]
    rating: list[str]
    user_rating_count: list[str]
    category: list[str]
    business_status: list[str]


class CsvConfig(Strict):
    """CSV ingestion configuration."""

    aliases: CsvAliasesConfig


class AppConfig(Strict):
    """Validated runtime configuration combined from config.yaml and blocklist.txt."""

    niches: dict[str, NicheConfig]
    cities: dict[str, CityConfig]
    places: PlacesConfig
    audit: AuditConfig
    pagespeed: PageSpeedConfig
    filtering: FilteringConfig
    scoring: ScoringConfig
    csv: CsvConfig
    blocklist: list[str] = Field(default_factory=list)

    def validate_target(self, niche: str, city: str) -> None:
        """Validate that niche and city exist in configuration."""
        if niche not in self.niches:
            raise ConfigError(f"Unknown niche: {niche!r}")
        if city not in self.cities:
            raise ConfigError(f"Unknown city: {city!r}")


def _load_blocklist(path: Path) -> list[str]:
    if not path.is_file():
        raise ConfigError(f"Missing blocklist file: {path}")
    entries: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip().lower()
        if line and not line.startswith("#"):
            entries.append(line)
    return entries


def load_config(config_dir: Path) -> AppConfig:
    """Load and strictly validate config.yaml and blocklist.txt from config_dir."""
    yaml_path = config_dir / "config.yaml"
    if not yaml_path.is_file():
        raise ConfigError(f"Missing config file: {yaml_path}")

    try:
        raw_data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {yaml_path}: {exc}") from exc

    if not isinstance(raw_data, dict):
        raise ConfigError(f"Config root must be a mapping in {yaml_path}")

    blocklist = _load_blocklist(config_dir / "blocklist.txt")
    try:
        return AppConfig.model_validate({**raw_data, "blocklist": blocklist})
    except ValidationError as exc:
        raise ConfigError(f"Invalid configuration in {yaml_path}: {exc}") from exc
