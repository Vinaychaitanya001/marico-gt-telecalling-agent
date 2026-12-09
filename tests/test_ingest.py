"""Ingestion: exact counts, data facts from the audit, schema guarantees, idempotent rebuild."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import openpyxl
import pytest

from helpers import DNC_IDS
from marico_agent.config import AS_OF_DATE, PROJECT_ROOT
from marico_agent.db.ingest import SHEETS, AuditReport, build_database
from marico_agent.db.repository import Repository
from marico_agent.domain.errors import IngestError

XLSX = PROJECT_ROOT / "Marico_Synthetic_Data.xlsx"

EXPECTED_ROWS = {
    "Retailer_Master": 100,
    "Product_Master": 20,
    "Purchase_History": 1000,
    "Distributor_Inventory": 200,
    "Retailer_Preferences": 100,
    "Call_Scenarios": 19,
}


def test_row_counts_in_report_and_database(audit: AuditReport, repo: Repository) -> None:
    assert audit.row_counts == EXPECTED_ROWS
    for sheet, n in EXPECTED_ROWS.items():
        assert repo.count(SHEETS[sheet].table) == n


def test_sqlite_columns_mirror_excel_headers(repo: Repository) -> None:
    for spec in SHEETS.values():
        columns = [r["name"] for r in repo.conn.execute(f"PRAGMA table_info({spec.table})")]
        assert columns == [c.lower() for c in spec.columns]


def test_do_not_call_retailers(audit: AuditReport, repo: Repository) -> None:
    assert audit.dnc_retailer_ids == DNC_IDS
    rows = repo.conn.execute(
        "SELECT retailer_id FROM retailer_preferences WHERE do_not_call_flag = 'Yes' "
        "ORDER BY retailer_id"
    )
    assert [r[0] for r in rows] == DNC_IDS


def test_inventory_status_counts(audit: AuditReport) -> None:
    assert audit.stock_status_counts == {"Available": 141, "Low stock": 43, "Out of stock": 16}
    assert audit.zero_unit_rows == 16
    assert audit.stock_status_unit_ranges == {
        "Available": [16, 180],
        "Low stock": [1, 15],
        "Out of stock": [0, 0],
    }
    assert audit.distributor_count == 10 and audit.skus_per_distributor == [20]


def test_scenarios(audit: AuditReport) -> None:
    assert audit.scenario_ids == [f"CS{n:02d}" for n in range(1, 20)]


def test_readme_discrepancies_detected(audit: AuditReport) -> None:
    assert audit.readme_claims["Distributor_Inventory"] == 100
    assert audit.readme_claims["Call_Scenarios"] == 20
    assert len(audit.discrepancies) == 2


def test_as_of_date_matches_every_history_row(audit: AuditReport) -> None:
    assert audit.implied_as_of_dates == {AS_OF_DATE.isoformat(): 1000}
    assert audit.warnings == []


def test_data_facts(audit: AuditReport) -> None:
    assert audit.billing_to_mrp_ratios == [0.8]
    assert audit.moq_values == [1]
    assert audit.pack_conversion_columns == []
    assert audit.history_rows_per_retailer == [10]
    assert len(audit.duplicate_retailer_names) == 20
    assert audit.duplicate_retailer_names["Sharma Kirana Store"] == ["R068", "R097"]
    assert audit.history_skus_out_of_stock_at_mapped_distributor == 80
    assert audit.history_rows_avg_monthly_above_stock == 188


def test_cross_sell_label_checks(audit: AuditReport) -> None:
    checks = audit.cross_sell_label_checks
    gold = checks["Saffola Gold replenishment"]
    assert (gold.retailers, gold.consistent, gold.inconsistent) == (22, 18, 4)
    trade_up = checks["Parachute 200 ml to 500 ml trade-up"]
    assert (trade_up.retailers, trade_up.consistent, trade_up.inconsistent) == (23, 12, 11)
    oats = checks["Saffola Oats cross-sell"]
    assert oats.retailers == oats.already_buys_family == 13


def test_tts_fallbacks(audit: AuditReport) -> None:
    assert audit.tts_fallbacks == {
        rid: "Assamese -> Hindi" for rid in ["R020", "R040", "R060", "R080", "R100"]
    }


def test_stock_status_must_match_units(repo: Repository) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        repo.conn.execute(
            "UPDATE distributor_inventory SET available_stock_units = 5 "
            "WHERE distributor_id = 'D001' AND sku_id = 'P001'"
        )


def test_rebuild_is_idempotent_and_resets_demo_state(tmp_path: Path) -> None:
    db = tmp_path / "marico.db"
    build_database(XLSX, db)
    repo = Repository.open(db)
    with repo.transaction():
        repo.decrement_stock("D001", "P001", 130)
    repo.audit("TEST_EVENT")
    assert repo.get_stock("D001", "P001").available_stock_units == 4
    repo.close()

    build_database(XLSX, db)
    repo = Repository.open(db)
    assert repo.get_stock("D001", "P001").available_stock_units == 134
    assert repo.get_stock("D001", "P001").stock_status == "Available"
    assert repo.count("audit_log") == 0
    repo.close()
    assert not (tmp_path / "marico.db.tmp").exists()


def _mutated_workbook(tmp_path: Path, sheet: str, cell: str, value: object) -> Path:
    workbook = openpyxl.load_workbook(XLSX)
    workbook[sheet][cell] = value
    path = tmp_path / "bad.xlsx"
    workbook.save(path)
    return path


def test_rejects_renamed_column(tmp_path: Path) -> None:
    bad = _mutated_workbook(tmp_path, "Product_Master", "G1", "Billing_Price")
    with pytest.raises(IngestError, match="Product_Master: expected columns"):
        build_database(bad, tmp_path / "x.db")
    assert not (tmp_path / "x.db").exists()


def test_rejects_invalid_flag_value(tmp_path: Path) -> None:
    bad = _mutated_workbook(tmp_path, "Retailer_Preferences", "H2", "Maybe")
    with pytest.raises(IngestError, match="Retailer_Preferences row 2: do_not_call_flag"):
        build_database(bad, tmp_path / "x.db")


def test_rejects_status_that_contradicts_units(tmp_path: Path) -> None:
    bad = _mutated_workbook(tmp_path, "Distributor_Inventory", "C2", 0)  # D001/P001 'Available'
    with pytest.raises(IngestError, match="does not match 0 units"):
        build_database(bad, tmp_path / "x.db")


def test_rejects_history_for_unknown_retailer(tmp_path: Path) -> None:
    bad = _mutated_workbook(tmp_path, "Purchase_History", "B2", "R999")
    with pytest.raises(IngestError, match="unknown Retailer_ID R999"):
        build_database(bad, tmp_path / "x.db")
