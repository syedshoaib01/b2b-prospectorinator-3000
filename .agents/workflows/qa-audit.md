---
description: Independent offline QA audit of the prospecting pipeline against AGENTS.md and ARCHITECTURE.md
---
# /qa-audit

You are an independent verifier. Do not trust earlier sessions or existing tests. You may create or edit files only under `tests/`. **Do not fix application code**; report defects. Never make live API calls or read `.env`.

## Step 1: Static compliance
Read `AGENTS.md` and `ARCHITECTURE.md`, then check:
- No banned package in `requirements*.txt`, in any import (scan with `ast`), or in `docker compose run --rm --entrypoint pip prospector freeze`.
- `Dockerfile`: `python:3.11-slim`, final `USER appuser`; `id` in the container is not uid 0.
- `.env.example` has both keys with empty values; `git ls-files` shows no `.env`, database or export.
- Field mask matches AGENTS.md exactly; no Atmosphere field anywhere.
- Only `html.parser`; `httpx` loggers suppressed; no key in logs.

## Step 2: Write the fixture `tests/fixtures/mock_leads.csv`
```csv
name,phone,website,address,rating,reviews,category,business_status
Nest Studio Atelier,+91 98480 00001,https://www.nestatelier.test/,"Road No 36, Jubilee Hills, Hyderabad",4.8,60,Interior Designer,OPERATIONAL
Sai Interiors,9848000002,,"Kukatpally, Hyderabad",4.1,22,Interior Designer,OPERATIONAL
Dream Spaces,09848000003,http://dreamspaces-dead.test,"Miyapur, Hyderabad",3.9,8,Interior Designer,OPERATIONAL
Urban Shield Designs,98480-00004,https://urbanshield.test,"Kondapur, Hyderabad",4.5,40,Interior Designer,OPERATIONAL
Home Canvas,9848000005,https://homecanvas.test,"Manikonda, Hyderabad",4.4,30,Interior Designer,OPERATIONAL
Listing Page Interiors,9848000006,https://www.justdial.com/Hyderabad/listing,"Ameerpet, Hyderabad",4.0,50,Interior Designer,OPERATIONAL
Mega Modular Experience Centre,9848000007,https://megamodular.test,"Ameerpet, Hyderabad",4.6,1500,Interior Designer,OPERATIONAL
Rao Design House,9848000008,https://raodesign.test,"Begumpet, Hyderabad",4.7,950,Interior Designer,OPERATIONAL
Sai Interiors and Decor,+91-98480-00002,,"Kukatpally, Hyderabad",4.1,22,Interior Designer,OPERATIONAL
Nest Studio,9848000010,HTTP://NestAtelier.test/contact,"Jubilee Hills, Hyderabad",4.8,60,Interior Designer,OPERATIONAL
Linea Works,9848000011,https://lineaworks.test,"Somajiguda, Hyderabad",4.0,12,Interior Designer,OPERATIONAL
Studio Marigold,9848000012,https://instagram.com/studiomarigold.test,"Banjara Hills, Hyderabad",4.9,35,Interior Designer,OPERATIONAL
Teak and Tile,9848000013,http://teaktile.test,"Gachibowli, Hyderabad",4.4,27,Interior Designer,OPERATIONAL
Courtyard Concepts,9848000014,https://courtyard.test,"Kokapet, Hyderabad",,2,Interior Designer,OPERATIONAL
Vista Villa Interiors,9848000015,https://vistavilla.test,"Tellapur, Hyderabad",4.2,18,Interior Designer,OPERATIONAL
```

## Step 3: Harness (`tests/conftest.py`)
- Copy `config/` to a temp dir; set `backoff_base_seconds: 0`. Copy the fixture to `tmp_path/imports/`.
- `respx` with every route mocked and unmatched requests failing. Autouse fixture makes real `socket.getaddrinfo` raise.
- Injected resolver returns a public IP (`93.184.216.34`) for `.test` hosts and raises `socket.gaierror` for `dreamspaces-dead.test`.
- Connectivity URL returns 204.
- A "good" page has HTTPS, viewport meta, `wa.me` link and an enquiry form with name + phone.

| Row | Homepage mock | PSI perf |
|---|---|---|
| 1 | good | 85 |
| 3 | DNS failure | not called |
| 4 | 403, `server: cloudflare`, `cf-mitigated: challenge` | not called |
| 5 | Wix generator, viewport, `tel:` only | 32 |
| 8 | viewport, enquiry form, no WhatsApp | 75 |
| 11 | WhatsApp and form, no viewport | 78 |
| 13 | HTTPS raises `ConnectError`; HTTP returns good page | 80 |
| 14 | 404 | not called |
| 15 | good | raises `ReadTimeout` |

