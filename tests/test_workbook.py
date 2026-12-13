"""Phase 7 tests: Excel workbook layout, formulas, validations, escaping, and versioning."""

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openpyxl import load_workbook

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
    "C": "Address",
    "D": "Phone",
    "E": "Website",
    "F": "Google Maps",
    "G": "Instagram",
    "H": "LinkedIn",
    "I": "WhatsApp Test",
    "J": "Rating",
    "K": "Reviews",
    "L": "Boutique",
    "M": "CMS",
    "N": "Mobile Perf",
    "O": "Mobile SEO",
    "P": "LCP (s)",
    "Q": "Audit Findings",
    "R": "Website Gap",
    "S": "Business Activity",
    "T": "Ability to Pay",
    "U": "Auto Score (0-6)",
    "V": "Commercial Value (0-2)",
    "W": "Decision-Maker Access (0-2)",
    "X": "Final Score (0-10)",
    "Y": "Priority Tier",
    "Z": "Founder / Decision Maker",
    "AA": "Diagnosed Opportunity",
    "AB": "Custom Pitch Angle",
    "AC": "Outreach Status",
    "AD": "Lead ID",
}


def test_empty_batch_exports_cleanly(tmp_path: Path) -> None:
    conn = init_db(tmp_path / "prospector.sqlite3")
    try:
        xlsx_path, csv_path = export_batch(
            conn,
            niche="interior_design",
            city="hyderabad",
            exports_dir=tmp_path / "exports",
            now=datetime(2026, 12, 13, 12, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))),
        )
        assert xlsx_path.name == "shortlist_interior_design_hyderabad_2026-12-13.xlsx"
        assert csv_path.name == "shortlist_interior_design_hyderabad_2026-12-13.csv"

        wb = load_workbook(xlsx_path, data_only=False)
        assert wb.sheetnames == [
            "Actionable Shortlist",
            "Manual Check (WAF Blocked)",
            "Filtered & Chains",
        ]
        ws = wb["Actionable Shortlist"]
        assert ws.max_row == 1
        for col, title in HEADERS.items():
            assert ws[f"{col}1"].value == title
        assert len(ws.data_validations.dataValidation) == 0
    finally:
        conn.close()


