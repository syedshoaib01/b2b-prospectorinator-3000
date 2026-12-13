# IMPLEMENTATION_PLAN.md

Execute phases in order. Each ends with its gate passing and one git commit. Do not start the next phase on a failing gate. Read `AGENTS.md` and `ARCHITECTURE.md` first. Make no live API calls.

## Phase 0: Scaffold
- Create the layout (§1), requirements, `pytest.ini`, `.gitignore`, `.dockerignore`, `.env.example`, config files, `Dockerfile`, compose file.
- Stub `cli.py` with all options.
- **Gate:** `pip install -r requirements-dev.txt`; `python -m prospector --help`; `docker compose build`.

## Phase 1: Contracts, settings, config
- `models.py` (§3), `settings.py`, `config.py` (validate every YAML key; unknown niche or city → exit 2).
- Tests: config loads; missing key fails for `places`/`all`, passes for `csv`; secrets masked in `repr`.
- **Gate:** `pytest -q`.

## Phase 2: Normalization and database
- `normalize.py` (§5); `db.py`: DDL, idempotent init, upsert/dedupe, `save_audit()` atomic, pending query, rescore reset, purge.
- Tests: phone and domain tables; shared social hosts do not merge; three-key dedupe; rollback leaves lead `PENDING`.
- **Gate:** `pytest -q`.

## Phase 3: Ingestion and quota
- `ingest/csv_import.py`, `quota.py`, `ingest/places.py` (§6).
- Tests: aliases and BOM; exact field mask; pagination; cap halts before the next request; retries counted.
- **Gate:** `pytest -q`.

## Phase 4: Filtering and scoring
- `filtering.py` (§9), `scoring.py` (§10), both pure.
- Tests: every table row and the boundaries 44/45/69/70, 2/3/14/15, 800/801, 4.29/4.3, 24/25.
- **Gate:** `pytest -q`.

## Phase 5: Audit engine
- `audit/probe.py`, `audit/html.py`, `audit/pagespeed.py` (§7–8).
- Resolver injectable; default uses `loop.getaddrinfo`.
- Tests: redirects, HTTP fallback, WAF vs. ordinary Cloudflare page, private-IP refusal, body cap, contact-page merge, each CMS, PSI 429 and timeout.
- **Gate:** `pytest -q`.

## Phase 6: Pipeline
- `pipeline.py`: 5 workers over the pending queue under `Semaphore(5)`; one shared client; per-lead commit; per-lead `except Exception` → `ERROR`; connectivity check; summary and peak RSS log.
- Wire `cli.py`: fail fast, exit codes, `--purge-places`.
- Tests: interrupted run resumes without re-auditing; `--rescore`; `--limit`.
- **Gate:** `pytest -q`.

## Phase 7: Export
- `export.py` (§11). Export every stored lead for niche + city, not only this run's. Empty batches still produce valid files.
- Tests: headers by column letter, formulas, validation ranges, hyperlinks, injection escaping, no overwrite.
- **Gate:** `pytest -q`.

## Phase 8: Container and handoff
- `docker compose build`.
- Put a small invented CSV in `data/imports` using `.test` domains; run `--source csv --niche interior_design --city hyderabad` (network needed only for the connectivity check).
- Confirm: non-root (`docker compose run --rm --entrypoint id prospector`), peak RSS < 250 MB, no container left (`docker compose ps -a`).
- Delete the smoke data and database.
- **Gate:** open a fresh session and run `/qa-audit`.

## First live run (owner, not the agent)
1. Resolve the Places compliance notice in `AGENTS.md`.
2. Add `.env`; set Google Cloud quota limits and billing alerts.
3. `git pull && docker compose build`
4. `docker compose run --rm prospector --niche interior_design --city hyderabad --limit 10`
5. Hand-check those 10 against the real sites before a full batch.
