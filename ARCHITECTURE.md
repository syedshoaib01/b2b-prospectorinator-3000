# ARCHITECTURE.md

## 1. Directory layout
```text
.
├── AGENTS.md
├── ARCHITECTURE.md
├── IMPLEMENTATION_PLAN.md
├── .agents/workflows/qa-audit.md
├── .env.example
├── .gitignore               # .env, data/, __pycache__/, .venv/, .pytest_cache/
├── .dockerignore            # .env, data/, tests/, .git, .venv/, .agents/
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── requirements-dev.txt
├── pytest.ini
├── config/
│   ├── config.yaml
│   └── blocklist.txt
├── prospector/
│   ├── __init__.py
│   ├── __main__.py
│   ├── cli.py               # Typer: one command
│   ├── settings.py          # secrets (pydantic-settings)
│   ├── config.py            # YAML -> pydantic
│   ├── models.py            # data contracts
│   ├── db.py                # DDL, upsert/dedupe, checkpoints
│   ├── normalize.py         # phone, URL, domain keys
│   ├── quota.py
│   ├── filtering.py         # blocklist, chain, boutique
│   ├── scoring.py
│   ├── pipeline.py          # orchestration
│   ├── export.py            # xlsx + csv
│   ├── ingest/{__init__.py,places.py,csv_import.py}
│   └── audit/{__init__.py,probe.py,html.py,pagespeed.py}
├── tests/{conftest.py,fixtures/,test_*.py}
└── data/                    # bind mount, git-ignored
    ├── imports/*.csv
    ├── exports/
    └── db/prospector.sqlite3
```

## 2. CLI and public interface
```text
docker compose run --rm prospector --niche interior_design --city hyderabad
  --source [places|csv|all]   default: all
  --rescore                   re-audit existing leads for this niche + city
  --limit N                   audit at most N pending leads
  --purge-places              null expired Places content, then exit
```
Exit codes: `0` success (including quota halt), `2` config error, `3` host network offline, `130` interrupted.

```python
# prospector/pipeline.py (stable contract used by tests)
async def run_pipeline(
    *, niche: str, city: str, source: Source,
    data_dir: Path, config_dir: Path,
    rescore: bool = False, limit: int | None = None,
    resolver: Callable[[str], Awaitable[list[str]]] | None = None,
) -> RunSummary: ...
```

Flow: load settings and config → ingest (CSV, then Places) → upsert with dedupe → for each `PENDING`/`ERROR` lead: filter → probe → parse → PageSpeed → score → commit → export all stored leads for niche + city → log summary and peak RSS (`resource.getrusage(...).ru_maxrss`).

## 3. Data contracts
```python
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field

class Source(StrEnum):
    PLACES = "places"; CSV = "csv"; ALL = "all"

class LeadStatus(StrEnum):
    PENDING = "PENDING"; AUDITED = "AUDITED"; BLOCKED = "BLOCKED"
    FILTERED = "FILTERED"; ERROR = "ERROR"; PURGED = "PURGED"

class Outcome(StrEnum):
    LIVE = "LIVE"; NO_WEBSITE = "NO_WEBSITE"; SOCIAL_ONLY = "SOCIAL_ONLY"
    UNREACHABLE = "UNREACHABLE"; HTTP_ERROR = "HTTP_ERROR"
    BOT_BLOCKED = "BOT_BLOCKED_MANUAL_CHECK"

class CMS(StrEnum):
    WIX = "Wix"; SQUARESPACE = "Squarespace"; WORDPRESS = "WordPress"
    WEBFLOW = "Webflow"; SHOPIFY = "Shopify"; SOCIAL = "Linktree/Social"
    CUSTOM = "Custom"

class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

class LeadIn(Strict):
    source: Source
    niche: str
    city: str
    name: str = Field(min_length=1, max_length=300)
    place_id: str | None = None
    address: str | None = None
    phone_raw: str | None = None
    phone_e164: str | None = Field(default=None, pattern=r"^\+91[1-9]\d{9}$")
    website_url: str | None = None
    domain_key: str | None = None
    maps_uri: str | None = None
    business_status: str | None = None
    types: list[str] = []
    rating: float | None = Field(default=None, ge=0, le=5)
    user_rating_count: int = Field(default=0, ge=0)
    category: str | None = None

class HtmlSignals(Strict):
    has_whatsapp: bool = False
    has_clickable_phone: bool = False
    has_email: bool = False
    has_enquiry_form: bool = False
    has_mobile_viewport: bool = False
    instagram_url: str | None = None
    linkedin_url: str | None = None
    behance_or_houzz_url: str | None = None

class ProbeResult(Strict):
    outcome: Outcome
    http_status: int | None = None
    final_url: str | None = None
    is_https: bool = False
    response_time_ms: int | None = None
    cms: CMS = CMS.CUSTOM
    signals: HtmlSignals = HtmlSignals()
    error: str | None = None

class PageSpeedResult(Strict):
    mobile_perf_score: int | None = Field(default=None, ge=0, le=100)
    mobile_seo_score: int | None = Field(default=None, ge=0, le=100)
    lcp_seconds: float | None = None

class Score(Strict):
    website_gap: int = Field(ge=0, le=2)
    business_activity: int = Field(ge=0, le=2)
    ability_to_pay: int = Field(ge=0, le=2)
    auto_score: int = Field(ge=0, le=6)
    findings: list[str] = []

class RunSummary(Strict):
    ingested: int = 0
    duplicates: int = 0
    audited: int = 0
    blocked: int = 0
    filtered: int = 0
    errors: int = 0
    places_calls: int = 0
    quota_halted: bool = False
    xlsx_path: Path | None = None
    csv_path: Path | None = None
```

