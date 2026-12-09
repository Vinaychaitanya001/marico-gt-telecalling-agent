"""Stock: CS13 over-stock requests, CS03 out-of-stock alternatives, mapped distributor,
atomic decrement with status update, and no overselling across calls."""

from __future__ import annotations

from collections.abc import Callable

from helpers import err, ok, set_qty
from marico_agent.db.repository import Repository


def _confirm(session, dispatcher) -> dict:
    summary = ok(dispatcher.dispatch("get_order_summary"))
    session.add_turn("agent", "Read-back ...")
    session.add_turn("retailer", "Haan, confirm.")
    return dispatcher.dispatch(
        "place_order",
        {"summary_id": summary["summary_id"], "confirmation_utterance": "Haan, confirm."},
    )


def test_cs13_request_above_stock_is_refused_with_available_units(make_call: Callable) -> None:
    session, dispatcher = make_call()  # D001 has 13 x P009
    error = err(set_qty(dispatcher, "P009", 15), "EXCEEDS_STOCK")
    assert error["details"] == {
        "sku_id": "P009", "requested": 15, "available": 13, "stock_status": "Low stock",
    }  # fmt: skip
    assert session.cart.is_empty
    ok(set_qty(dispatcher, "P009", 13))


def test_cs03_out_of_stock_offers_in_stock_alternatives(make_call: Callable) -> None:
    _, dispatcher = make_call()  # D001 has 0 x P012 Livon Serum 100 ml
    error = err(set_qty(dispatcher, "P012", 2), "OUT_OF_STOCK")
    alternatives = error["details"]["alternatives"]
    assert alternatives[0]["sku_id"] == "P013"  # Livon Serum 50 ml
    assert alternatives[0]["relation"] == "SAME_PRODUCT_OTHER_PACK"
    assert all(a["available_stock_units"] > 0 for a in alternatives)

    view = ok(dispatcher.dispatch("check_stock", {"sku_id": "P012"}))
    assert not view["orderable"] and view["alternatives"] == alternatives


def test_stock_is_checked_at_the_retailers_own_distributor(make_call: Callable) -> None:
    _, d001 = make_call("R003")  # D001: 38 x P005
    _, d002 = make_call("R013")  # D002: 0 x P005
    ok(set_qty(d001, "P005", 5))
    err(set_qty(d002, "P005", 5), "OUT_OF_STOCK")


def test_place_order_decrements_stock_and_updates_status(
    make_call: Callable, repo: Repository
) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P006", 13))  # 13 -> 0
    ok(set_qty(dispatcher, "P001", 120))  # 134 -> 14
    ok(set_qty(dispatcher, "P004", 9))  # 129 -> 120
    after = {r["sku_id"]: r for r in ok(_confirm(session, dispatcher))["inventory_after"]}
    assert after["P006"] == {"sku_id": "P006", "available_stock_units": 0,
                             "stock_status": "Out of stock"}  # fmt: skip
    assert after["P001"]["stock_status"] == "Low stock"
    assert after["P004"]["stock_status"] == "Available"
    assert repo.get_stock("D001", "P001").available_stock_units == 14


def test_two_calls_cannot_oversell(make_call: Callable, repo: Repository) -> None:
    first, d1 = make_call("R003")  # both retailers map to D001 (13 x P009)
    second, d2 = make_call("R004")
    ok(set_qty(d1, "P009", 10))
    ok(set_qty(d2, "P001", 2))  # decremented first, then P009 fails: must roll back
    ok(set_qty(d2, "P009", 10))
    summary2 = ok(d2.dispatch("get_order_summary"))  # both pass the read-back check
    ok(_confirm(first, d1))  # 13 -> 3

    second.add_turn("retailer", "Haan, confirm.")
    error = err(
        d2.dispatch(
            "place_order",
            {"summary_id": summary2["summary_id"], "confirmation_utterance": "Haan, confirm."},
        ),
        "EXCEEDS_STOCK",
    )
    assert error["details"]["available"] == 3
    assert repo.count("orders") == 1
    assert repo.get_stock("D001", "P001").available_stock_units == 134  # rolled back
    assert repo.get_stock("D001", "P009").available_stock_units == 3
