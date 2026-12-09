"""Phase 3 prompt fixes: stop cues end the pitching, one pitch round plus at most one
cross-sell, and brand names written whole in one script (TTS-safe)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from fakes import call, last_result, say
from helpers import ok, set_qty
from marico_agent.agent.prompts import (
    BRAND_SPELLINGS,
    build_system_prompt,
    latest_stop_cues,
    unapplied_quantities,
)
from marico_agent.db.repository import Repository
from marico_agent.domain.quantity import check_spoken_quantity, spoken_numbers
from marico_agent.tools.catalog import match_skus
from marico_agent.voice.language import mixed_script_words


def prompt_for(call: tuple) -> str:
    session, dispatcher = call
    return build_system_prompt(session, dispatcher.ctx.private)


# ----------------------------------------------------------------------------- stop cues


def test_order_procedure_pitches_once_and_cross_sells_at_most_once(make_call: Callable) -> None:
    text = prompt_for(make_call("R003"))
    assert "Pitch once" in text and "only replenishment round" in text
    assert "never repeat a suggestion they declined or ignored" in text
    assert "at most one suggestion per call" in text
    assert "Skip it if they used a stop cue" in text
    for cue in ("'bas'", "'itna hi'", "'aur kuch nahi'", "'that's all'", "'order confirm kar do'"):
        assert cue in text
    assert "stop suggesting products immediately" in text
    assert "Also due (mention only if they ask what else they need):" in text


@pytest.mark.parametrize(
    "utterance",
    [
        "Bas, itna hi.",
        "Aur kuch nahi chahiye.",
        "That's all.",
        "Order confirm kar do.",
        "बस इतना ही।",
        "और कुछ नहीं।",
    ],
)
def test_stop_cues_are_detected_in_the_latest_retailer_turn(
    make_call: Callable, utterance: str
) -> None:
    session, _ = make_call("R003")
    session.add_turn("agent", "Aur kuch chahiye?")
    session.add_turn("retailer", utterance)
    assert latest_stop_cues(session)


@pytest.mark.parametrize(
    "utterance",
    ["Parachute 500 ml ke 10 piece bhej do.", "Haan ji, boliye.", "Basmati nahi rakhta."],
)
def test_ordinary_lines_are_not_stop_cues(make_call: Callable, utterance: str) -> None:
    session, _ = make_call("R003")
    session.add_turn("retailer", utterance)
    assert latest_stop_cues(session) == []


def test_stop_cue_with_items_in_the_cart_demands_the_read_back_now(make_call: Callable) -> None:
    session, dispatcher = call = make_call("R003")
    session.add_turn("agent", "Saffola Oats kitne bhejun?")
    session.add_turn("retailer", "5 piece bhej do.")
    ok(set_qty(dispatcher, "P009", 5, "5 piece"))
    session.add_turn("agent", "Aur kuch?")
    session.add_turn("retailer", "Bas itna hi, aur kuch nahi.")

    text = prompt_for(call)
    assert "STOP CUE: the retailer just said" in text
    assert "'bas itna'" in text or "'bas'" in text
    assert "call get_order_summary now" in text and "(no cross-sell)" in text


def test_stop_cue_with_an_empty_cart_asks_instead_of_pitching(make_call: Callable) -> None:
    session, _ = call = make_call("R003")
    session.add_turn("agent", "Parachute bhejun?")
    session.add_turn("retailer", "Bas, aur kuch nahi.")
    text = prompt_for(call)
    assert "do not suggest any product" in text
    assert "STOP CUE" not in text


def test_no_nudge_without_a_cue_or_once_the_read_back_is_pending(make_call: Callable) -> None:
    session, dispatcher = call = make_call("R003")
    session.add_turn("agent", "Saffola Oats kitne bhejun?")
    session.add_turn("retailer", "5 piece bhej do.")
    ok(set_qty(dispatcher, "P009", 5, "5 piece"))
    assert "STOP CUE" not in prompt_for(call)

    ok(dispatcher.dispatch("get_order_summary", {}))
    session.add_turn("agent", "Saffola Oats 5 piece, 760 rupaye. Confirm karoon?")
    session.add_turn("retailer", "Bas itna hi.")
    assert "STOP CUE" not in prompt_for(call)  # already reading back: just await a yes


# ----------------------------------------------------------------------------- brand spelling


def test_verified_prompt_forbids_mixed_script_words_and_lists_every_brand(
    make_call: Callable,
) -> None:
    text = prompt_for(make_call("R003"))
    assert "Never mix scripts inside one word" in text
    assert '"मारico"' in text  # the exact counter-example from the review
    for latin, native in BRAND_SPELLINGS:
        assert f"{latin} / {native}" in text
    assert BRAND_SPELLINGS[0] == ("Marico", "मैरिको")


def test_unverified_prompt_keeps_the_rule_but_names_only_marico(make_call: Callable) -> None:
    text = prompt_for(make_call("R003", verified=False))
    assert "Never mix scripts inside one word" in text
    assert "Marico / मैरिको" in text
    for latin, native in BRAND_SPELLINGS[1:]:  # brand names would hint at purchase history
        assert latin not in text and native not in text


def test_ended_prompt_keeps_the_script_rule(make_call: Callable) -> None:
    session, dispatcher = call = make_call("R003")
    session.add_turn("retailer", "Abhi kuch nahi chahiye.")
    ok(dispatcher.dispatch("end_call", {"outcome": "NOT_INTERESTED"}))
    assert session.ended
    assert "Never mix scripts inside one word" in prompt_for(call)


def test_brand_spellings_are_each_in_a_single_script() -> None:
    for latin, native in BRAND_SPELLINGS:
        assert mixed_script_words(latin) == mixed_script_words(native) == []


# ----------------------------------------------------------------------------- Hindi STT output


@pytest.mark.parametrize(
    ("spoken", "status", "sku_ids"),
    [
        ("पैराशूट 500 एमएल", "EXACT", ["P001"]),
        ("सफ़ोला गोल्ड", "AMBIGUOUS", ["P006", "P007"]),
        ("सेट वेट जेल", "EXACT", ["P014"]),
    ],
)
def test_devanagari_transcripts_resolve_to_skus(
    repo: Repository, spoken: str, status: str, sku_ids: list[str]
) -> None:
    """Sarvam returns Hindi in Devanagari, so the catalogue must match it too."""
    match = match_skus(spoken, repo.products_by_sku())
    assert match.status == status
    assert sorted(match.sku_ids) == sku_ids


# ----------------------------------------------------------------------------- quantity first
# Live regression (Phase 3 voice test): with 6 x P009 in the cart the retailer said
# "ठीक है, थर्टीन कर दो बस।" and the agent read back 6, because the stop cue won over the
# quantity change. A change in the same turn as a stop cue must be applied first.

LIVE_LINE = "ठीक है, थर्टीन कर दो बस।"


def _cart_with_six(make_call: Callable) -> tuple:
    session, dispatcher = call = make_call("R003")
    session.add_turn("agent", "Saffola Oats kitne bhejun?")
    session.add_turn("retailer", "Saffola Oats 6 piece bhej do.")
    ok(set_qty(dispatcher, "P009", 6, "6 piece"))
    session.add_turn("agent", "Saffola Oats 6 piece add kar diye. Aur kuch?")
    return call


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        (LIVE_LINE, [13]),
        ("फिफ्टीन पीस भेज दो", [15]),
        ("टेन कर दो, बस इतना ही", [10]),
        ("Parachute 500 ml ke 10 piece bhej do", [10]),  # 500 ml is the pack, not a count
        ("Haan, bhej do.", []),  # imperative "do", not 2
        ("Shaam 5 baje ke baad call karna.", []),  # a time
        ("Total 1976 rupaye theek hai.", []),  # a price
    ],
)
def test_spoken_numbers_reads_english_number_words_in_devanagari(
    text: str, numbers: list[int]
) -> None:
    assert spoken_numbers(text) == numbers


def test_transliterated_numbers_make_a_quantity_explicit() -> None:
    check_spoken_quantity("थर्टीन कर दो", 13, "500 g")  # accepted as an explicit number
    with pytest.raises(Exception) as caught:
        check_spoken_quantity("फाइव और", 5, "500 g")  # "five more": relative to the cart
    assert getattr(caught.value, "code", None) == "QUANTITY_NOT_EXPLICIT"


def test_order_procedure_applies_the_quantity_before_the_summary(make_call: Callable) -> None:
    text = prompt_for(make_call("R003"))
    assert (
        "ALWAYS call set_line_quantity for it first, and only then call get_order_summary" in text
    )
    assert "'ठीक है, थर्टीन कर दो बस' = set it to 13" in text
    assert "थर्टीन = 13" in text and "फिफ्टीन = 15" in text


def test_quantity_with_a_stop_cue_is_applied_before_the_read_back(make_call: Callable) -> None:
    session, dispatcher = call = _cart_with_six(make_call)
    session.add_turn("retailer", LIVE_LINE)
    assert latest_stop_cues(session) and unapplied_quantities(session) == [13]

    before = prompt_for(call)
    assert "QUANTITY FIRST: the retailer's latest turn gives a quantity (13)" in before
    assert "call set_line_quantity for it now, before anything else" in before
    assert "only then call get_order_summary" in before
    assert "Apply every quantity from that same sentence with set_line_quantity first" in before
    assert "call get_order_summary now" not in before

    ok(set_qty(dispatcher, "P009", 13, "थर्टीन कर दो"))  # same turn, next model step
    after = prompt_for(call)
    assert "QUANTITY FIRST" not in after
    assert "call get_order_summary now" in after


def test_agent_turn_sets_thirteen_then_reads_back_thirteen(make_agent: Callable) -> None:
    confirm = "Haan ji, Friends Provisions hi hai."
    agent, llm = make_agent(
        "R003",
        say("Namaste! Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?"),
        call("confirm_identity", caller_statement=confirm),
        say("Dhanyavaad! Saffola Oats kitne bhejun?"),
        call("set_line_quantity", sku_id="P009", quantity_units=6, spoken_quantity="6 piece"),
        say("Saffola Oats 6 piece. Aur kuch?"),
        call("set_line_quantity", sku_id="P009", quantity_units=13, spoken_quantity="थर्टीन कर दो"),
        call("get_order_summary"),
        say("Saffola Oats 500 gram, 13 piece, total 1976 rupaye. Confirm karoon?"),
    )
    agent.start()
    agent.respond(confirm)
    agent.respond("Saffola Oats 6 piece bhej do.")
    turn = agent.respond(LIVE_LINE)

    assert [(c.name, c.ok) for c in turn.tool_calls] == [
        ("set_line_quantity", True), ("get_order_summary", True)
    ]  # fmt: skip
    first_step, second_step, last_step = llm.requests[-3:]
    assert "QUANTITY FIRST" in first_step.system_instruction
    assert "QUANTITY FIRST" not in second_step.system_instruction
    assert "call get_order_summary now" in second_step.system_instruction
    summary = last_result(last_step, "get_order_summary")
    assert [(line["sku_id"], line["quantity_units"]) for line in summary["lines"]] == [("P009", 13)]
    assert summary["total_value_inr"] == 13 * 152 == 1976


def test_a_correction_after_the_read_back_is_applied_before_placing(make_call: Callable) -> None:
    session, dispatcher = call = _cart_with_six(make_call)
    session.add_turn("retailer", "Bas itna hi.")
    ok(dispatcher.dispatch("get_order_summary", {}))
    session.add_turn("agent", "Saffola Oats 6 piece, 912 rupaye. Confirm karoon?")
    session.add_turn("retailer", "Nahi, 10 kar do.")  # CS17-style correction, no stop cue
    text = prompt_for(call)
    assert "QUANTITY FIRST: the retailer's latest turn gives a quantity (10)" in text
    assert "read the order back again before placing it" in text


def test_no_quantity_nudge_when_the_number_is_already_in_the_cart(make_call: Callable) -> None:
    session, _ = call = _cart_with_six(make_call)
    session.add_turn("retailer", "Haan, 6 hi theek hai, bas.")
    assert unapplied_quantities(session) == []
    text = prompt_for(call)
    assert "QUANTITY FIRST" not in text and "call get_order_summary now" in text
