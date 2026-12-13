"""Excel (.xlsx) and CSV shortlist exporter with formula-injection protection."""

import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from prospector.db import get_leads_for_export
from prospector.models import LeadStatus

IST = timezone(timedelta(hours=5, minutes=30))
_VALID_IN_PHONE_RE = re.compile(r"^\+91[1-9]\d{9}$")
_WA_MOBILE_RE = re.compile(r"^\+91([6-9]\d{9})$")

TAB1_NAME = "Actionable Shortlist"
TAB2_NAME = "Manual Check (WAF Blocked)"
TAB3_NAME = "Filtered & Chains"

TAB1_HEADERS = [
    "Rank",
    "Business Name",
    "Address",
    "Phone",
    "Website",
    "Google Maps",
    "Instagram",
    "LinkedIn",
    "WhatsApp Test",
    "Rating",
    "Reviews",
    "Boutique",
    "CMS",
    "Mobile Perf",
    "Mobile SEO",
    "LCP (s)",
    "Audit Findings",
    "Website Gap",
    "Business Activity",
    "Ability to Pay",
    "Auto Score (0-6)",
    "Commercial Value (0-2)",
    "Decision-Maker Access (0-2)",
    "Final Score (0-10)",
    "Priority Tier",
    "Founder / Decision Maker",
    "Diagnosed Opportunity",
    "Custom Pitch Angle",
    "Outreach Status",
    "Lead ID",
]

TAB2_HEADERS = [
    "Business Name",
    "Phone",
    "Website",
    "Google Maps",
    "HTTP Status",
    "Reason",
    "Rating",
    "Reviews",
    "Boutique",
]

TAB3_HEADERS = [
    "Business Name",
    "Phone",
    "Website",
    "Address",
    "Reviews",
    "Exclusion Reason",
]

_HEADER_FILL = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_INPUT_FILL = PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid")
_LINK_FONT = Font(color="0563C1", underline="single")
_WRAP_ALIGN = Alignment(wrap_text=True, vertical="top")


def _next_export_paths(
    exports_dir: Path,
    *,
    niche: str,
    city: str,
    now: datetime | None = None,
) -> tuple[Path, Path]:
    exports_dir.mkdir(parents=True, exist_ok=True)
    ts = (now or datetime.now(IST)).astimezone(IST)
    stem_base = f"shortlist_{niche}_{city}_{ts.strftime('%Y-%m-%d')}"
    version = 1
    while True:
        suffix = "" if version == 1 else f"_v{version}"
        xlsx_path = exports_dir / f"{stem_base}{suffix}.xlsx"
        csv_path = exports_dir / f"{stem_base}{suffix}.csv"
        if not xlsx_path.exists() and not csv_path.exists():
            return xlsx_path, csv_path
        version += 1


def _is_http_url(val: str | None) -> bool:
    if not val:
        return False
    return val.strip().lower().startswith(("http://", "https://"))


def _whatsapp_test_url(phone_e164: str | None) -> str | None:
    if not phone_e164:
        return None
    match = _WA_MOBILE_RE.match(phone_e164.strip())
    if not match:
        return None
    return f"https://wa.me/91{match.group(1)}"


def _priority_tier(score: int) -> str:
    if score >= 8:
        return "HIGH PRIORITY"
    if score >= 6:
        return "POTENTIAL"
    return "LOW"


def _set_cell(
    ws,
    row: int,
    col: int,
    value: object,
    *,
    hyperlink: bool = False,
    wrap: bool = False,
    fill: PatternFill | None = None,
) -> None:
    cell = ws.cell(row=row, column=col)
    if isinstance(value, str):
        cell.value = value
        if value.lstrip().startswith(("=", "+", "-", "@")):
            cell.data_type = "s"
        if hyperlink and _is_http_url(value):
            cell.hyperlink = value
            cell.font = _LINK_FONT
    else:
        cell.value = value
    if wrap:
        cell.alignment = _WRAP_ALIGN
    if fill is not None:
        cell.fill = fill


def _style_header_row(ws, headers: list[str]) -> None:
    for col_idx, title in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=title)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT


