"""QA Audit Step 4.1: End-to-end --source csv run and Tab 1/2/3 verification."""

from pathlib import Path

import pytest
import respx
from typer.testing import CliRunner

from prospector.cli import app
from prospector.db import init_db
from tests.conftest import QAWorkspace, qa_test_resolver
from tests.test_qa_workbook import assert_workbook

EXPECTED_TAB1 = [
    ("Teak and Tile", 2, 2, 2, 6, "Yes"),
    ("Home Canvas", 2, 2, 2, 6, "No"),
    ("Vista Villa Interiors", 1, 2, 2, 5, "Yes"),
    ("Nest Studio Atelier", 0, 2, 2, 4, "Yes"),
    ("Studio Marigold", 2, 2, 0, 4, "Yes"),
    ("Courtyard Concepts", 2, 0, 2, 4, "Yes"),
    ("Rao Design House", 0, 2, 2, 4, "No"),
    ("Dream Spaces", 2, 1, 1, 4, "No"),
    ("Sai Interiors", 2, 1, 0, 3, "No"),
    ("Linea Works", 1, 1, 1, 3, "No"),
]


def test_qa_e2e_csv_pipeline(
    qa_workspace: QAWorkspace,
    qa_mock_network,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(qa_workspace.root)
    monkeypatch.delenv("GOOGLE_PLACES_API_KEY", raising=False)
    monkeypatch.setenv("PAGESPEED_API_KEY", "QA-SENTINEL-PSI-KEY")
    monkeypatch.setattr("prospector.audit.probe.default_resolver", qa_test_resolver)

    runner = CliRunner()
    with respx.mock(assert_all_called=True) as mock:
        qa_mock_network(mock)
        result = runner.invoke(
            app,
            ["--niche", "interior_design", "--city", "hyderabad", "--source", "csv"],
        )

    assert result.exit_code == 0, result.output
    assert "ingested=13 duplicates=2 audited=10 blocked=1 filtered=2 errors=0" in result.output

    conn = init_db(qa_workspace.data_dir / "db" / "prospector.sqlite3")
    try:
        total = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
        statuses = {
            row["status"]: row["cnt"]
            for row in conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM leads GROUP BY status"
            ).fetchall()
        }
    finally:
        conn.close()

    assert total == 13
    assert statuses == {"AUDITED": 10, "BLOCKED": 1, "FILTERED": 2}

    xlsx_files = sorted((qa_workspace.data_dir / "exports").glob("*.xlsx"))
    assert len(xlsx_files) == 1
    xlsx_path: Path = xlsx_files[0]

    wb = assert_workbook(xlsx_path)

    ws1 = wb["Actionable Shortlist"]
    actual_tab1 = [
        (
            ws1[f"B{r}"].value,
            ws1[f"R{r}"].value,
            ws1[f"S{r}"].value,
            ws1[f"T{r}"].value,
            ws1[f"U{r}"].value,
            ws1[f"L{r}"].value,
        )
        for r in range(2, ws1.max_row + 1)
    ]
    assert actual_tab1 == EXPECTED_TAB1

    ws2 = wb["Manual Check (WAF Blocked)"]
    assert ws2.max_row == 2
    assert ws2["A2"].value == "Urban Shield Designs"

    ws3 = wb["Filtered & Chains"]
    assert ws3.max_row == 3
    tab3_rows = {ws3[f"A{r}"].value: ws3[f"F{r}"].value for r in range(2, 4)}
    assert tab3_rows == {
        "Listing Page Interiors": "BLOCKLIST_AGGREGATOR",
        "Mega Modular Experience Centre": "ENTERPRISE_CHAIN",
    }
