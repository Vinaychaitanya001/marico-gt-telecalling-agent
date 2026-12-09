"""Billing-price-only maths, set-not-add edits (CS04), version and read-back invalidation."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from helpers import err, ok, set_qty
from marico_agent.db.repository import Repository
from marico_agent.domain.cart import Cart, CartLine
from marico_agent.domain.session import ConfirmationState


def _line(sku: str, qty: int, price: int) -> CartLine:
    return CartLine(
        sku_id=sku, product_name="x", pack_size="1 kg", selling_unit="piece",
        quantity_units=qty, unit_billing_price_inr=price,
    )  # fmt: skip


def test_every_sku_is_priced_at_billing_price_not_mrp(
    make_call: Callable, repo: Repository
) -> None:
    session, dispatcher = make_call()  # R003 -> D001
    stock = repo.stock_for_distributor("D001")
    priced = 0
    for product in repo.products_by_sku().values():
        if stock[product.sku_id].available_stock_units < 3:
            continue
        cart = ok(set_qty(dispatcher, product.sku_id, 3))["cart"]
        line = next(li for li in cart["lines"] if li["sku_id"] == product.sku_id)
        assert line["unit_billing_price_inr"] == product.distributor_billing_price_inr
        assert line["line_value_inr"] == 3 * product.distributor_billing_price_inr
        assert line["line_value_inr"] != 3 * product.mrp_inr
        priced += 1
    assert priced == 19  # P012 is out of stock at D001
    cart = session.cart
    assert cart.total_value_inr == sum(3 * li.unit_billing_price_inr for li in cart.lines)


def test_cs04_quantity_change_overwrites(make_call: Callable) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 10, "10 pieces"))
    result = ok(set_qty(dispatcher, "P001", 15, "15 kar do"))
    assert result["previous_quantity_units"] == 10
    assert [(li["sku_id"], li["quantity_units"]) for li in result["cart"]["lines"]] == [
        ("P001", 15)
    ]
    assert result["cart"]["total_value_inr"] == 15 * 176


def test_zero_quantity_removes_line(make_call: Callable) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 4))
    ok(set_qty(dispatcher, "P001", 0, "nahi chahiye"))
    assert session.cart.is_empty
    err(set_qty(dispatcher, "P001", 0, "hatao"), "SKU_NOT_IN_CART")


def test_any_change_voids_the_read_back(make_call: Callable) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 4))
    ok(dispatcher.dispatch("get_order_summary"))
    assert session.confirmation_state is ConfirmationState.READ_BACK_PENDING
    version = session.cart.version
    ok(set_qty(dispatcher, "P001", 5))
    assert session.cart.version == version + 1
    assert session.confirmation_state is ConfirmationState.DRAFT
    assert session.pending_summary_id is None


def test_content_id_tracks_contents_not_order() -> None:
    a, b = Cart(), Cart()
    a.set_line(_line("P001", 2, 176))
    a.set_line(_line("P002", 3, 84))
    b.set_line(_line("P002", 3, 84))
    b.set_line(_line("P001", 2, 176))
    assert a.content_id() == b.content_id()
    b.set_line(_line("P001", 4, 176))
    assert a.content_id() != b.content_id()


@pytest.mark.parametrize(
    "extra",
    [
        {"unit_price_inr": 100},
        {"discount_percent": 10},
        {"mrp_inr": 220},
        {"distributor_id": "D002"},
    ],
)
def test_llm_cannot_supply_price_discount_mrp_or_distributor(
    make_call: Callable, extra: dict
) -> None:
    session, dispatcher = make_call()
    args = {"sku_id": "P001", "quantity_units": 2, "spoken_quantity": "2", **extra}
    error = err(dispatcher.dispatch("set_line_quantity", args), "INVALID_INPUT")
    assert error["details"]["errors"][0]["field"] == next(iter(extra))
    assert session.cart.is_empty


def test_sku_ids_are_normalised_and_validated(make_call: Callable) -> None:
    _, dispatcher = make_call()
    ok(set_qty(dispatcher, " p001 ", 1))
    err(set_qty(dispatcher, "P099", 1), "UNKNOWN_SKU")
    err(set_qty(dispatcher, "Parachute", 1), "INVALID_INPUT")


def test_fractional_or_negative_quantities_are_rejected(make_call: Callable) -> None:
    _, dispatcher = make_call()
    for qty in (2.5, -1, 10_001):
        args = {"sku_id": "P001", "quantity_units": qty, "spoken_quantity": str(qty)}
        err(dispatcher.dispatch("set_line_quantity", args), "INVALID_INPUT")
    # Whole-number floats (as some LLM SDKs send JSON numbers) are accepted.
    ok(
        dispatcher.dispatch(
            "set_line_quantity", {"sku_id": "P001", "quantity_units": 3.0, "spoken_quantity": "3"}
        )
    )