def test_workbook_layout_formulas_hyperlinks_injection_and_versioning(tmp_path: Path) -> None:
    conn = init_db(tmp_path / "prospector.sqlite3")
    try:
        # 1. Audited row with formula-like name, valid mobile, http/https links
        id1, _ = upsert_lead(
            conn,
            LeadIn(
                source=Source.CSV,
                niche="interior_design",
                city="hyderabad",
                name='=HYPERLINK("http://x.test")',
                address="Jubilee Hills",
                phone_raw="9848000001",
                phone_e164="+919848000001",
                website_url="https://studio1.test",
                domain_key="studio1.test",
                maps_uri="https://maps.google.com/?cid=1",
                rating=4.8,
                user_rating_count=40,
            ),
        )
        save_audit(
            conn,
            id1,
            status=LeadStatus.AUDITED,
            high_value_boutique=True,
            probe=ProbeResult(
                outcome=Outcome.LIVE,
                http_status=200,
                final_url="https://studio1.test/",
                is_https=True,
                cms=CMS.WIX,
                signals=HtmlSignals(
                    instagram_url="https://instagram.com/s1",
                    linkedin_url="https://linkedin.com/company/s1",
                ),
            ),
            pagespeed=PageSpeedResult(mobile_perf_score=35, mobile_seo_score=85, lcp_seconds=4.2),
            score=Score(
                website_gap=2,
                business_activity=2,
                ability_to_pay=2,
                auto_score=6,
                findings=["Poor mobile performance (35)", "CMS: Wix"],
            ),
        )

        # 2. Landline phone should NOT produce WhatsApp Test link
        id2, _ = upsert_lead(
            conn,
            LeadIn(
                source=Source.CSV,
                niche="interior_design",
                city="hyderabad",
                name="Landline Studio",
                phone_e164="+914023351234",
                website_url="https://landline.test",
                domain_key="landline.test",
            ),
        )
        save_audit(
            conn,
            id2,
            status=LeadStatus.AUDITED,
            probe=ProbeResult(outcome=Outcome.LIVE, is_https=True, final_url="https://landline.test/"),
            score=Score(website_gap=1, business_activity=0, ability_to_pay=1, auto_score=2),
        )

        # 3. Blocked lead (Tab 2) and Filtered lead (Tab 3)
        id3, _ = upsert_lead(
            conn,
            LeadIn(
                source=Source.CSV,
                niche="interior_design",
                city="hyderabad",
                name="WAF Studio",
                website_url="https://waf.test",
                domain_key="waf.test",
            ),
        )
        save_audit(
            conn,
            id3,
            status=LeadStatus.BLOCKED,
            probe=ProbeResult(outcome=Outcome.BOT_BLOCKED, http_status=403, error="WAF blocked"),
        )
        id4, _ = upsert_lead(
            conn,
            LeadIn(
                source=Source.CSV,
                niche="interior_design",
                city="hyderabad",
                name="Justdial Lead",
                website_url="https://justdial.com/hyd",
            ),
        )
        save_audit(
            conn,
            id4,
            status=LeadStatus.FILTERED,
            exclusion_reason="BLOCKLIST_AGGREGATOR",
        )

        exports_dir = tmp_path / "exports"
        ts = datetime(2026, 12, 13, 18, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        xlsx1, csv1 = export_batch(
            conn, niche="interior_design", city="hyderabad", exports_dir=exports_dir, now=ts
        )
        xlsx2, csv2 = export_batch(
            conn, niche="interior_design", city="hyderabad", exports_dir=exports_dir, now=ts
        )
        assert xlsx2.name.endswith("_v2.xlsx")
        assert csv2.name.endswith("_v2.csv")
        assert xlsx1.exists() and csv1.exists()

        wb = load_workbook(xlsx1, data_only=False)
        ws1 = wb["Actionable Shortlist"]
        for col, header in HEADERS.items():
            assert ws1[f"{col}1"].value == header
        assert ws1.max_row == 3
        assert ws1.freeze_panes == "C2"

        # Formula-like name stays string
        assert ws1["B2"].value == '=HYPERLINK("http://x.test")'
        assert ws1["B2"].data_type == "s"

        # Formulas & validations
        for r in range(2, ws1.max_row + 1):
            assert ws1[f"X{r}"].value == f"=SUM(U{r}:W{r})"
            assert ws1[f"Y{r}"].value == (
                f'=IF(X{r}>=8,"HIGH PRIORITY",IF(X{r}>=6,"POTENTIAL","LOW"))'
            )
            assert isinstance(ws1[f"U{r}"].value, int)
            assert ws1[f"V{r}"].value is None and ws1[f"W{r}"].value is None

        whole_rules = [d for d in ws1.data_validations.dataValidation if d.type == "whole"]
        for cell in ("V2", "W2", "V3", "W3"):
            assert any(
                cell in d.sqref and d.formula1 == "0" and d.formula2 == "2"
                for d in whole_rules
            )
        list_rules = [d for d in ws1.data_validations.dataValidation if d.type == "list"]
        assert any("AC2" in d.sqref and "AC3" in d.sqref for d in list_rules)

        # Hyperlinks and WhatsApp Test
        assert ws1["E2"].hyperlink.target == "https://studio1.test/"
        assert ws1["I2"].value == "https://wa.me/919848000001"
        assert ws1["I2"].hyperlink.target == "https://wa.me/919848000001"
        assert ws1["I3"].value is None

        assert wb["Manual Check (WAF Blocked)"].max_row == 2
        assert wb["Filtered & Chains"].max_row == 2

        # CSV escaping & computed values
        with csv1.open("r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == 2
        assert rows[0]["Business Name"] == '\'=HYPERLINK("http://x.test")'
        assert rows[0]["Phone"] == "+919848000001"
        assert rows[0]["Final Score (0-10)"] == "6"
        assert rows[0]["Priority Tier"] == "POTENTIAL"
    finally:
        conn.close()
