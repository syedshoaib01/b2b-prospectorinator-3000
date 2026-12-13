"""QA Audit Step 4.5: Workbook assertions, hyperlinks, escaping, versioning, Tab 2/3, and empty batch."""

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openpyxl import Workbook, load_workbook

from prospector.db import init_db, save_audit, upsert_lead
from prospector.export import export_batch
from prospector.models import (
    CMS,
    HtmlSignals,
    LeadIn,
    LeadStatus,
    Outcome,
    PageSpeedResult,
    ProbeResult,
    Score,
    Source,
)

HEADERS = {
    "A": "Rank",
    "B": "Business Name",
    "U": "Auto Score (0-6)",
    "V": "Commercial Value (0-2)",
    "W": "Decision-Maker Access (0-2)",
    "X": "Final Score (0-10)",
    "Y": "Priority Tier",
    "AC": "Outreach Status",
    "AD": "Lead ID",
}

TAB2_HEADERS = {
    "A": "Business Name",
    "B": "Phone",
    "C": "Website",
    "D": "Google Maps",
    "E": "HTTP Status",
    "F": "Reason",
    "G": "Rating",
    "H": "Reviews",
    "I": "Boutique",
}

TAB3_HEADERS = {
    "A": "Business Name",
    "B": "Phone",
    "C": "Website",
    "D": "Address",
    "E": "Reviews",
    "F": "Exclusion Reason",
}


def assert_workbook(path: Path) -> Workbook:
    """Exact Step 4.5 workbook contract check from .agents/workflows/qa-audit.md."""
    wb = load_workbook(path, data_only=False)
    assert wb.sheetnames == [
        "Actionable Shortlist",
        "Manual Check (WAF Blocked)",
        "Filtered & Chains",
    ]
    ws = wb["Actionable Shortlist"]
    for col, header in HEADERS.items():
        assert ws[f"{col}1"].value == header
    assert ws.max_row == 11
    for r in range(2, ws.max_row + 1):
        assert ws[f"X{r}"].value == f"=SUM(U{r}:W{r})"
        assert ws[f"Y{r}"].value == (
            f'=IF(X{r}>=8,"HIGH PRIORITY",IF(X{r}>=6,"POTENTIAL","LOW"))'
        )
        assert isinstance(ws[f"U{r}"].value, int)
        assert ws[f"V{r}"].value is None and ws[f"W{r}"].value is None
    rules = [d for d in ws.data_validations.dataValidation if d.type == "whole"]
    for cell in ("V2", "W2", "V11", "W11"):
        assert any(
            cell in d.sqref and d.formula1 == "0" and d.formula2 == "2"
            for d in rules
        )
    assert ws.freeze_panes == "C2"
    return wb


