"""Small assertion helpers shared by the tests."""

from __future__ import annotations

from typing import Any

from marico_agent.db.repository import Repository

XLSX_NAME = "Marico_Synthetic_Data.xlsx"
DNC_IDS = ["R001", "R025", "R082"]
PRIVATE_TOOLS = {
    "get_retailer_brief", "resolve_sku", "check_stock", "get_product_info",
    "set_line_quantity", "remove_line", "get_cart", "get_order_summary", "place_order",
    "record_complaint", "record_market_insight",
}  # fmt: skip
PRE_VERIFICATION_TOOLS = {
    "confirm_identity", "report_wrong_party", "schedule_callback", "record_dnc",
    "escalate_to_human", "end_call",
}  # fmt: skip


def ok(response: dict[str, Any]) -> dict[str, Any]:
    assert response["ok"], response
    return response["result"]


def err(response: dict[str, Any], code: str) -> dict[str, Any]:
    assert not response["ok"], response
    assert response["error"]["code"] == code, response["error"]
    return response["error"]


def window_start(repo: Repository, retailer_id: str) -> str:
    """A simulated time inside the retailer's calling window."""
    return repo.get_preferences(retailer_id).preferred_calling_window.split("-")[0]


def set_qty(dispatcher: Any, sku_id: str, qty: int, spoken: str | None = None) -> dict[str, Any]:
    return dispatcher.dispatch(
        "set_line_quantity",
        {"sku_id": sku_id, "quantity_units": qty, "spoken_quantity": spoken or str(qty)},
    )