## 4. SQLite DDL
```sql
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS leads (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  niche TEXT NOT NULL,
  city TEXT NOT NULL,
  place_id TEXT,
  name TEXT,
  address TEXT,
  phone_raw TEXT,
  phone_e164 TEXT,
  website_url TEXT,
  domain_key TEXT,
  maps_uri TEXT,
  business_status TEXT,
  types_json TEXT NOT NULL DEFAULT '[]',
  rating REAL,
  user_rating_count INTEGER NOT NULL DEFAULT 0,
  category TEXT,
  high_value_boutique INTEGER NOT NULL DEFAULT 0,
  location_count INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'PENDING'
    CHECK (status IN ('PENDING','AUDITED','BLOCKED','FILTERED','ERROR','PURGED')),
  exclusion_reason TEXT,
  places_fetched_at TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_leads_place ON leads(place_id) WHERE place_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_leads_domain ON leads(domain_key) WHERE domain_key IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_leads_phone ON leads(phone_e164) WHERE phone_e164 IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_leads_batch ON leads(niche, city, status);

CREATE TABLE IF NOT EXISTS audits (
  lead_id INTEGER PRIMARY KEY REFERENCES leads(id) ON DELETE CASCADE,
  outcome TEXT NOT NULL,
  http_status INTEGER,
  final_url TEXT,
  is_https INTEGER NOT NULL DEFAULT 0,
  response_time_ms INTEGER,
  cms TEXT,
  has_whatsapp INTEGER, has_clickable_phone INTEGER, has_email INTEGER,
  has_enquiry_form INTEGER, has_mobile_viewport INTEGER,
  instagram_url TEXT, linkedin_url TEXT, behance_or_houzz_url TEXT,
  mobile_perf_score INTEGER, mobile_seo_score INTEGER, lcp_seconds REAL,
  website_gap INTEGER, business_activity INTEGER, ability_to_pay INTEGER,
  auto_score INTEGER,
  findings_json TEXT NOT NULL DEFAULT '[]',
  error TEXT,
  audited_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS api_usage (
  month TEXT NOT NULL,            -- YYYY-MM (UTC)
  sku TEXT NOT NULL,              -- 'text_search_enterprise'
  request_count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (month, sku)
);
```

## 5. Normalization and dedupe
**Phone:** keep digits; drop a leading `00`; `91` + 10 digits → last 10; `0` + 10 digits → drop `0`. Accept 10 digits not starting with `0` as `+91XXXXXXXXXX`. Toll-free and anything else → `None` (raw value kept).

**Domain key:** lowercase host without scheme, `www.`, port, path or query, reduced to registrable domain (handle `co.in`, `org.in`, `net.in`, `firm.in`, `gen.in`, `ind.in`, `co.uk`, `com.au`).
- Social, link-hub and blocklisted hosts → `None`, so unrelated businesses never merge.
- Free-builder hosts keep the full host; `sites.google.com` also keeps the first two path segments.
- Keep `website_url` intact for probing.

