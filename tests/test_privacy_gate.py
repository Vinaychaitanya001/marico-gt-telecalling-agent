"""CS15 privacy gate (three layers), CS16 Do-Not-Call, and TTS fallback metadata."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from helpers import PRE_VERIFICATION_TOOLS, PRIVATE_TOOLS, err, ok, set_qty, window_start
from marico_agent.calls import opening_context, start_call
from marico_agent.db.repository import Repository
from marico_agent.domain.errors import DoNotCallError, IdentityNotVerifiedError
from marico_agent.engine.brief import generate_brief
from marico_agent.engine.eligibility import evaluate_retailer
from marico_agent.tools import catalog, identity, order
from marico_agent.tools.schemas import NoInput, ResolveSkuInput, SetLineQuantityInput

SAMPLE_ARGS = {
    "resolve_sku": {"query": "Parachute 500 ml"},
    "check_stock": {"sku_id": "P001"},
    "get_product_info": {"sku_id": "P001"},
    "set_line_quantity": {"sku_id": "P001", "quantity_units": 2, "spoken_quantity": "2"},
    "remove_line": {"sku_id": "P001"},
    "place_order": {"summary_id": "SUM-000000000000", "confirmation_utterance": "haan"},
    "record_complaint": {"complaint_type": "OTHER", "description": "x"},
    "record_market_insight": {"insight_type": "OTHER", "description": "x"},
}


def test_layer1_opening_context_holds_no_private_data(make_call: Callable) -> None:
    session, _ = make_call(verified=False)
    context = opening_context(session)
    assert set(context) == {"store_name", "city", "language", "opening_line_hint"}
    assert context["store_name"] == "Friends Provisions" and context["city"] == "Delhi"
    text = json.dumps(context)
    for forbidden in ("P0", "D001", "purchase", "last_order", "stock", "1000", "4813"):
        assert forbidden not in text


def test_layer2_only_safe_tools_offered_before_verification(make_call: Callable) -> None:
    _, dispatcher = make_call(verified=False)
    assert set(dispatcher.available_tool_names()) == PRE_VERIFICATION_TOOLS
    offered = {d["name"] for d in dispatcher.tool_definitions()}
    assert offered == PRE_VERIFICATION_TOOLS and not offered & PRIVATE_TOOLS


@pytest.mark.parametrize("tool", sorted(PRIVATE_TOOLS))
def test_layer2_private_tools_refused_before_verification(
    make_call: Callable, repo: Repository, tool: str
) -> None:
    session, dispatcher = make_call(verified=False)
    error = err(dispatcher.dispatch(tool, SAMPLE_ARGS.get(tool, {})), "IDENTITY_NOT_VERIFIED")
    assert "Do not share" in error["message"]
    denied = [e for e in repo.audit_events(session.call_id) if e["event_type"] == "ACCESS_DENIED"]
    assert [e["tool_name"] for e in denied] == [tool]


def test_layer3_data_access_refuses_even_if_dispatcher_is_bypassed(
    make_call: Callable, repo: Repository
) -> None:
    session, dispatcher = make_call(verified=False)
    ctx = dispatcher.ctx
    with pytest.raises(IdentityNotVerifiedError):
        identity.get_retailer_brief(ctx, NoInput())
    with pytest.raises(IdentityNotVerifiedError):
        catalog.resolve_sku(ctx, ResolveSkuInput(query="Parachute"))
    with pytest.raises(IdentityNotVerifiedError):
        order.set_line_quantity(
            ctx, SetLineQuantityInput(sku_id="P001", quantity_units=1, spoken_quantity="1")
        )
    events = [e["event_type"] for e in repo.audit_events(session.call_id)]
    assert events.count("ACCESS_DENIED_DATA_LAYER") == 3


def test_verification_unlocks_brief(make_call: Callable) -> None:
    session, dispatcher = make_call()
    assert set(dispatcher.available_tool_names()) >= PRIVATE_TOOLS
    assert "confirm_identity" not in dispatcher.available_tool_names()
    brief = ok(dispatcher.dispatch("get_retailer_brief"))
    assert brief["retailer"]["retailer_id"] == "R003"
    assert len(brief["replenishment"]) == 10


def test_wrong_party_is_terminal(make_call: Callable) -> None:
    session, dispatcher = make_call(verified=False)
    ok(dispatcher.dispatch("report_wrong_party", {"caller_statement": "Galat number hai."}))
    assert set(dispatcher.available_tool_names()) == {"schedule_callback", "record_dnc", "end_call"}
    err(dispatcher.dispatch("confirm_identity", {"caller_statement": "Haan"}), "TOOL_NOT_AVAILABLE")
    err(dispatcher.dispatch("get_retailer_brief"), "IDENTITY_NOT_VERIFIED")
    ok(dispatcher.dispatch("end_call", {"outcome": "WRONG_PARTY"}))
    assert dispatcher.available_tool_names() == []


def test_wrong_party_after_verification_revokes_access_and_clears_cart(
    make_call: Callable,
) -> None:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 5))
    ok(dispatcher.dispatch("report_wrong_party", {"caller_statement": "Main sirf helper hoon."}))
    assert session.cart.is_empty
    err(dispatcher.dispatch("get_cart"), "IDENTITY_NOT_VERIFIED")


def test_assamese_retailer_gets_hindi_tts_everywhere(repo: Repository) -> None:
    brief = generate_brief(repo, "R020")
    assert brief.language.preferred_language == "Assamese"
    assert brief.language.stt_language_code == "as-IN"
    assert (brief.language.tts_language, brief.language.tts_fallback_applied) == ("Hindi", True)

    session = start_call(repo, "R020", simulated_time=window_start(repo, "R020"))
    assert session.tts_language == "Hindi" and session.tts_fallback_applied
    row = repo.conn.execute(
        "SELECT tts_language, tts_fallback_applied FROM call_sessions WHERE call_id = ?",
        (session.call_id,),
    ).fetchone()
    assert tuple(row) == ("Hindi", 1)
    started = repo.audit_events(session.call_id)[0]
    assert started["event_type"] == "SESSION_STARTED"
    assert json.loads(started["session_json"])["tts_fallback_applied"] is True


def test_supported_language_has_no_fallback(repo: Repository) -> None:
    for retailer_id, language in [("R003", "Hindi"), ("R010", "Tamil")]:
        plan = generate_brief(repo, retailer_id).language
        assert plan.tts_language == language and not plan.tts_fallback_applied


def test_cs16_do_not_call_request_persists(make_call: Callable, repo: Repository) -> None:
    session, dispatcher = make_call(verified=False)
    # The LLM cannot invent a DNC request: the words must be in a retailer turn first.
    err(
        dispatcher.dispatch("record_dnc", {"caller_statement": "Dobara call mat karna."}),
        "STATEMENT_NOT_HEARD",
    )
    assert repo.get_preferences("R003").do_not_call_flag == "No"
    session.add_turn("retailer", "Dobara call mat karna.")
    ok(dispatcher.dispatch("record_dnc", {"caller_statement": "Dobara call mat karna."}))
    assert repo.get_preferences("R003").do_not_call_flag == "Yes"
    assert repo.count("dnc_events") == 1
    assert "DO_NOT_CALL" in evaluate_retailer(repo, "R003", "16:00").reasons
    with pytest.raises(DoNotCallError):
        start_call(repo, "R003", simulated_time="16:00")


def test_unknown_tool_is_rejected(make_call: Callable) -> None:
    _, dispatcher = make_call()
    err(dispatcher.dispatch("apply_discount", {"percent": 10}), "UNKNOWN_TOOL")
