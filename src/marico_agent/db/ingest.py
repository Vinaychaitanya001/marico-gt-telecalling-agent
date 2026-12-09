"""Workbook -> validated rows -> SQLite, plus the data audit report.

The build is atomic: it writes `<db>.tmp` and renames it over the target, so re-running
always yields a clean copy of the Excel snapshot (operational tables empty, stock reset).
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import openpyxl
from pydantic import BaseModel, ValidationError

from marico_agent.config import AS_OF_DATE, TTS_FALLBACK_LANGUAGE, TTS_SUPPORTED_LANGUAGES
from marico_agent.db.repository import SCHEMA_PATH
from marico_agent.domain.errors import IngestError
from marico_agent.domain.models import (
    InventoryRow,
    PreferenceRow,
    ProductRow,
    PurchaseRow,
    RetailerRow,
    ScenarioRow,
)
from marico_agent.domain.quantity import parse_pack_size
from marico_agent.engine.cross_sell import assess_label

SCHEMA_VERSION = "1"


@dataclass(frozen=True)
class SheetSpec:
    table: str
    model: type[BaseModel]
    columns: tuple[str, ...]


SHEETS: dict[str, SheetSpec] = {
    "Retailer_Master": SheetSpec(
        "retailers",
        RetailerRow,
        (
            "Retailer_ID", "Retailer_Name", "City", "State", "Preferred_Language",
            "Outlet_Type", "Retailer_Segment", "Distributor_ID", "Synthetic_Contact_ID",
            "Estimated_Monthly_Sales_INR",
        ),
    ),
    "Product_Master": SheetSpec(
        "products",
        ProductRow,
        (
            "SKU_ID", "Brand", "Product_Name", "Pack_Size", "Category", "MRP_INR",
            "Distributor_Billing_Price_INR", "Selling_Unit", "MOQ_Units",
        ),
    ),
    "Purchase_History": SheetSpec(
        "purchase_history",
        PurchaseRow,
        (
            "Transaction_ID", "Retailer_ID", "SKU_ID", "Order_Date",
            "Last_Order_Quantity_Units", "Previous_Order_Quantity_Units",
            "Average_Monthly_Quantity_Units", "Days_Since_Last_Order",
        ),
    ),
    "Distributor_Inventory": SheetSpec(
        "distributor_inventory",
        InventoryRow,
        ("Distributor_ID", "SKU_ID", "Available_Stock_Units", "Stock_Status", "Last_Updated"),
    ),
    "Retailer_Preferences": SheetSpec(
        "retailer_preferences",
        PreferenceRow,
        (
            "Retailer_ID", "Preferred_Calling_Window", "Preferred_Language",
            "Preferred_Brands", "Purchase_Frequency_Days", "Typical_Order_Value_INR",
            "Cross_Sell_Opportunity", "Do_Not_Call_Flag",
        ),
    ),
    "Call_Scenarios": SheetSpec(
        "call_scenarios",
        ScenarioRow,
        (
            "Scenario_ID", "Scenario_Name", "Retailer_Statement_or_Setup",
            "Expected_Agent_Behaviour", "Pass_Criteria",
        ),
    ),
}  # fmt: skip

#: How the README's "Records" line names each sheet's row count.
README_CLAIMS = {
    "Retailer_Master": r"([\d,]+)\s+retailers",
    "Product_Master": r"([\d,]+)\s+SKUs",
    "Purchase_History": r"([\d,]+)\s+purchase-history rows",
    "Distributor_Inventory": r"([\d,]+)\s+distributor-SKU inventory rows",
    "Retailer_Preferences": r"([\d,]+)\s+preference rows",
    "Call_Scenarios": r"([\d,]+)\s+test scenarios",
}


@dataclass
class Dataset:
    retailers: list[RetailerRow] = field(default_factory=list)
    products: list[ProductRow] = field(default_factory=list)
    history: list[PurchaseRow] = field(default_factory=list)
    inventory: list[InventoryRow] = field(default_factory=list)
    preferences: list[PreferenceRow] = field(default_factory=list)
    scenarios: list[ScenarioRow] = field(default_factory=list)
    readme: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def rows_for(self, sheet: str) -> list[BaseModel]:
        return {
            "Retailer_Master": self.retailers,
            "Product_Master": self.products,
            "Purchase_History": self.history,
            "Distributor_Inventory": self.inventory,
            "Retailer_Preferences": self.preferences,
            "Call_Scenarios": self.scenarios,
        }[sheet]


# ----------------------------------------------------------------------------- reading


def _cell(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.date()
    return value


def load_dataset(xlsx_path: Path) -> Dataset:
    """Read and validate every sheet; raise IngestError listing every problem found."""
    workbook = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    problems: list[str] = []
    data = Dataset()
    try:
        missing = [name for name in SHEETS if name not in workbook.sheetnames]
        problems += [f"Missing sheet {name!r}" for name in missing]

        if "README" in workbook.sheetnames:
            for row in workbook["README"].iter_rows(values_only=True):
                if row and row[0] and len(row) > 1 and row[1] is not None:
                    data.readme[str(row[0]).strip()] = str(row[1]).strip()

        for sheet, spec in SHEETS.items():
            if sheet in missing:
                continue
            rows = workbook[sheet].iter_rows(values_only=True)
            header = tuple(str(c).strip() if c is not None else "" for c in next(rows, ()))
            header = header[: len(spec.columns)] if len(header) > len(spec.columns) else header
            if header != spec.columns:
                problems.append(
                    f"{sheet}: expected columns {list(spec.columns)}, found {list(header)}"
                )
                continue
            target = data.rows_for(sheet)
            for excel_row, values in enumerate(rows, start=2):
                values = values[: len(spec.columns)]
                if all(v is None or (isinstance(v, str) and not v.strip()) for v in values):
                    continue
                record = {
                    col.lower(): _cell(v) for col, v in zip(spec.columns, values, strict=True)
                }
                try:
                    target.append(spec.model.model_validate(record))
                except ValidationError as exc:
                    for err in exc.errors(include_url=False):
                        loc = ".".join(str(part) for part in err["loc"]) or "row"
                        problems.append(f"{sheet} row {excel_row}: {loc}: {err['msg']}")
    finally:
        workbook.close()

    if not problems:
        problems += _cross_checks(data)
    if problems:
        raise IngestError(problems)
    return data


def _duplicates(keys: list[Any]) -> list[Any]:
    return sorted(k for k, n in Counter(keys).items() if n > 1)


def _cross_checks(data: Dataset) -> list[str]:
    problems: list[str] = []
    retailer_ids = {r.retailer_id for r in data.retailers}
    sku_ids = {p.sku_id for p in data.products}

    for label, keys in {
        "Retailer_ID in Retailer_Master": [r.retailer_id for r in data.retailers],
        "Synthetic_Contact_ID": [r.synthetic_contact_id for r in data.retailers],
        "SKU_ID in Product_Master": [p.sku_id for p in data.products],
        "Transaction_ID": [h.transaction_id for h in data.history],
        "(Retailer_ID, SKU_ID) in Purchase_History": [
            (h.retailer_id, h.sku_id) for h in data.history
        ],
        "(Distributor_ID, SKU_ID) in Distributor_Inventory": [
            (i.distributor_id, i.sku_id) for i in data.inventory
        ],
        "Retailer_ID in Retailer_Preferences": [p.retailer_id for p in data.preferences],
        "Scenario_ID": [s.scenario_id for s in data.scenarios],
    }.items():
        dups = _duplicates(keys)
        if dups:
            problems.append(f"Duplicate {label}: {dups[:5]}")

    problems += [
        f"Purchase_History {h.transaction_id}: unknown {what} {value}"
        for h in data.history
        for what, value, known in (
            ("Retailer_ID", h.retailer_id, retailer_ids),
            ("SKU_ID", h.sku_id, sku_ids),
        )
        if value not in known
    ]
    problems += [
        f"Distributor_Inventory: unknown SKU_ID {i.sku_id}"
        for i in data.inventory
        if i.sku_id not in sku_ids
    ]

    pref_ids = {p.retailer_id for p in data.preferences}
    problems += [
        f"Retailer {rid} has no Retailer_Preferences row" for rid in sorted(retailer_ids - pref_ids)
    ]
    problems += [
        f"Retailer_Preferences row for unknown retailer {rid}"
        for rid in sorted(pref_ids - retailer_ids)
    ]

    stocked = {(i.distributor_id, i.sku_id) for i in data.inventory}
    for distributor in sorted({r.distributor_id for r in data.retailers}):
        missing = sorted(s for s in sku_ids if (distributor, s) not in stocked)
        if missing:
            problems.append(f"Distributor {distributor} has no inventory row for {missing}")

    for p in data.products:
        try:
            parse_pack_size(p.pack_size)
        except ValueError:
            problems.append(f"Product {p.sku_id}: unparseable Pack_Size {p.pack_size!r}")

    master_lang = {r.retailer_id: r.preferred_language for r in data.retailers}
    data.warnings += [
        f"{p.retailer_id}: Preferred_Language differs (master {master_lang[p.retailer_id]!r}, "
        f"preferences {p.preferred_language!r}); using Retailer_Master"
        for p in data.preferences
        if p.retailer_id in master_lang and master_lang[p.retailer_id] != p.preferred_language
    ]
    return problems


# ----------------------------------------------------------------------------- writing


def _write_database(data: Dataset, db_path: Path, meta: dict[str, str]) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_name(db_path.name + ".tmp")
    tmp_path.unlink(missing_ok=True)

    conn = sqlite3.connect(tmp_path)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            for sheet, spec in SHEETS.items():
                columns = list(spec.model.model_fields)
                sql = (
                    f"INSERT INTO {spec.table} ({', '.join(columns)}) "
                    f"VALUES ({', '.join('?' for _ in columns)})"
                )
                conn.executemany(
                    sql,
                    [
                        tuple(row.model_dump(mode="json")[c] for c in columns)
                        for row in data.rows_for(sheet)
                    ],
                )
            conn.executemany("INSERT INTO dataset_meta (key, value) VALUES (?, ?)", meta.items())
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise IngestError([f"Foreign key violation: {tuple(v)}" for v in violations])
    finally:
        conn.close()

    for suffix in ("-wal", "-shm", "-journal"):
        Path(str(db_path) + suffix).unlink(missing_ok=True)
    os.replace(tmp_path, db_path)


def build_database(xlsx_path: Path, db_path: Path, *, as_of_date: date = AS_OF_DATE) -> AuditReport:
    """Validate the workbook, (re)build the database from scratch and return the audit."""
    data = load_dataset(xlsx_path)
    sha256 = hashlib.sha256(xlsx_path.read_bytes()).hexdigest()
    _write_database(
        data,
        db_path,
        {
            "schema_version": SCHEMA_VERSION,
            "source_file": xlsx_path.name,
            "source_sha256": sha256,
            "as_of_date": as_of_date.isoformat(),
            "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        },
    )
    return audit_dataset(data, source_path=xlsx_path, source_sha256=sha256, db_path=db_path,
                         as_of_date=as_of_date)  # fmt: skip


# ----------------------------------------------------------------------------- audit


class LabelCheck(BaseModel):
    retailers: int
    consistent: int
    inconsistent: int
    already_buys_family: int


class AuditReport(BaseModel):
    source_file: str
    source_sha256: str
    db_path: str
    as_of_date: date
    row_counts: dict[str, int]
    readme_claims: dict[str, int]
    discrepancies: list[str]
    dnc_retailer_ids: list[str]
    stock_status_counts: dict[str, int]
    zero_unit_rows: int
    stock_status_unit_ranges: dict[str, list[int]]
    distributor_count: int
    skus_per_distributor: list[int]
    scenario_ids: list[str]
    implied_as_of_dates: dict[str, int]
    history_rows_per_retailer: list[int]
    duplicate_retailer_names: dict[str, list[str]]
    cross_sell_label_checks: dict[str, LabelCheck]
    billing_to_mrp_ratios: list[float]
    moq_values: list[int]
    pack_conversion_columns: list[str]
    language_counts: dict[str, int]
    tts_fallbacks: dict[str, str]
    history_skus_out_of_stock_at_mapped_distributor: int
    history_rows_avg_monthly_above_stock: int
    warnings: list[str]


def audit_dataset(
    data: Dataset,
    *,
    source_path: Path,
    source_sha256: str,
    db_path: Path,
    as_of_date: date = AS_OF_DATE,
) -> AuditReport:
    counts = {sheet: len(data.rows_for(sheet)) for sheet in SHEETS}

    claims: dict[str, int] = {}
    records_line = data.readme.get("Records", "")
    for sheet, pattern in README_CLAIMS.items():
        match = re.search(pattern, records_line)
        if match:
            claims[sheet] = int(match.group(1).replace(",", ""))
    discrepancies = [
        f"README claims {claims[s]} rows in {s}; the workbook has {counts[s]}."
        for s in SHEETS
        if s in claims and claims[s] != counts[s]
    ]

    products = {p.sku_id: p for p in data.products}
    retailers = {r.retailer_id: r for r in data.retailers}
    stock = {(i.distributor_id, i.sku_id): i.available_stock_units for i in data.inventory}
    history_skus: dict[str, set[str]] = defaultdict(set)
    for h in data.history:
        history_skus[h.retailer_id].add(h.sku_id)

    status_counts = Counter(i.stock_status for i in data.inventory)
    ranges: dict[str, list[int]] = {}
    for status in ("Available", "Low stock", "Out of stock"):
        units = [i.available_stock_units for i in data.inventory if i.stock_status == status]
        if units:
            ranges[status] = [min(units), max(units)]

    implied = Counter(
        (h.order_date + timedelta(days=h.days_since_last_order)).isoformat() for h in data.history
    )
    warnings = list(data.warnings)
    if set(implied) != {as_of_date.isoformat()}:
        warnings.append(
            f"Implied as-of date(s) {sorted(implied)} differ from AS_OF_DATE {as_of_date}."
        )

    names: dict[str, list[str]] = defaultdict(list)
    for r in data.retailers:
        names[r.retailer_name].append(r.retailer_id)

    label_checks: dict[str, LabelCheck] = {}
    tallies: dict[str, Counter[str]] = defaultdict(Counter)
    for pref in data.preferences:
        result = assess_label(pref.cross_sell_opportunity, history_skus[pref.retailer_id], products)
        tally = tallies[pref.cross_sell_opportunity]
        tally["retailers"] += 1
        tally["consistent"] += result.status == "CONSISTENT"
        tally["inconsistent"] += result.status in {"INCONSISTENT", "UNKNOWN_LABEL"}
        tally["already_buys_family"] += result.already_buys_family
    for label in sorted(tallies):
        t = tallies[label]
        label_checks[label] = LabelCheck(
            retailers=t["retailers"],
            consistent=t["consistent"],
            inconsistent=t["inconsistent"],
            already_buys_family=t["already_buys_family"],
        )

    conversion_words = ("box", "case", "carton", "conversion", "per_pack", "units_per")
    conversion_columns = [
        col
        for spec in SHEETS.values()
        for col in spec.columns
        if any(word in col.lower() for word in conversion_words)
    ]

    oos_pairs = sum(
        1 for h in data.history if stock[(retailers[h.retailer_id].distributor_id, h.sku_id)] == 0
    )
    above_stock = sum(
        1
        for h in data.history
        if h.average_monthly_quantity_units
        > stock[(retailers[h.retailer_id].distributor_id, h.sku_id)]
    )

    return AuditReport(
        source_file=source_path.name,
        source_sha256=source_sha256,
        db_path=str(db_path),
        as_of_date=as_of_date,
        row_counts=counts,
        readme_claims=claims,
        discrepancies=discrepancies,
        dnc_retailer_ids=sorted(p.retailer_id for p in data.preferences if p.is_do_not_call),
        stock_status_counts={s: status_counts.get(s, 0) for s in ranges},
        zero_unit_rows=sum(1 for i in data.inventory if i.available_stock_units == 0),
        stock_status_unit_ranges=ranges,
        distributor_count=len({i.distributor_id for i in data.inventory}),
        skus_per_distributor=sorted(
            set(Counter(i.distributor_id for i in data.inventory).values())
        ),
        scenario_ids=[s.scenario_id for s in data.scenarios],
        implied_as_of_dates=dict(implied),
        history_rows_per_retailer=sorted(
            set(Counter(h.retailer_id for h in data.history).values())
        ),
        duplicate_retailer_names={n: ids for n, ids in sorted(names.items()) if len(ids) > 1},
        cross_sell_label_checks=label_checks,
        billing_to_mrp_ratios=sorted(
            {round(p.distributor_billing_price_inr / p.mrp_inr, 4) for p in data.products}
        ),
        moq_values=sorted({p.moq_units for p in data.products}),
        pack_conversion_columns=conversion_columns,
        language_counts=dict(Counter(r.preferred_language for r in data.retailers).most_common()),
        tts_fallbacks={
            r.retailer_id: f"{r.preferred_language} -> {TTS_FALLBACK_LANGUAGE}"
            for r in data.retailers
            if r.preferred_language not in TTS_SUPPORTED_LANGUAGES
        },
        history_skus_out_of_stock_at_mapped_distributor=oos_pairs,
        history_rows_avg_monthly_above_stock=above_stock,
        warnings=warnings,
    )


def format_audit(report: AuditReport) -> str:
    def section(title: str) -> str:
        return f"\n{title}\n{'-' * len(title)}"

    lines = [
        "MARICO DATA AUDIT",
        "=================",
        f"Source     : {report.source_file} (sha256 {report.source_sha256[:12]}...)",
        f"Database   : {report.db_path}",
        f"AS_OF_DATE : {report.as_of_date}",
        section("Row counts (workbook = database)"),
    ]
    for sheet, n in report.row_counts.items():
        claim = report.readme_claims.get(sheet)
        note = "" if claim in (None, n) else f"   <-- README says {claim}"
        lines.append(f"  {sheet:<22} {n:>5}{note}")

    lines.append(section("Discrepancies vs README"))
    lines += [f"  ! {d}" for d in report.discrepancies] or ["  none"]

    lines.append(section("Do-Not-Call (never dialled)"))
    lines.append(f"  {', '.join(report.dnc_retailer_ids)}  ({len(report.dnc_retailer_ids)})")

    lines.append(section("Distributor_Inventory"))
    for status, n in report.stock_status_counts.items():
        lo, hi = report.stock_status_unit_ranges[status]
        lines.append(f"  {status:<13} {n:>4} rows   units {lo}-{hi}")
    lines.append(f"  Zero-unit rows: {report.zero_unit_rows}")
    lines.append(
        f"  {report.distributor_count} distributors x {report.skus_per_distributor} SKUs each"
    )

    lines.append(section("Call_Scenarios"))
    ids = report.scenario_ids
    lines.append(f"  {len(ids)} scenarios: {ids[0]}..{ids[-1]}" if ids else "  none")

    lines.append(section("Data facts the engine relies on"))
    lines.append(
        f"  Implied as-of date (Order_Date + Days_Since_Last_Order): {report.implied_as_of_dates}"
    )
    lines.append(f"  Purchase_History rows per retailer: {report.history_rows_per_retailer}")
    lines.append(f"  Billing price / MRP ratios: {report.billing_to_mrp_ratios}")
    lines.append(f"  MOQ_Units values: {report.moq_values}")
    lines.append(
        "  Box/case/pack-conversion columns: "
        + (", ".join(report.pack_conversion_columns) or "none (box orders must be clarified)")
    )
    dup = report.duplicate_retailer_names
    examples = "; ".join(f"{n} = {', '.join(ids)}" for n, ids in list(dup.items())[:3])
    lines.append(f"  Duplicated retailer names: {len(dup)} (e.g. {examples})")
    lines.append(
        "  History SKUs out of stock at the mapped distributor: "
        f"{report.history_skus_out_of_stock_at_mapped_distributor}"
    )
    lines.append(
        "  History rows with Average_Monthly_Quantity_Units > stock: "
        f"{report.history_rows_avg_monthly_above_stock}"
    )

    lines.append(section("Cross_Sell_Opportunity label checks"))
    for label, c in report.cross_sell_label_checks.items():
        lines.append(
            f"  {label:<42} n={c.retailers:>2}  consistent={c.consistent:>2}  "
            f"inconsistent={c.inconsistent:>2}  already_buys_family={c.already_buys_family:>2}"
        )

    lines.append(section("Languages"))
    lines.append("  " + ", ".join(f"{k} {v}" for k, v in report.language_counts.items()))
    fallback = ", ".join(f"{rid} ({how})" for rid, how in report.tts_fallbacks.items())
    lines.append(f"  TTS fallbacks: {fallback or 'none'}")

    lines.append(section("Warnings"))
    lines += [f"  ! {w}" for w in report.warnings] or ["  none"]
    return "\n".join(lines)