**Dedupe priority:** `place_id` → `domain_key` → `phone_e164`. On match, fill only empty fields, and never copy an identity key already held by another lead. A new `place_id` or phone on a shared domain increments `location_count`. Existing audited leads are not re-audited without `--rescore`.

**CSV:** UTF-8 with BOM allowed; headers are case-insensitive and mapped by `csv.aliases`. Rows without a name are skipped with a warning. Invalid numbers become empty. All files in `/data/imports` are assigned to the run's `--niche` and `--city`, so keep only that batch there.

## 6. Google Places API (New)
`POST https://places.googleapis.com/v1/places:searchText`

Headers: `X-Goog-Api-Key`, `X-Goog-FieldMask` (constant in AGENTS.md §5), `Content-Type: application/json`.

```json
{"textQuery": "interior designers in Jubilee Hills, Hyderabad", "pageSize": 20, "regionCode": "IN", "languageCode": "en"}
```
- Follow `nextPageToken` with an otherwise identical body, as `pageToken`; max 3 pages (60 results) per query.
- Queries = every `niches.<niche>.queries` template × every city locality.
- Retry 429/5xx up to 2 times with backoff, each attempt reserving quota. 400/403 → log a sanitized error and stop Places ingestion.
- `websiteUri`, `nationalPhoneNumber`, `rating`, `userRatingCount` bill as Text Search Enterprise.
- Free cap: 1,000/month at global pricing; India-pricing billing accounts list 7,000. Keep 850 unless you confirm your account's tier.

**Retention:** `--purge-places` takes Places-sourced leads older than `places.content_retention_days`, nulls name, address, phone, website, domain key, maps URI, status, types, rating, count and audit URLs, keeps `place_id`, sets `PURGED`. A later Places hit refreshes the row to `PENDING`. Delete old export files by hand. See the compliance notice in AGENTS.md.

## 7. Website probe
1. No URL → `NO_WEBSITE`. Social or link-hub host → `SOCIAL_ONLY` (store Instagram/LinkedIn URL; no fetch, no PageSpeed).
2. Try `https://` first; on connect/TLS failure try `http://`. Follow redirects manually, max 5, 12 s timeout, IP check per hop.
3. **WAF first:** status 401/403/429, header `cf-mitigated: challenge`, or body markers (`<title>Just a moment` with `cf-chl`, `_Incapsula_Resource`, `Sucuri WebSite Firewall`) → `BOT_BLOCKED_MANUAL_CHECK`. The presence of Cloudflare alone is not a block.
4. Other 4xx/5xx → `HTTP_ERROR`. DNS, TLS, connect or timeout failure → `UNREACHABLE`.
5. Before committing `UNREACHABLE`, `GET https://www.google.com/generate_204` (cache 30 s). If that fails, leave the lead `PENDING` and exit `3`.

**CMS signatures** (headers + HTML): Wix (`wixstatic.com`, `x-wix-request-id`, generator), Squarespace (`static1.squarespace.com`), WordPress (`/wp-content/`, generator), Webflow (`data-wf-site`), Shopify (`cdn.shopify.com`), else Custom.

**Signals** (homepage OR one same-domain contact link, else about link):
| Signal | Rule |
|---|---|
| WhatsApp | `wa.me/`, `api.whatsapp.com`, `whatsapp:`, or `whatsapp` in element class/id |
| Phone | `a[href^="tel:"]` |
| Email | `mailto:` or visible-text regex, excluding `example.`, image suffixes, `sentry` |
| Enquiry form | `<form>` not marked search/newsletter/subscribe, with a `tel` input, or ≥2 of text/email/textarea |
| Viewport | `meta[name=viewport]` on the homepage |
| Social | first outbound Instagram, LinkedIn, Behance/Houzz link; skip share links |

## 8. PageSpeed Insights v5
`GET https://pagespeedonline.googleapis.com/pagespeedonline/v5/runPagespeed`

Params: `url`, `strategy=MOBILE`, `category=PERFORMANCE`, `category=SEO`, `key` (if set). Let `httpx` encode them. Call only for `LIVE` sites.

- `lighthouseResult.categories.performance.score` × 100
- `lighthouseResult.categories.seo.score` × 100
- `lighthouseResult.audits["largest-contentful-paint"].numericValue` / 1000