Rows 2 and 12 make no site request. Rows 6 and 7 must make none either.

## Step 4: Required tests

### 4.1 End to end (`--source csv`)
Expect `duplicates == 2`, 13 stored leads, 10 `AUDITED`, 1 `BLOCKED`, 2 `FILTERED`, 0 `ERROR`.

Tab 1 order and scores `(gap, activity, pay = auto, boutique)`:

| Rank | Row | Scores |
|---|---|---|
| 1 | Teak and Tile | 2,2,2 = 6, yes |
| 2 | Home Canvas | 2,2,2 = 6, no |
| 3 | Vista Villa Interiors | 1,2,2 = 5, yes |
| 4 | Nest Studio Atelier | 0,2,2 = 4, yes |
| 5 | Studio Marigold | 2,2,0 = 4, yes |
| 6 | Courtyard Concepts | 2,0,2 = 4, yes |
| 7 | Rao Design House | 0,2,2 = 4, no |
| 8 | Dream Spaces | 2,1,1 = 4, no |
| 9 | Sai Interiors | 2,1,0 = 3, no |
| 10 | Linea Works | 1,1,1 = 3, no |

Tab 2: Urban Shield Designs. Tab 3: Listing Page (`BLOCKLIST_AGGREGATOR`), Mega Modular (`ENTERPRISE_CHAIN`).

### 4.2 Parsing and dedupe
Phone formats; domain keys; two different Instagram studios stay separate; two different aggregator listings stay separate; newsletter and search forms rejected; contact-page WhatsApp detected.

### 4.3 SQLite resume
Set concurrency to 1. Patch the probe to raise a custom `BaseException` on the 5th lead reaching it; assert with `pytest.raises(BaseException)`. Record audited IDs and `audited_at`. Restore and rerun: earlier rows are unchanged and not requested again, the rest complete, no duplicates.

### 4.4 Quota halt
Use `--source places` with a dummy key. Set the cap to 850 and seed the current month at 848. Mock responses that always return `nextPageToken`. Expect exactly 2 calls, count 850, `quota_halted`, a warning, exit 0 and exports written. Rerun: 0 calls. Also check that a new month starts at 0 and a 429 retry consumes quota. Assert the field mask header on every call.

### 4.5 Workbook (`tests/test_workbook.py`)
```python
from openpyxl import load_workbook

HEADERS = {"A": "Rank", "B": "Business Name", "U": "Auto Score (0-6)",
           "V": "Commercial Value (0-2)", "W": "Decision-Maker Access (0-2)",
           "X": "Final Score (0-10)", "Y": "Priority Tier",
           "AC": "Outreach Status", "AD": "Lead ID"}

def assert_workbook(path):
    wb = load_workbook(path, data_only=False)
    assert wb.sheetnames == ["Actionable Shortlist",
                             "Manual Check (WAF Blocked)", "Filtered & Chains"]
    ws = wb["Actionable Shortlist"]
    for col, header in HEADERS.items():
        assert ws[f"{col}1"].value == header
    assert ws.max_row == 11
    for r in range(2, ws.max_row + 1):
        assert ws[f"X{r}"].value == f"=SUM(U{r}:W{r})"
        assert ws[f"Y{r}"].value == (
            f'=IF(X{r}>=8,"HIGH PRIORITY",IF(X{r}>=6,"POTENTIAL","LOW"))')
        assert isinstance(ws[f"U{r}"].value, int)
        assert ws[f"V{r}"].value is None and ws[f"W{r}"].value is None
    rules = [d for d in ws.data_validations.dataValidation if d.type == "whole"]
    for cell in ("V2", "W2", "V11", "W11"):
        assert any(cell in d.sqref and d.formula1 == "0" and d.formula2 == "2"
                   for d in rules)
    assert ws.freeze_panes == "C2"
```
Also check hyperlinks, that a name like `=HYPERLINK("http://x.test")` stays a string, that a rerun creates `_v2`, and that an empty batch exports cleanly.

### 4.6 Safety
Redirect to `127.0.0.1` or a private address is refused. Offline connectivity check leaves the lead `PENDING` and exits 3. A sentinel API key never appears in logs. `--purge-places` keeps `place_id` and clears content.

## Step 5: Run
```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
docker compose build
```
Then run a `--source csv` container smoke test against a temporary data directory with website-less rows only. Check peak RSS < 250 MB and that no container remains.

Offline tests do not prove memory use under real HTML load or live API compatibility. Report both as **NOT VERIFIED** unless measured.

## Step 6: Report
Output a table: `Check | PASS / FAIL / NOT VERIFIED | Evidence`. For each FAIL give file, line, expected, actual and reproduction command. Never weaken an assertion to make it pass. Verdict: `SHIP` only with zero FAILs.
