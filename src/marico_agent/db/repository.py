"""All SQL lives here.

`Repository` is server-side access (engine, ingestion, order writes).
`PrivateDataAccess` is the only way tool code reads retailer-private data, and it refuses
unless the call session's identity is VERIFIED (privacy gate, layer 3).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from marico_agent.domain.errors import (
    ExceedsStockError,
    IdentityNotVerifiedError,
    UnknownRetailerError,
    UnknownSkuError,
)
from marico_agent.domain.models import (
    InventoryRow,
    PreferenceRow,
    ProductRow,
    PurchaseRow,
    RetailerRow,
    ScenarioRow,
)
from marico_agent.domain.session import CallSession

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

_COUNTABLE_TABLES = frozenset(
    {
        "retailers", "products", "purchase_history", "distributor_inventory",
        "retailer_preferences", "call_scenarios", "call_sessions", "orders", "order_lines",
        "callbacks", "complaints", "escalations", "dnc_events", "market_insights", "audit_log",
    }
)  # fmt: skip
#: Tables holding what a call decided, keyed by call_id.
CALL_RECORD_TABLES = frozenset(
    {"orders", "callbacks", "complaints", "escalations", "dnc_events", "market_insights"}
)


def connect(db_path: Path | str, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Autocommit connection; multi-statement writes use `Repository.transaction()`.

    `check_same_thread=False` lets a web worker pool share one connection; the caller must
    then serialise access (the web app holds a per-call lock).
    """
    conn = sqlite3.connect(str(db_path), isolation_level=None, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def copy_database(source: Path | str, target: Path | str) -> None:
    """Consistent copy through SQLite's backup API; the source is opened read-only."""
    src = sqlite3.connect(f"file:{Path(source).resolve()}?mode=ro", uri=True)
    dst = sqlite3.connect(str(target))
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Repository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    @classmethod
    def open(cls, db_path: Path | str, *, check_same_thread: bool = True) -> Repository:
        if not Path(db_path).is_file():
            raise FileNotFoundError(f"{db_path} not found. Run: python scripts/build_db.py")
        return cls(connect(db_path, check_same_thread=check_same_thread))

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """BEGIN IMMEDIATE takes the write lock up front, so stock checks cannot interleave."""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    # ------------------------------------------------------------------ reads

    def get_retailer(self, retailer_id: str) -> RetailerRow:
        row = self.conn.execute(
            "SELECT * FROM retailers WHERE retailer_id = ?", (retailer_id,)
        ).fetchone()
        if row is None:
            raise UnknownRetailerError(f"No retailer {retailer_id!r}.", retailer_id=retailer_id)
        return RetailerRow.model_validate(dict(row))

    def get_preferences(self, retailer_id: str) -> PreferenceRow:
        row = self.conn.execute(
            "SELECT * FROM retailer_preferences WHERE retailer_id = ?", (retailer_id,)
        ).fetchone()
        if row is None:
            raise UnknownRetailerError(
                f"No preferences for retailer {retailer_id!r}.", retailer_id=retailer_id
            )
        return PreferenceRow.model_validate(dict(row))

    def list_scenarios(self) -> list[ScenarioRow]:
        rows = self.conn.execute("SELECT * FROM call_scenarios ORDER BY scenario_id")
        return [ScenarioRow.model_validate(dict(r)) for r in rows]

    def list_retailer_ids(self) -> list[str]:
        rows = self.conn.execute("SELECT retailer_id FROM retailers ORDER BY retailer_id")
        return [r["retailer_id"] for r in rows]

    def find_product(self, sku_id: str) -> ProductRow | None:
        row = self.conn.execute("SELECT * FROM products WHERE sku_id = ?", (sku_id,)).fetchone()
        return ProductRow.model_validate(dict(row)) if row else None

    def get_product(self, sku_id: str) -> ProductRow:
        product = self.find_product(sku_id)
        if product is None:
            raise UnknownSkuError(
                f"No SKU {sku_id!r}. Use resolve_sku to find the right SKU.", sku_id=sku_id
            )
        return product

    def products_by_sku(self) -> dict[str, ProductRow]:
        rows = self.conn.execute("SELECT * FROM products ORDER BY sku_id")
        return {r["sku_id"]: ProductRow.model_validate(dict(r)) for r in rows}

    def get_history(self, retailer_id: str) -> list[PurchaseRow]:
        rows = self.conn.execute(
            "SELECT * FROM purchase_history WHERE retailer_id = ? ORDER BY sku_id", (retailer_id,)
        )
        return [PurchaseRow.model_validate(dict(r)) for r in rows]

    def get_stock(self, distributor_id: str, sku_id: str) -> InventoryRow:
        row = self.conn.execute(
            "SELECT * FROM distributor_inventory WHERE distributor_id = ? AND sku_id = ?",
            (distributor_id, sku_id),
        ).fetchone()
        if row is None:
            raise UnknownSkuError(
                f"SKU {sku_id!r} is not listed by distributor {distributor_id!r}.",
                sku_id=sku_id,
            )
        return InventoryRow.model_validate(dict(row))

    def stock_for_distributor(self, distributor_id: str) -> dict[str, InventoryRow]:
        rows = self.conn.execute(
            "SELECT * FROM distributor_inventory WHERE distributor_id = ? ORDER BY sku_id",
            (distributor_id,),
        )
        return {r["sku_id"]: InventoryRow.model_validate(dict(r)) for r in rows}

    def count(self, table: str) -> int:
        if table not in _COUNTABLE_TABLES:
            raise ValueError(f"unknown table {table!r}")
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def records_for_call(self, table: str, call_id: str) -> list[dict[str, Any]]:
        """Outcome rows one call wrote (callbacks, complaints, ...): for evaluation and audit."""
        if table not in CALL_RECORD_TABLES:
            raise ValueError(f"unknown table {table!r}")
        rows = self.conn.execute(
            f"SELECT * FROM {table} WHERE call_id = ? ORDER BY rowid", (call_id,)
        )
        return [dict(r) for r in rows]

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        if row is None:
            return None
        lines = self.conn.execute(
            "SELECT * FROM order_lines WHERE order_id = ? ORDER BY line_no", (order_id,)
        )
        return {**dict(row), "lines": [dict(r) for r in lines]}

    # ------------------------------------------------------------------ call sessions

    def insert_call_session(self, session: CallSession) -> None:
        self.conn.execute(
            """INSERT INTO call_sessions (call_id, retailer_id, distributor_id, simulated_time,
                   started_at, preferred_language, tts_language, tts_fallback_applied,
                   identity_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                session.call_id,
                session.retailer_id,
                session.distributor_id,
                session.simulated_time.strftime("%H:%M"),
                session.started_at.isoformat(timespec="seconds"),
                session.preferred_language,
                session.tts_language,
                int(session.tts_fallback_applied),
                str(session.identity_status),
            ),
        )

    def update_call_session(self, session: CallSession) -> None:
        self.conn.execute(
            """UPDATE call_sessions SET identity_status = ?, outcome = ?, ended_at = ?
               WHERE call_id = ?""",
            (
                str(session.identity_status),
                session.outcome,
                session.clock().isoformat(timespec="seconds") if session.ended else None,
                session.call_id,
            ),
        )

    # ------------------------------------------------------------------ outcomes

    def _insert(self, table: str, values: dict[str, Any]) -> int:
        columns = ", ".join(values)
        placeholders = ", ".join("?" for _ in values)
        cursor = self.conn.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", tuple(values.values())
        )
        return int(cursor.lastrowid)

    def insert_callback(self, **values: Any) -> int:
        return self._insert("callbacks", {**values, "created_at": _now_iso()})

    def insert_complaint(self, **values: Any) -> int:
        return self._insert("complaints", {**values, "created_at": _now_iso()})

    def insert_escalation(self, **values: Any) -> int:
        return self._insert("escalations", {**values, "created_at": _now_iso()})

    def insert_market_insight(self, **values: Any) -> int:
        return self._insert("market_insights", {**values, "created_at": _now_iso()})

    def record_do_not_call(
        self, *, call_id: str, retailer_id: str, caller_statement: str, identity_status: str
    ) -> int:
        with self.transaction():
            self.conn.execute(
                "UPDATE retailer_preferences SET do_not_call_flag = 'Yes' WHERE retailer_id = ?",
                (retailer_id,),
            )
            return self._insert(
                "dnc_events",
                {
                    "call_id": call_id,
                    "retailer_id": retailer_id,
                    "caller_statement": caller_statement,
                    "identity_status": identity_status,
                    "created_at": _now_iso(),
                },
            )

    # ------------------------------------------------------------------ orders

    def decrement_stock(self, distributor_id: str, sku_id: str, quantity: int) -> InventoryRow:
        """Conditional decrement; must run inside `transaction()`. Status band follows units."""
        cursor = self.conn.execute(
            """UPDATE distributor_inventory
               SET available_stock_units = available_stock_units - :qty,
                   stock_status = CASE
                       WHEN available_stock_units - :qty = 0 THEN 'Out of stock'
                       WHEN available_stock_units - :qty <= 15 THEN 'Low stock'
                       ELSE 'Available' END
               WHERE distributor_id = :dist AND sku_id = :sku
                 AND available_stock_units >= :qty""",
            {"qty": quantity, "dist": distributor_id, "sku": sku_id},
        )
        if cursor.rowcount != 1:
            current = self.get_stock(distributor_id, sku_id)
            raise ExceedsStockError(
                f"Only {current.available_stock_units} units of {sku_id} are available now.",
                sku_id=sku_id,
                requested=quantity,
                available=current.available_stock_units,
                stock_status=current.stock_status,
            )
        return self.get_stock(distributor_id, sku_id)

    def insert_order(self, order: dict[str, Any], oms_payload: dict[str, Any]) -> None:
        """Must run inside `transaction()` together with the stock decrements."""
        self.conn.execute(
            """INSERT INTO orders (order_id, call_id, retailer_id, distributor_id, status,
                   total_units, order_value_inr, summary_id, confirmation_utterance,
                   confirmed_at, oms_payload_json)
               VALUES (:order_id, :call_id, :retailer_id, :distributor_id, :status,
                   :total_units, :order_value_inr, :summary_id, :confirmation_utterance,
                   :confirmed_at, :oms_payload_json)""",
            {**order, "oms_payload_json": json.dumps(oms_payload, ensure_ascii=False)},
        )
        self.conn.executemany(
            """INSERT INTO order_lines (order_id, line_no, sku_id, quantity_units,
                   unit_billing_price_inr, line_value_inr)
               VALUES (?, ?, ?, ?, ?, ?)""",
            [
                (
                    order["order_id"],
                    line["line_no"],
                    line["sku_id"],
                    line["quantity_units"],
                    line["unit_billing_price_inr"],
                    line["line_value_inr"],
                )
                for line in oms_payload["lines"]
            ],
        )

    # ------------------------------------------------------------------ audit

    def audit(
        self,
        event_type: str,
        *,
        session: CallSession | None = None,
        call_id: str | None = None,
        tool_name: str | None = None,
        ok: bool | None = None,
        error_code: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO audit_log (call_id, created_at, event_type, tool_name, ok,
                   error_code, payload_json, session_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                session.call_id if session else call_id,
                _now_iso(),
                event_type,
                tool_name,
                None if ok is None else int(ok),
                error_code,
                json.dumps(payload, ensure_ascii=False, default=str) if payload else None,
                json.dumps(session.metadata(), ensure_ascii=False) if session else None,
            ),
        )

    def audit_events(self, call_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM audit_log WHERE call_id = ? ORDER BY id", (call_id,)
        )
        return [dict(r) for r in rows]


class PrivateDataAccess:
    """Privacy gate, layer 3: every retailer-private read checks the session first."""

    def __init__(self, repo: Repository, session: CallSession) -> None:
        self._repo = repo
        self._session = session

    def require_verified(self, purpose: str) -> None:
        if not self._session.is_verified:
            self._repo.audit(
                "ACCESS_DENIED_DATA_LAYER",
                session=self._session,
                ok=False,
                error_code=IdentityNotVerifiedError.code,
                payload={"purpose": purpose},
            )
            raise IdentityNotVerifiedError(
                "The caller has not confirmed they are this retailer. Do not share any "
                "retailer information.",
                purpose=purpose,
                identity_status=str(self._session.identity_status),
            )

    def brief(self) -> Any:
        self.require_verified("retailer_brief")
        return self._session._brief

    def purchase_history(self) -> list[PurchaseRow]:
        self.require_verified("purchase_history")
        return self._repo.get_history(self._session.retailer_id)

    def history_by_sku(self) -> dict[str, PurchaseRow]:
        return {row.sku_id: row for row in self.purchase_history()}

    def preferences(self) -> PreferenceRow:
        self.require_verified("retailer_preferences")
        return self._repo.get_preferences(self._session.retailer_id)