def _csv_escape(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        stripped = value.strip()
        if value.lstrip().startswith(("=", "+", "-", "@")) and not _VALID_IN_PHONE_RE.match(
            stripped
        ):
            return f"'{value}"
        return value
    return str(value)


def _parse_findings(raw_json: str | None) -> str:
    if not raw_json:
        return ""
    try:
        items = json.loads(raw_json)
    except json.JSONDecodeError:
        return ""
    if not isinstance(items, list):
        return ""
    return "; ".join(str(item) for item in items if item)


def export_batch(
    conn: sqlite3.Connection,
    *,
    niche: str,
    city: str,
    exports_dir: Path,
    now: datetime | None = None,
) -> tuple[Path, Path]:
    """Export all stored leads for niche + city to a versioned .xlsx and .csv."""
    rows = get_leads_for_export(conn, niche=niche, city=city)
    audited_rows = [r for r in rows if r["status"] == LeadStatus.AUDITED.value]
    blocked_rows = [r for r in rows if r["status"] == LeadStatus.BLOCKED.value]
    filtered_rows = [r for r in rows if r["status"] == LeadStatus.FILTERED.value]

    audited_rows.sort(
        key=lambda r: (
            -(int(r["auto_score"]) if r["auto_score"] is not None else 0),
            -int(bool(r["high_value_boutique"])),
            -int(r["user_rating_count"] or 0),
            str(r["name"] or "").lower(),
        )
    )
    blocked_rows.sort(
        key=lambda r: (
            -int(bool(r["high_value_boutique"])),
            -int(r["user_rating_count"] or 0),
            str(r["name"] or "").lower(),
        )
    )
    filtered_rows.sort(
        key=lambda r: (
            -int(r["user_rating_count"] or 0),
            str(r["name"] or "").lower(),
        )
    )

    wb = Workbook()
    ws1 = wb.active
    ws1.title = TAB1_NAME
    _style_header_row(ws1, TAB1_HEADERS)

    csv_rows: list[list[str]] = [TAB1_HEADERS]
    for rank, row in enumerate(audited_rows, start=1):
        r_idx = rank + 1
        phone_display = row["phone_e164"] or row["phone_raw"]
        website_display = row["final_url"] or row["website_url"]
        wa_url = _whatsapp_test_url(row["phone_e164"])
        boutique_label = "Yes" if bool(row["high_value_boutique"]) else "No"
        findings_text = _parse_findings(row["findings_json"])
        gap = int(row["website_gap"]) if row["website_gap"] is not None else 0
        activity = (
            int(row["business_activity"]) if row["business_activity"] is not None else 0
        )
        pay = int(row["ability_to_pay"]) if row["ability_to_pay"] is not None else 0
        auto_score = int(row["auto_score"]) if row["auto_score"] is not None else 0

        values_and_opts: list[tuple[object, bool, bool, PatternFill | None]] = [
            (rank, False, False, None),
            (row["name"], False, False, None),
            (row["address"], False, False, None),
            (phone_display, False, False, None),
            (website_display, True, False, None),
            (row["maps_uri"], True, False, None),
            (row["instagram_url"], True, False, None),
            (row["linkedin_url"], True, False, None),
            (wa_url, True, False, None),
            (row["rating"], False, False, None),
            (int(row["user_rating_count"] or 0), False, False, None),
            (boutique_label, False, False, None),
            (row["cms"], False, False, None),
            (row["mobile_perf_score"], False, False, None),
            (row["mobile_seo_score"], False, False, None),
            (row["lcp_seconds"], False, False, None),
            (findings_text, False, True, None),
            (gap, False, False, None),
            (activity, False, False, None),
            (pay, False, False, None),
            (auto_score, False, False, None),
            (None, False, False, _INPUT_FILL),
            (None, False, False, _INPUT_FILL),
            (f"=SUM(U{r_idx}:W{r_idx})", False, False, None),
            (
                f'=IF(X{r_idx}>=8,"HIGH PRIORITY",IF(X{r_idx}>=6,"POTENTIAL","LOW"))',
                False,
                False,
                None,
            ),
            (None, False, False, None),
            (None, False, True, None),
            (None, False, True, None),
            ("Not Contacted", False, False, None),
            (int(row["id"]), False, False, None),
        ]

        for col_idx, (val, is_link, is_wrap, fill) in enumerate(
            values_and_opts, start=1
        ):
            if col_idx in (24, 25):
                # Our own formulas in columns X and Y.
                ws1.cell(row=r_idx, column=col_idx, value=val)
            else:
                _set_cell(
                    ws1,
                    r_idx,
                    col_idx,
                    val,
                    hyperlink=is_link,
                    wrap=is_wrap,
                    fill=fill,
                )

        csv_row_values = [
            val if col_idx not in (24, 25) else (auto_score if col_idx == 24 else _priority_tier(auto_score))
            for col_idx, (val, _, _, _) in enumerate(values_and_opts, start=1)
        ]
        csv_rows.append([_csv_escape(v) for v in csv_row_values])

    ws1.freeze_panes = "C2"
    max_row_1 = max(1, len(audited_rows) + 1)
    ws1.auto_filter.ref = f"A1:{get_column_letter(len(TAB1_HEADERS))}{max_row_1}"

    if audited_rows:
        score_dv = DataValidation(
            type="whole",
            operator="between",
            formula1="0",
            formula2="2",
            allow_blank=True,
            errorStyle="stop",
        )
        ws1.add_data_validation(score_dv)
        score_dv.add(f"V2:W{max_row_1}")

        status_dv = DataValidation(
            type="list",
            formula1='"Not Contacted,Contacted,Replied,Meeting,Won,Lost"',
            allow_blank=True,
        )
        ws1.add_data_validation(status_dv)
        status_dv.add(f"AC2:AC{max_row_1}")

    ws2 = wb.create_sheet(title=TAB2_NAME)
    _style_header_row(ws2, TAB2_HEADERS)
    for r_idx, row in enumerate(blocked_rows, start=2):
        values = [
            (row["name"], False),
            (row["phone_e164"] or row["phone_raw"], False),
            (row["final_url"] or row["website_url"], True),
            (row["maps_uri"], True),
            (row["http_status"], False),
            (row["audit_error"] or row["outcome"], False),
            (row["rating"], False),
            (int(row["user_rating_count"] or 0), False),
            ("Yes" if bool(row["high_value_boutique"]) else "No", False),
        ]
        for col_idx, (val, is_link) in enumerate(values, start=1):
            _set_cell(ws2, r_idx, col_idx, val, hyperlink=is_link)

    ws3 = wb.create_sheet(title=TAB3_NAME)
    _style_header_row(ws3, TAB3_HEADERS)
    for r_idx, row in enumerate(filtered_rows, start=2):
        values = [
            (row["name"], False),
            (row["phone_e164"] or row["phone_raw"], False),
            (row["website_url"], True),
            (row["address"], False),
            (int(row["user_rating_count"] or 0), False),
            (row["exclusion_reason"], False),
        ]
        for col_idx, (val, is_link) in enumerate(values, start=1):
            _set_cell(ws3, r_idx, col_idx, val, hyperlink=is_link)

    xlsx_path, csv_path = _next_export_paths(
        exports_dir, niche=niche, city=city, now=now
    )
    wb.save(xlsx_path)
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerows(csv_rows)

    return xlsx_path, csv_path