Timeout 60 s (separate from the probe's 12 s). 429 → up to 3 retries with exponential backoff and jitter, honoring `Retry-After`. Timeout or failure → all `None`. Set an API key: keyless quota is unreliable and may be zero.

## 9. Filtering
Applied in order; the first hit wins:
1. `CLOSED_PERMANENTLY` → `FILTERED`.
2. Host equals or is a subdomain of a blocklist entry → `BLOCKLIST_AGGREGATOR`.
3. `user_rating_count > 800` **and** (chain keyword in name, or `location_count >= 3`) → `ENTERPRISE_CHAIN`.

`HIGH_VALUE_BOUTIQUE`: locality (word-boundary, name or address) or luxury keyword (word-boundary, **name only**, so "Villa No. 5" addresses do not match). `architects` will tag much of the architecture vertical; tune in config if noisy.

## 10. Scoring math
`auto_score = website_gap + business_activity + ability_to_pay` (0–6). `final = auto + commercial_value (0–2) + decision_access (0–2)`.

**Website gap** (first match):
| Pts | Condition |
|---|---|
| 2 | `NO_WEBSITE`, `SOCIAL_ONLY`, `UNREACHABLE`, `HTTP_ERROR`, not HTTPS, or perf < 45 |
| 1 | perf 45–69, or no viewport, or (no WhatsApp **and** no enquiry form), or perf unknown (`PERF_UNKNOWN`) |
| 0 | HTTPS, perf ≥ 70, viewport, and WhatsApp or form |

**Business activity** (`OPERATIONAL` only; missing CSV status counts as operational when configured):
| Pts | Condition |
|---|---|
| 2 | reviews ≥ 15 and (`LIVE` website or Instagram) |
| 1 | reviews 3–14; **or** reviews ≥ 15 with no website/Instagram |
| 0 | otherwise |

The second clause of the 1-point row resolves a gap in the business rules, which would otherwise score a well-reviewed studio with no website at 0. Controlled by `scoring.active_without_presence_points`.

**Ability to pay:**
| Pts | Condition |
|---|---|
| 2 | custom domain and (boutique, or rating ≥ 4.3 and reviews ≥ 25) |
| 1 | custom domain |
| 0 | no website, social/link-hub, or free subdomain |

`BOT_BLOCKED` leads are not scored.

## 11. Excel layout
`/data/exports/shortlist_{niche}_{city}_{YYYY-MM-DD}.xlsx` (date in IST, fixed `+05:30` offset) and a `.csv` of Tab 1.

**Tab 1 `Actionable Shortlist`** (`AUDITED`). Sort: auto score desc, boutique desc, reviews desc, name asc.

| Col | Header | Col | Header |
|---|---|---|---|
| A | Rank | P | LCP (s) |
| B | Business Name | Q | Audit Findings |
| C | Address | R | Website Gap |
| D | Phone | S | Business Activity |
| E | Website | T | Ability to Pay |
| F | Google Maps | U | Auto Score (0-6) |
| G | Instagram | V | Commercial Value (0-2) |
| H | LinkedIn | W | Decision-Maker Access (0-2) |
| I | WhatsApp Test | X | Final Score (0-10) |
| J | Rating | Y | Priority Tier |
| K | Reviews | Z | Founder / Decision Maker |
| L | Boutique | AA | Diagnosed Opportunity |
| M | CMS | AB | Custom Pitch Angle |
| N | Mobile Perf | AC | Outreach Status |
| O | Mobile SEO | AD | Lead ID |

For each data row `r`:
```text
X: =SUM(U{r}:W{r})
Y: =IF(X{r}>=8,"HIGH PRIORITY",IF(X{r}>=6,"POTENTIAL","LOW"))
```
- V:W data validation: whole number 0–2, blank allowed, stop on error. Skip when there are no rows.
- AC list: `Not Contacted,Contacted,Replied,Meeting,Won,Lost`.
- Freeze `C2`, autofilter `A1:AD{n}`, bold white on dark-blue header, yellow input cells, wrapped text in Q/AA/AB.
- `I`: `https://wa.me/91XXXXXXXXXX` only when the 10 digits start 6–9. This tests a likely mobile, not registration.
- Hyperlinks only for `http`/`https`. Untrusted strings starting with `=` get `data_type="s"`. In CSV, prefix `'` to values starting `= + - @`, except valid `+91` phones. CSV carries computed values for X and Y, not formulas.

**Tab 2 `Manual Check (WAF Blocked)`:** Business Name, Phone, Website, Google Maps, HTTP Status, Reason, Rating, Reviews, Boutique.
**Tab 3 `Filtered & Chains`:** Business Name, Phone, Website, Address, Reviews, Exclusion Reason.

## 12. `config/config.yaml`
```yaml
niches:
  interior_design:
    queries: ["interior designers in {locality}, {city}", "turnkey interior design studio in {locality}, {city}"]
  architecture:
    queries: ["architecture firms in {locality}, {city}", "boutique architects in {locality}, {city}"]
  real_estate_dev:
    queries: ["villa developers in {locality}, {city}", "residential real estate developers in {locality}, {city}"]
cities:
  hyderabad:
    display_name: Hyderabad
    localities: [Jubilee Hills, Banjara Hills, Kokapet, Gachibowli, Madhapur, Financial District]
places:
  max_enterprise_calls_per_month: 850
  page_size: 20
  max_pages: 3
  content_retention_days: 30
audit:
  concurrency: 5
  timeout_seconds: 12
  max_redirects: 5
  max_html_bytes: 2000000
  user_agent: "Mozilla/5.0 (compatible; ProspectorAudit/1.0)"
pagespeed:
  timeout_seconds: 60
  max_retries: 3
  backoff_base_seconds: 2
filtering:
  chain_review_threshold: 800
  chain_min_locations: 3
  chain_keywords: [franchise, experience centre, experience center, livspace, homelane, design cafe]
  luxury_keywords: [atelier, bespoke, turnkey, couture, estates, villa, architects]
  social_hosts: [instagram.com, facebook.com, linktr.ee, linkedin.com, wa.me, youtube.com, houzz.com, houzz.in]
  free_domain_suffixes: [blogspot.com, wordpress.com, business.site, wixsite.com, weebly.com, squarespace.com, webflow.io, myshopify.com, sites.google.com]
scoring:
  perf_poor_below: 45
  perf_good_from: 70
  reviews_active: 15
  reviews_some: 3
  pay_min_rating: 4.3
  pay_min_reviews: 25
  active_without_presence_points: 1
  csv_missing_status_is_operational: true
csv:
  aliases:
    name: [name, business_name]
    phone: [phone, national_phone]
    website: [website, url]
    address: [address]
    rating: [rating]
    user_rating_count: [reviews, user_rating_count]
    category: [category]
    business_status: [business_status]
```

## 13. `config/blocklist.txt`
```text
justdial.com
sulekha.com
99acres.com
magicbricks.com
housing.com
wedmegood.com
urbancompany.com
livspace.com
homelane.com
designcafe.com
```

## 14. `.env.example`
```dotenv
# Required for --source places or all
GOOGLE_PLACES_API_KEY=
# Optional in code, strongly recommended
PAGESPEED_API_KEY=
```
`Settings` uses `SecretStr | None` with `env_ignore_empty=True`. Missing Places key with `places`/`all` exits `2` before any I/O.

## 15. Container files
```dockerfile
# Dockerfile
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt \
 && useradd --uid 1000 --create-home appuser \
 && mkdir -p /data/imports /data/exports /data/db \
 && chown -R appuser:appuser /data
COPY prospector ./prospector
COPY config ./config
USER appuser
ENTRYPOINT ["python", "-m", "prospector"]
```
```yaml
# docker-compose.yml
services:
  prospector:
    build: .
    platform: linux/amd64
    env_file:
      - path: .env
        required: false
    volumes:
      - ./data:/data
      - ./config:/app/config:ro
    mem_limit: 250m
    memswap_limit: 250m
    cpus: 2
    init: true
    restart: "no"
```
```text
# requirements.txt
httpx~=0.28
beautifulsoup4~=4.12
openpyxl~=3.1
PyYAML~=6.0
pydantic~=2.9
pydantic-settings~=2.6
typer~=0.15

# requirements-dev.txt
-r requirements.txt
pytest~=8.3
respx~=0.22
```
```ini
# pytest.ini
[pytest]
pythonpath = .
testpaths = tests
```
Server: create `./data/{imports,exports,db}` and `sudo chown -R 1000:1000 data` before the first run.

## 16. References
- https://developers.google.com/maps/documentation/places/web-service/data-fields
- https://developers.google.com/maps/billing-and-pricing/pricing-categories
- https://cloud.google.com/maps-platform/terms
- https://cloud.google.com/maps-platform/terms/maps-service-terms
- https://developers.google.com/speed/docs/insights/v5/get-started
