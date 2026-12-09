"""Two-phase confirmation (CS17), OMS output, and the no-order outcomes (CS02/06/09/10/19)."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from helpers import err, ok, set_qty
from marico_agent.db.repository import Repository
from marico_agent.domain.confirmation import assess_confirmation
from marico_agent.tools.schemas import OmsOrder


def _place(dispatcher, summary_id: str, words: str) -> dict:
    return dispatcher.dispatch(
        "place_order", {"summary_id": summary_id, "confirmation_utterance": words}
    )


def test_no_order_without_a_read_back(make_call: Callable, repo: Repository) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 5))
    session.add_turn("retailer", "Haan confirm kar do.")
    err(_place(dispatcher, "SUM-000000000000", "Haan confirm kar do."), "NO_PENDING_SUMMARY")
    assert repo.count("orders") == 0


def test_empty_cart_cannot_be_read_back(make_call: Callable) -> None:
    _, dispatcher = make_call()
    err(dispatcher.dispatch("get_order_summary"), "EMPTY_CART")


def test_confirmation_must_be_spoken_after_the_read_back(make_call: Callable) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 5))
    session.add_turn("retailer", "Haan, confirm.")  # before the read-back: does not count
    summary_id = ok(dispatcher.dispatch("get_order_summary"))["summary_id"]
    err(_place(dispatcher, summary_id, "Haan, confirm."), "CONFIRMATION_NOT_RECEIVED")


def test_quoted_words_must_match_what_the_retailer_said(make_call: Callable) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 5))
    summary_id = ok(dispatcher.dispatch("get_order_summary"))["summary_id"]
    session.add_turn("retailer", "Ek minute, sochta hoon.")
    err(_place(dispatcher, summary_id, "Haan confirm"), "CONFIRMATION_NOT_RECEIVED")
    err(_place(dispatcher, summary_id, "e"), "CONFIRMATION_NOT_RECEIVED")  # word fragment


def test_edit_after_read_back_voids_it(make_call: Callable) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 10))
    summary_id = ok(dispatcher.dispatch("get_order_summary"))["summary_id"]
    session.add_turn("retailer", "Nahi, 12 kar do.")
    ok(set_qty(dispatcher, "P001", 12, "12 kar do"))
    session.add_turn("retailer", "Haan theek hai.")
    err(_place(dispatcher, summary_id, "Haan theek hai."), "NO_PENDING_SUMMARY")


def test_old_summary_id_is_stale(make_call: Callable) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 10))
    first = ok(dispatcher.dispatch("get_order_summary"))["summary_id"]
    ok(set_qty(dispatcher, "P001", 12))
    second = ok(dispatcher.dispatch("get_order_summary"))["summary_id"]
    assert first != second
    session.add_turn("retailer", "Haan.")
    err(_place(dispatcher, first, "Haan."), "STALE_SUMMARY")


def test_cs17_only_the_corrected_order_is_finalised(make_call: Callable, repo: Repository) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 10, "500 ml ke 10"))
    ok(set_qty(dispatcher, "P004", 8, "8"))
    ok(dispatcher.dispatch("get_order_summary"))
    session.add_turn("agent", "Parachute 500 ml x 10, Jasmine 200 ml x 8. Confirm?")
    session.add_turn("retailer", "Nahi, Jasmine 5 hi chahiye, aur 500 ml 12.")
    ok(set_qty(dispatcher, "P004", 5, "Jasmine 5 hi chahiye"))
    ok(set_qty(dispatcher, "P001", 12, "500 ml 12"))
    summary = ok(dispatcher.dispatch("get_order_summary"))
    session.add_turn("agent", "Parachute 500 ml x 12, Jasmine 200 ml x 5. Confirm?")
    session.add_turn("retailer", "Haan, ab sahi hai. Confirm.")
    placed = ok(_place(dispatcher, summary["summary_id"], "haan, ab sahi hai"))

    order = placed["order"]
    assert [(li["sku_id"], li["quantity_units"]) for li in order["lines"]] == [
        ("P001", 12),
        ("P004", 5),
    ]
    assert order["order_value_inr"] == 12 * 176 + 5 * 96
    stored = repo.get_order(order["order_id"])
    assert stored is not None and repo.count("orders") == 1
    assert [(li["sku_id"], li["quantity_units"]) for li in stored["lines"]] == [
        ("P001", 12),
        ("P004", 5),
    ]
    assert json.loads(stored["oms_payload_json"]) == order


def test_oms_order_shape_and_post_order_state(make_call: Callable, repo: Repository) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 6))
    summary = ok(dispatcher.dispatch("get_order_summary"))
    session.add_turn("retailer", "Haan, order kar do.")
    order = ok(_place(dispatcher, summary["summary_id"], "Haan, order kar do."))["order"]

    parsed = OmsOrder.model_validate(order)
    assert parsed.retailer.retailer_id == "R003" and parsed.distributor_id == "D001"
    assert parsed.pricing_basis == "DISTRIBUTOR_BILLING_PRICE"
    assert parsed.confirmation.status == "CONFIRMED"
    assert parsed.confirmation.confirmation_utterance == "Haan, order kar do."
    assert parsed.call_metadata["tts_fallback_applied"] is False

    for tool in ("set_line_quantity", "get_order_summary", "place_order", "remove_line"):
        assert tool not in dispatcher.available_tool_names()
    err(set_qty(dispatcher, "P001", 1), "TOOL_NOT_AVAILABLE")
    ok(dispatcher.dispatch("end_call", {"outcome": "ORDER_PLACED"}))
    err(dispatcher.dispatch("get_cart"), "CALL_ENDED")


def test_end_call_outcome_must_match_reality(make_call: Callable) -> None:
    _, dispatcher = make_call()
    err(dispatcher.dispatch("end_call", {"outcome": "ORDER_PLACED"}), "INVALID_INPUT")
    ok(dispatcher.dispatch("end_call", {"outcome": "NOT_INTERESTED"}))  # CS09


def test_no_order_outcomes_are_recorded(make_call: Callable, repo: Repository) -> None:
    session, dispatcher = make_call(verified=False)
    callback = {"reason": "BUSY", "requested_text": "5 baje ke baad", "requested_after": "17:00"}
    ok(dispatcher.dispatch("schedule_callback", callback))  # CS02: busy, before verification
    session.add_turn("retailer", "Haan, main hi hoon.")
    ok(dispatcher.dispatch("confirm_identity", {"caller_statement": "Haan, main hi hoon."}))
    ok(dispatcher.dispatch(  # CS06
        "record_complaint",
        {"complaint_type": "WRONG_QUANTITY", "description": "Last order had 10, not 12.",
         "related_sku_id": "P001"},
    ))  # fmt: skip
    ok(dispatcher.dispatch(  # CS10
        "escalate_to_human", {"reason": "HUMAN_REQUESTED", "notes": "Wants to speak to rep."}
    ))  # fmt: skip
    ok(dispatcher.dispatch(  # CS19
        "record_market_insight",
        {"insight_type": "COMPETITOR_PROMOTION", "description": "Buy 2 get 1 on a rival oil.",
         "competitor_brand": "Rival"},
    ))  # fmt: skip
    ok(dispatcher.dispatch("end_call", {"outcome": "CALLBACK_SCHEDULED"}))

    counts = {t: repo.count(t) for t in
              ("callbacks", "complaints", "escalations", "market_insights", "orders")}  # fmt: skip
    assert counts == {
        "callbacks": 1, "complaints": 1, "escalations": 1, "market_insights": 1, "orders": 0,
    }  # fmt: skip
    row = repo.conn.execute(
        "SELECT outcome, identity_status, ended_at FROM call_sessions WHERE call_id = ?",
        (session.call_id,),
    ).fetchone()
    assert row["outcome"] == "CALLBACK_SCHEDULED" and row["identity_status"] == "VERIFIED"
    assert row["ended_at"] is not None


def test_invalid_callback_time_is_rejected(make_call: Callable) -> None:
    _, dispatcher = make_call(verified=False)
    err(
        dispatcher.dispatch(
            "schedule_callback",
            {"reason": "BUSY", "requested_text": "baad mein", "requested_after": "25:00"},
        ),
        "INVALID_INPUT",
    )


# --- Refusal / deferral guard on place_order ---------------------------------------------


@pytest.mark.parametrize(
    "words",
    [
        "no", "Nahi.", "nahin abhi", "cancel kar do", "Mat bhejo.", "ruko", "wait",
        "baad mein", "ek minute, sochta hoon", "not now", "नहीं", "रुको", "अभी मत भेजो",
        "बाद में", "theek hai, abhi mat bhejo", "haan... nahi nahi, abhi nahi",
    ],
)  # fmt: skip
def test_refusal_or_deferral_cannot_place_the_order(
    make_call: Callable, repo: Repository, words: str
) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 5))
    summary_id = ok(dispatcher.dispatch("get_order_summary"))["summary_id"]
    session.add_turn("retailer", words)
    error = err(_place(dispatcher, summary_id, words), "CONFIRMATION_NOT_AFFIRMATIVE")
    assert error["details"]["refusal_words"]
    assert repo.count("orders") == 0
    assert str(session.confirmation_state) == "READ_BACK_PENDING"  # can still confirm later


def test_quoting_only_the_approving_fragment_does_not_bypass_the_guard(
    make_call: Callable, repo: Repository
) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 5))
    summary_id = ok(dispatcher.dispatch("get_order_summary"))["summary_id"]
    session.add_turn("retailer", "Abhi mat bhejo, kal bhej do.")
    # "bhej do" is in the turn, but the turn as a whole says "don't send it now".
    err(_place(dispatcher, summary_id, "bhej do"), "CONFIRMATION_NOT_AFFIRMATIVE")
    session.add_turn("retailer", "Achha theek hai, abhi bhej do.")
    ok(_place(dispatcher, summary_id, "abhi bhej do"))
    assert repo.count("orders") == 1


@pytest.mark.parametrize(
    "words",
    [
        "Haan, bhej do.", "haan ji", "Yes, confirm.", "ok", "theek hai", "bilkul", "chalega",
        "Haan, aur kuch nahi.", "no problem, bhej do", "Koi dikkat nahi", "हाँ, भेज दो",
        "ठीक है", "जी हाँ, कन्फर्म",
    ],
)  # fmt: skip
def test_clear_approval_places_the_order(make_call: Callable, repo: Repository, words: str) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 5))
    summary_id = ok(dispatcher.dispatch("get_order_summary"))["summary_id"]
    session.add_turn("retailer", words)
    order = ok(_place(dispatcher, summary_id, words))["order"]
    assert order["confirmation"]["confirmation_utterance"] == words
    assert repo.count("orders") == 1


def test_assess_confirmation_rules() -> None:
    assert assess_confirmation("haan").affirmative
    assert not assess_confirmation("nahi").affirmative
    mixed = assess_confirmation("nahi nahi, theek hai bhej do")  # refusal words + approval
    assert mixed.affirmative and not mixed.strong_refusal
    strong = assess_confirmation("haan, cancel kar do")  # a negated instruction always wins
    assert not strong.affirmative and strong.strong_refusal
    assert not assess_confirmation("ji nahi").affirmative  # bare "ji" is not approval


def test_devanagari_quote_matching_keeps_matras(make_call: Callable) -> None:
    """The old normaliser turned "नहीं" into "नह"; quotes must match whole Devanagari words."""
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 5))
    summary_id = ok(dispatcher.dispatch("get_order_summary"))["summary_id"]
    session.add_turn("retailer", "हाँ, भेज दो।")
    err(_place(dispatcher, summary_id, "भे"), "CONFIRMATION_NOT_RECEIVED")  # word fragment
    ok(_place(dispatcher, summary_id, "हाँ भेज दो"))  # punctuation-insensitive
