# AGENTS.md

Persistent rules for every agent session in this repository. Read this first, then `ARCHITECTURE.md`, then `IMPLEMENTATION_PLAN.md`.

> **OWNER ACTION REQUIRED BEFORE LIVE PLACES RUNS.** Google Maps Platform Terms §3.2.3 prohibits exporting or saving Places content such as business names and addresses; `place_id` is the clear caching exception. Storing Places results in SQLite/Excel, as this design specifies, conflicts with that and can put the API account at risk. Get the terms for your billing account reviewed, or run `--source csv` with data you have the right to store. Directory exports and scraper CSVs carry their own terms. `--purge-places` limits retention but does **not** make storage compliant.

## 1. Mission
Ephemeral CLI that discovers, deduplicates, audits and pre-scores (0–6) B2B leads, then exports an Excel shortlist for manual scoring (0–4). It never sends outreach.

## 2. Target hardware
- Ubuntu Server, Intel i5 Ivy Bridge, 2 cores / 4 threads, **AVX1 only, no AVX2**, 8 GB RAM.
- `linux/amd64`, `python:3.11-slim`.
- Peak container RSS **< 250 MB**. Process exits after each run. No daemons, no schedulers, no web server.

## 3. Dependencies
Runtime allowlist: `httpx`, `beautifulsoup4`, `openpyxl`, `PyYAML`, `pydantic` v2, `pydantic-settings`, `typer`, stdlib.
Dev allowlist: `pytest`, `respx`.

**Banned:** `pandas`, `numpy`, `scipy`, `lxml`, `playwright`, `selenium`, `chromium`, `html5lib`, `requests`, `aiohttp`, `sqlalchemy`, `tldextract`, `pytest-asyncio`.

Adding any other direct dependency requires the owner's approval.

## 4. Coding invariants
1. `BeautifulSoup(html, "html.parser")` only.
2. All HTTP goes through `httpx.AsyncClient`. Lead audits are bounded by `asyncio.Semaphore(5)`.
3. Stream response bodies and stop at `audit.max_html_bytes`.
4. SQL is parameterized. One `sqlite3` connection, WAL mode, used from the event-loop thread only. No `await` inside a transaction.
5. Each audit result and lead status change commit in **one transaction, per lead**.
6. Scoring, filtering and normalization are pure functions with no I/O.
7. Thresholds, keywords, localities and queries live in `config/`, not in code.
8. Never log API keys or full request URLs. Set the `httpx` and `httpcore` loggers to `WARNING`.
9. Scraped and CSV strings are untrusted. Never let them become spreadsheet formulas.
10. Refuse to fetch hosts that resolve to non-global IP addresses; re-check on every redirect hop.
11. Never overwrite an existing export. Append `_v2`, `_v3`, ... (the owner types notes into these files).
12. Type hints everywhere. No bare `except:`. A single lead's failure never aborts the batch.

## 5. API quota guards
- Places: only `places:searchText`. No Place Details calls.
- Field mask is a code constant, exactly:
  `places.id,places.displayName,places.formattedAddress,places.businessStatus,places.types,places.googleMapsUri,places.nationalPhoneNumber,places.websiteUri,places.rating,places.userRatingCount,nextPageToken`
- Never add Atmosphere fields (`places.reviews`, `places.editorialSummary`, etc.).
- **Reserve quota before sending**: increment `api_usage` in a `BEGIN IMMEDIATE` transaction, then call. Retries and extra pages each count.
- Cap: `places.max_enterprise_calls_per_month` (default 850). At the cap, warn, stop Places calls, continue the rest of the run.
- The counter only sees this database. Also set a daily quota limit and billing alert in Google Cloud.
- PageSpeed: exponential backoff on 429, `None` on timeout or exhaustion.

## 6. Testing
- Tests are fully offline: `respx` plus an injected DNS resolver. A live call in a test is a failure.
- Never use real API keys or real businesses in fixtures. Use `.test` domains.
- Async code is tested with `asyncio.run`.

## 7. Definition of done
`pytest -q` passes, the Docker image builds, the container runs as `appuser`, and `/qa-audit` reports no FAIL.

## 8. Change discipline
If code and `ARCHITECTURE.md` disagree, stop and report it. Do not silently change contracts, scoring math or Excel column letters.