def test_qa_workbook_hyperlinks_escaping_tab2_tab3_versioning_and_empty(
    tmp_path: Path,
) -> None:
    conn = init_db(tmp_path / "prospector.sqlite3")
    ts = datetime(2026, 12, 13, 18, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    try:
        # Empty batch exports cleanly
        empty_xlsx, empty_csv = export_batch(
            conn,
            niche="interior_design",
            city="hyderabad",
            exports_dir=tmp_path / "empty_exports",
            now=ts,
        )
        assert empty_xlsx.exists() and empty_csv.exists()
        empty_wb = load_workbook(empty_xlsx, data_only=False)
        assert empty_wb.sheetnames == [
            "Actionable Shortlist",
            "Manual Check (WAF Blocked)",
            "Filtered & Chains",
        ]
        assert empty_wb["Actionable Shortlist"].max_row == 1
        assert len(empty_wb["Actionable Shortlist"].data_validations.dataValidation) == 0

        # Populate 10 audited leads (to verify Step 4.5 assert_workbook with 10 rows),
        # 1 WAF blocked lead (Tab 2), and 2 filtered leads (Tab 3).
        for idx in range(1, 11):
            is_first = idx == 1
            lid, _ = upsert_lead(
                conn,
                LeadIn(
                    source=Source.CSV,
                    niche="interior_design",
                    city="hyderabad",
                    name='=HYPERLINK("http://x.test")' if is_first else f"Studio {idx}",
                    address="Jubilee Hills",
                    phone_e164=f"+9198480000{idx:02d}",
                    website_url=f"https://studio{idx}.test",
                    domain_key=f"studio{idx}.test",
                    maps_uri=f"https://maps.google.com/?cid={idx}",
                    rating=4.5,
                    user_rating_count=30,
                ),
            )
            save_audit(
                conn,
                lid,
                status=LeadStatus.AUDITED,
                high_value_boutique=True,
                probe=ProbeResult(
                    outcome=Outcome.LIVE,
                    http_status=200,
                    final_url=f"https://studio{idx}.test/",
                    is_https=True,
                    cms=CMS.CUSTOM,
                    signals=HtmlSignals(
                        instagram_url=f"https://instagram.com/studio{idx}",
                        linkedin_url=f"https://linkedin.com/company/studio{idx}",
                    ),
                ),
                pagespeed=PageSpeedResult(
                    mobile_perf_score=80, mobile_seo_score=90, lcp_seconds=2.0
                ),
                score=Score(
                    website_gap=2 if is_first else 0,
                    business_activity=2,
                    ability_to_pay=2,
                    auto_score=6 if is_first else 4,
                ),
            )

        blocked_id, _ = upsert_lead(
            conn,
            LeadIn(
                source=Source.CSV,
                niche="interior_design",
                city="hyderabad",
                name="Blocked Studio",
                phone_e164="+919848000090",
                website_url="https://blocked.test",
                domain_key="blocked.test",
                maps_uri="https://maps.google.com/?cid=90",
                rating=4.5,
                user_rating_count=40,
            ),
        )
        save_audit(
            conn,
            blocked_id,
            status=LeadStatus.BLOCKED,
            high_value_boutique=True,
            probe=ProbeResult(
                outcome=Outcome.BOT_BLOCKED,
                http_status=403,
                error="WAF blocked (HTTP 403)",
            ),
        )

        f1_id, _ = upsert_lead(
            conn,
            LeadIn(
                source=Source.CSV,
                niche="interior_design",
                city="hyderabad",
                name="Agg Studio",
                phone_e164="+919848000091",
                website_url="https://www.justdial.com/hyd/agg",
                address="Ameerpet",
                user_rating_count=50,
            ),
        )
        save_audit(
            conn,
            f1_id,
            status=LeadStatus.FILTERED,
            exclusion_reason="BLOCKLIST_AGGREGATOR",
        )

        f2_id, _ = upsert_lead(
            conn,
            LeadIn(
                source=Source.CSV,
                niche="interior_design",
                city="hyderabad",
                name="Chain Studio",
                phone_e164="+919848000092",
                website_url="https://chain.test",
                domain_key="chain.test",
                address="Begumpet",
                user_rating_count=1200,
            ),
        )
        save_audit(
            conn,
            f2_id,
            status=LeadStatus.FILTERED,
            exclusion_reason="ENTERPRISE_CHAIN",
        )

        exports_dir = tmp_path / "exports"
        xlsx1, csv1 = export_batch(
            conn, niche="interior_design", city="hyderabad", exports_dir=exports_dir, now=ts
        )
        xlsx2, csv2 = export_batch(
            conn, niche="interior_design", city="hyderabad", exports_dir=exports_dir, now=ts
        )
        assert xlsx2.name.endswith("_v2.xlsx")
        assert csv2.name.endswith("_v2.csv")
        assert xlsx1.exists() and csv1.exists()

        wb = assert_workbook(xlsx1)
        ws1 = wb["Actionable Shortlist"]

        # Formula injection stays string in Excel and is escaped in CSV
        assert ws1["B2"].value == '=HYPERLINK("http://x.test")'
        assert ws1["B2"].data_type == "s"

        # Hyperlinks for Website, Google Maps, Instagram, LinkedIn, WhatsApp Test
        assert ws1["E2"].hyperlink.target == "https://studio1.test/"
        assert ws1["F2"].hyperlink.target == "https://maps.google.com/?cid=1"
        assert ws1["G2"].hyperlink.target == "https://instagram.com/studio1"
        assert ws1["H2"].hyperlink.target == "https://linkedin.com/company/studio1"
        assert ws1["I2"].hyperlink.target == "https://wa.me/919848000001"

        # Tab 2 headers and row verification
        ws2 = wb["Manual Check (WAF Blocked)"]
        for col, header in TAB2_HEADERS.items():
            assert ws2[f"{col}1"].value == header
        assert ws2.max_row == 2
        assert ws2["A2"].value == "Blocked Studio"
        assert ws2["B2"].value == "+919848000090"
        assert ws2["C2"].value == "https://blocked.test"
        assert ws2["C2"].hyperlink.target == "https://blocked.test"
        assert ws2["D2"].hyperlink.target == "https://maps.google.com/?cid=90"
        assert ws2["E2"].value == 403
        assert ws2["F2"].value == "WAF blocked (HTTP 403)"
        assert ws2["G2"].value == 4.5
        assert ws2["H2"].value == 40
        assert ws2["I2"].value == "Yes"

        # Tab 3 headers and row verification
        ws3 = wb["Filtered & Chains"]
        for col, header in TAB3_HEADERS.items():
            assert ws3[f"{col}1"].value == header
        assert ws3.max_row == 3
        tab3_by_name = {
            ws3[f"A{r}"].value: (
                ws3[f"B{r}"].value,
                ws3[f"C{r}"].value,
                ws3[f"D{r}"].value,
                ws3[f"E{r}"].value,
                ws3[f"F{r}"].value,
            )
            for r in range(2, 4)
        }
        assert tab3_by_name == {
            "Agg Studio": (
                "+919848000091",
                "https://www.justdial.com/hyd/agg",
                "Ameerpet",
                50,
                "BLOCKLIST_AGGREGATOR",
            ),
            "Chain Studio": (
                "+919848000092",
                "https://chain.test",
                "Begumpet",
                1200,
                "ENTERPRISE_CHAIN",
            ),
        }

        with csv1.open("r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        assert rows[0]["Business Name"] == '\'=HYPERLINK("http://x.test")'
    finally:
        conn.close()
