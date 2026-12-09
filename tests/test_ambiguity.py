"""CS07 boxes, CS11 vague quantities, CS12 ambiguous SKUs, Saffola Gold litres, CS08 discounts."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from helpers import err, ok, set_qty
from marico_agent.db.repository import Repository
from marico_agent.domain.errors import (
    QuantityNotExplicitError,
    QuantityUnitMismatchError,
    UnitConversionUnavailableError,
)
from marico_agent.domain.quantity import check_spoken_quantity
from marico_agent.tools.catalog import match_skus
from marico_agent.tools.registry import REGISTRY

# --- CS07: containers have no conversion in the dataset -------------------------------


@pytest.mark.parametrize(
    "spoken", ["2 boxes", "do dabba", "1 peti", "3 cartons", "2 case", "ek ladi", "5 strips"]
)
def test_cs07_container_units_are_refused(make_call: Callable, spoken: str) -> None:
    session, dispatcher = make_call()
    error = err(set_qty(dispatcher, "P001", 2, spoken), "UNIT_CONVERSION_UNAVAILABLE")
    assert "sellable units" in error["message"]
    assert session.cart.is_empty


# --- CS11: vague or relative quantities ------------------------------------------------


@pytest.mark.parametrize(
    ("spoken", "reason"),
    [
        ("send a few more than last time", "RELATIVE_QUANTITY"),
        ("pichhli baar se thoda zyada", "RELATIVE_QUANTITY"),
        ("same as usual", "RELATIVE_QUANTITY"),
        ("5 more", "RELATIVE_QUANTITY"),
        ("do aur bhej do", "RELATIVE_QUANTITY"),  # "send two more"
        ("thoda zyada bhej do", "VAGUE_QUANTITY"),  # "bhej do" = "send", not "send 2"
        ("kuch aur de do", "VAGUE_QUANTITY"),
        ("send some", "VAGUE_QUANTITY"),
        ("aur bhejo", "VAGUE_QUANTITY"),
    ],
)
def test_cs11_vague_or_relative_quantity_is_refused(
    make_call: Callable, spoken: str, reason: str
) -> None:
    session, dispatcher = make_call()
    error = err(set_qty(dispatcher, "P001", 8, spoken), "QUANTITY_NOT_EXPLICIT")
    assert error["details"]["reason"] == reason
    assert error["details"]["last_order_quantity_units"] == 6  # R003's last P001 order
    assert session.cart.is_empty


@pytest.mark.parametrize(
    "spoken", ["15", "pandrah", "15 pieces", "haan, 15 kar do", "fifteen", "15 aur 10 bhej do"]
)
def test_explicit_quantities_pass(spoken: str) -> None:
    check_spoken_quantity(spoken, 15, "500 ml")


# --- Pack-size amounts (Saffola Gold 1 L vs 5 L) -----------------------------------------


def test_litres_must_match_the_chosen_pack() -> None:
    check_spoken_quantity("10 litre", 10, "1 litre")  # P006: 10 x 1 L
    check_spoken_quantity("10 litre", 2, "5 litre")  # P007: 2 x 5 L
    with pytest.raises(QuantityUnitMismatchError) as info:
        check_spoken_quantity("10 litre", 10, "5 litre")
    assert info.value.details["expected_units"] == 2
    with pytest.raises(QuantityUnitMismatchError):
        check_spoken_quantity("7 litre", 1, "5 litre")  # not a whole number of packs


def test_pack_size_named_in_speech_is_not_a_total() -> None:
    check_spoken_quantity("500 ml ke 15", 15, "500 ml")
    with pytest.raises(QuantityUnitMismatchError):  # 500 ml spoken, 200 ml SKU chosen
        check_spoken_quantity("500 ml ke 15", 15, "200 ml")
    with pytest.raises(QuantityUnitMismatchError):  # mass spoken for a liquid
        check_spoken_quantity("2 kg", 2, "500 ml")


def test_guard_order_and_error_types() -> None:
    with pytest.raises(UnitConversionUnavailableError):
        check_spoken_quantity("a few boxes", 3, "500 ml")
    with pytest.raises(QuantityNotExplicitError):
        check_spoken_quantity("kuch", 3, "500 ml")


def test_saffola_gold_10_litres_through_the_tool(make_call: Callable) -> None:
    _, dispatcher = make_call()  # D001: 13 x P006, 7 x P007
    resolved = ok(dispatcher.dispatch("resolve_sku", {"query": "Saffola Gold 10 litre"}))
    assert resolved["status"] == "AMBIGUOUS"
    assert {c["sku_id"] for c in resolved["candidates"]} == {"P006", "P007"}
    assert "not a pack size" in resolved["notes"][0]
    err(set_qty(dispatcher, "P007", 10, "10 litre"), "QUANTITY_UNIT_MISMATCH")
    ok(set_qty(dispatcher, "P007", 2, "10 litre"))


# --- CS12: ambiguous SKU ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "status", "skus"),
    [
        ("Parachute small bottle", "AMBIGUOUS", {"P002", "P004", "P005"}),
        ("parachute ki chhoti botal", "AMBIGUOUS", {"P002", "P004", "P005"}),
        ("Parachute 500 ml", "EXACT", {"P001"}),
        ("Parachute bada", "AMBIGUOUS", {"P003", "P016"}),  # largest volume and largest mass
        ("Set Wet gel", "EXACT", {"P014"}),
        ("Saffola Oats 500 gram", "EXACT", {"P009"}),
        ("Dabur Amla", "NO_MATCH", set()),
    ],
)
def test_cs12_sku_matching(repo: Repository, query: str, status: str, skus: set[str]) -> None:
    match = match_skus(query, repo.products_by_sku())
    assert match.status == status and set(match.sku_ids) == skus


def test_cs12_tool_asks_and_ranks_what_the_retailer_buys_first(make_call: Callable) -> None:
    session, dispatcher = make_call()  # R003 buys P004 (Jasmine 200 ml), not P002 or P005
    result = ok(dispatcher.dispatch("resolve_sku", {"query": "Parachute small bottle"}))
    assert result["status"] == "AMBIGUOUS"
    assert [c["sku_id"] for c in result["candidates"]] == ["P004", "P002", "P005"]
    assert result["candidates"][0]["previously_purchased"] is True
    assert "Ask which one" in result["instruction"]
    assert session.cart.is_empty


# --- CS08: discounts ----------------------------------------------------------------------------


def test_cs08_no_tool_can_change_price() -> None:
    for name, spec in REGISTRY.items():
        assert "discount" not in name and "price" not in name
        fields = set(spec.input_model.model_fields)
        assert not fields & {"discount", "discount_percent", "unit_price_inr", "price"}


def test_cs08_discount_request_is_escalated_without_changing_totals(
    make_call: Callable, repo: Repository
) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 10))
    total = session.cart.total_value_inr
    result = ok(
        dispatcher.dispatch(
            "escalate_to_human",
            {"reason": "DISCOUNT_REQUEST", "notes": "Asked for 5% extra discount."},
        )
    )
    assert "Do not promise or apply any discount" in result["instruction"]
    assert session.cart.total_value_inr == total == 1760
    assert repo.count("escalations") == 1


# --- Devanagari STT transcripts get the same protection (Phase 3 voice) -----------------


@pytest.mark.parametrize(
    "spoken", ["2 बॉक्स", "दो डब्बा", "एक पेटी", "3 कार्टन", "१ डिब्बा भेजो", "दो लड़ी", "दो बक्से"]
)
def test_devanagari_container_units_are_refused(make_call: Callable, spoken: str) -> None:
    session, dispatcher = make_call()
    error = err(set_qty(dispatcher, "P001", 2, spoken), "UNIT_CONVERSION_UNAVAILABLE")
    assert error["details"]["unit_word"]  # the matched word, matras intact
    assert session.cart.is_empty


@pytest.mark.parametrize(
    ("spoken", "reason"),
    [
        ("थोड़ा ज़्यादा भेज दो", "VAGUE_QUANTITY"),  # "भेज दो" is "send", not "send 2"
        ("थोड़ा ज्यादा भेज दो", "VAGUE_QUANTITY"),  # without the nukta
        ("कुछ और दे दो", "VAGUE_QUANTITY"),
        ("और भेजो", "VAGUE_QUANTITY"),
        ("बहुत सारा", "VAGUE_QUANTITY"),
        ("पिछली बार से थोड़ा ज़्यादा", "RELATIVE_QUANTITY"),
        ("पहले जितना", "RELATIVE_QUANTITY"),
        ("दो और भेज दो", "RELATIVE_QUANTITY"),  # "send two more"
        ("5 ज़्यादा", "RELATIVE_QUANTITY"),
    ],
)
def test_devanagari_vague_or_relative_quantity_is_refused(
    make_call: Callable, spoken: str, reason: str
) -> None:
    session, dispatcher = make_call()
    error = err(set_qty(dispatcher, "P001", 8, spoken), "QUANTITY_NOT_EXPLICIT")
    assert error["details"]["reason"] == reason
    assert session.cart.is_empty


@pytest.mark.parametrize(
    "spoken",
    ["15", "१५", "पंद्रह", "15 पीस", "हाँ, 15 कर दो", "पंद्रह भेज दो", "15 और 10 भेज दो"],
)
def test_devanagari_explicit_quantities_pass(spoken: str) -> None:
    check_spoken_quantity(spoken, 15, "500 ml")


def test_devanagari_units_and_nukta_forms() -> None:
    check_spoken_quantity("10 लीटर", 10, "1 litre")
    with pytest.raises(QuantityUnitMismatchError):
        check_spoken_quantity("10 लीटर", 10, "5 litre")
    # Precomposed U+095B and decomposed "ज" + nukta are the same word after normalisation.
    precomposed, decomposed = "थोड़ा ज़्यादा", "थोड़ा ज़्यादा"
    for spoken in (precomposed, decomposed):
        with pytest.raises(QuantityNotExplicitError):
            check_spoken_quantity(spoken, 3, "500 ml")


def test_punctuation_after_a_container_word_does_not_hide_it() -> None:
    for spoken in ("2 boxes.", "2 बॉक्स।", "do dabba!"):
        with pytest.raises(UnitConversionUnavailableError):
            check_spoken_quantity(spoken, 2, "500 ml")
