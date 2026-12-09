"""CallAgent tool loop on a scripted fake Gemini: no network, real tools, real database."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from google.genai import types

from fakes import (
    ScriptedLLM,
    call,
    call_part,
    declared_tools,
    place_order_with,
    reply,
    say,
    tool_responses,
)
from helpers import PRE_VERIFICATION_TOOLS
from marico_agent.agent.events import EVENT_TYPES, AgentEvent
from marico_agent.agent.llm import LLMRateLimitError, LLMRequest
from marico_agent.agent.runner import FALLBACK_LINES, GOODBYE_LINES, CallAgent
from marico_agent.db.repository import Repository
from marico_agent.domain.errors import CallEndedError
from marico_agent.tools.schemas import OmsOrder

CONFIRM = "Haan ji, Friends Provisions hi hai."

#: R003 at its distributor D001: Saffola Oats 500 g (P009) has 13 units at Rs 152.
ORDER_CONVERSATION: list[tuple[str | None, list[Any]]] = [
    (None, [say("Namaste! Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?")]),
    (CONFIRM, [
        call("confirm_identity", caller_statement=CONFIRM, signature=b"sig-confirm"),
        say("Dhanyavaad! Saffola Oats 500 gram pichhli baar 15 liye the. Kitne bhejun?"),
    ]),
    ("Saffola Oats 500 gram 15 piece bhej do.", [
        call("set_line_quantity", sku_id="P009", quantity_units=15, spoken_quantity="15 piece"),
        say("Maaf kijiye, abhi sirf 13 piece available hain. 13 kar doon?"),
    ]),
    ("Theek hai, 13 kar do. Bas itna hi.", [
        call("set_line_quantity", sku_id="P009", quantity_units=13, spoken_quantity="13 kar do"),
        call("get_order_summary"),
        say("Saffola Oats 500 gram, 13 piece, total 1976 rupaye. Confirm karoon?"),
    ]),
    ("Haan, bhej do.", [
        place_order_with("Haan, bhej do."),
        reply("Order ho gaya, 1976 rupaye. Dhanyavaad!",
              call_part("end_call", signature=b"sig-end", outcome="ORDER_PLACED")),
    ]),
]  # fmt: skip


def _run(make_agent: Callable, conversation: list[tuple[str | None, list[Any]]], **kwargs: Any):
    steps = [step for _, turn_steps in conversation for step in turn_steps]
    agent, llm = make_agent("R003", *steps, **kwargs)
    events: list[AgentEvent] = []
    agent.subscribe(events.append)
    turns = [agent.start() if text is None else agent.respond(text) for text, _ in conversation]
    assert llm.remaining == 0
    return agent, llm, turns, events


def _assert_alternates(request: LLMRequest) -> None:
    roles = [content.role for content in request.contents]
    assert roles[0] == "user"
    assert all(a != b for a, b in zip(roles, roles[1:], strict=False)), roles


# ----------------------------------------------------------------------------- order flow


def test_stock_rejection_retry_read_back_confirmation_and_order(
    make_agent: Callable, repo: Repository
) -> None:
    agent, llm, turns, _ = _run(make_agent, ORDER_CONVERSATION)
    session = agent.session

    # Turn 2: the model asked for 15, the server refused with the live stock figure.
    rejected = turns[2].tool_calls[0]
    assert (rejected.name, rejected.ok, rejected.error_code) == (
        "set_line_quantity", False, "EXCEEDS_STOCK"
    )  # fmt: skip
    sent_back = tool_responses(llm.requests[5])[-1]["response"]
    assert sent_back["error"]["details"]["available"] == 13  # the model saw the real number

    # Turn 3: retry with 13, then the read-back.
    assert [(c.name, c.ok) for c in turns[3].tool_calls] == [
        ("set_line_quantity", True), ("get_order_summary", True)
    ]  # fmt: skip

    # Turn 4: confirmed after the read-back -> order placed, stock decremented atomically.
    assert [(c.name, c.ok) for c in turns[4].tool_calls] == [("place_order", True),
                                                             ("end_call", True)]  # fmt: skip
    assert turns[4].ended and session.outcome == "ORDER_PLACED"
    stored = repo.get_order(session.placed_order_id)
    assert stored["order_value_inr"] == 13 * 152 == 1976
    assert stored["confirmation_utterance"] == "Haan, bhej do."
    assert repo.get_stock("D001", "P009").available_stock_units == 0

    for request in llm.requests:
        _assert_alternates(request)
    with pytest.raises(CallEndedError):
        agent.respond("Hello?")


def test_tools_are_swapped_as_the_call_state_changes(make_agent: Callable) -> None:
    _, llm, _, _ = _run(make_agent, ORDER_CONVERSATION)
    opening, before_confirm, after_confirm = llm.requests[0], llm.requests[1], llm.requests[2]
    assert declared_tools(opening) == declared_tools(before_confirm) == PRE_VERIFICATION_TOOLS
    assert {"set_line_quantity", "place_order", "get_retailer_brief"} <= declared_tools(
        after_confirm
    )
    assert "confirm_identity" not in declared_tools(after_confirm)
    # After place_order the order tools are withdrawn for the rest of the call.
    after_order = llm.requests[-1]
    assert not {"set_line_quantity", "get_order_summary", "place_order"} & declared_tools(
        after_order
    )
    assert "end_call" in declared_tools(after_order)
    assert all(r.allow_tool_calls for r in llm.requests)


def test_thought_signatures_and_model_turns_are_sent_back_unchanged(make_agent: Callable) -> None:
    _, llm, _, _ = _run(make_agent, ORDER_CONVERSATION)
    confirm_reply = llm.replies[1]  # the model's confirm_identity turn
    next_request = llm.requests[2]
    assert any(content is confirm_reply for content in next_request.contents)
    part = confirm_reply.parts[0]
    assert (
        part.function_call.name == "confirm_identity" and part.thought_signature == b"sig-confirm"
    )
    # Every model turn of the call is in the final request, in order, as the same object.
    final_history = llm.requests[-1].contents
    model_turns = [c for c in final_history if c.role == "model"]
    assert model_turns == llm.replies[:-1]


def test_parallel_function_calls_run_in_order_and_answer_in_one_turn(
    make_agent: Callable,
) -> None:
    agent, llm = make_agent(
        "R003",
        say("Namaste!"),
        call("confirm_identity", caller_statement="Haan ji"),
        reply(call_part("set_line_quantity", signature=b"sig-1", call_id="c1", sku_id="P001",
                        quantity_units=6, spoken_quantity="6"),
              call_part("set_line_quantity", call_id="c2", sku_id="P006", quantity_units=5,
                        spoken_quantity="5")),
        say("Parachute 6 aur Saffola Gold 5, aur kuch?"),
    )  # fmt: skip
    agent.start()
    turn = agent.respond("Haan ji")
    assert [c.name for c in turn.tool_calls] == ["confirm_identity", "set_line_quantity",
                                                 "set_line_quantity"]  # fmt: skip
    responses = llm.requests[-1].contents[-1]
    assert responses.role == "user"
    assert [(p.function_response.id, p.function_response.name) for p in responses.parts] == [
        ("c1", "set_line_quantity"), ("c2", "set_line_quantity")
    ]  # fmt: skip
    assert [line.sku_id for line in agent.session.cart.lines] == ["P001", "P006"]


# ----------------------------------------------------------------------------- refusal guard


def test_refusal_after_read_back_never_places_the_order(
    make_agent: Callable, repo: Repository
) -> None:
    conversation = ORDER_CONVERSATION[:4] + [
        ("Nahi, abhi mat bhejo.", [
            place_order_with("Nahi, abhi mat bhejo."),  # a misbehaving model tries anyway
            say("Theek hai, main order abhi nahi bhej raha. Kab bhejun?"),
        ]),
        ("Achha theek hai, haan bhej do.", [
            place_order_with("haan bhej do"),
            reply("Order ho gaya. Dhanyavaad!", call_part("end_call", outcome="ORDER_PLACED")),
        ]),
    ]  # fmt: skip
    agent, llm, turns, events = _run(make_agent, conversation)
    refused = turns[4].tool_calls[0]
    assert (refused.name, refused.ok, refused.error_code) == (
        "place_order", False, "CONFIRMATION_NOT_AFFIRMATIVE"
    )  # fmt: skip
    after_refusal = [e for e in events if e.type == "order_placed"]
    assert len(after_refusal) == 1  # only the second, genuine confirmation
    assert after_refusal[0].payload["order"]["confirmation"]["confirmation_utterance"] == (
        "Achha theek hai, haan bhej do."
    )
    assert repo.count("orders") == 1


# ----------------------------------------------------------------------------- safety nets


def test_step_cap_forces_a_spoken_reply(make_agent: Callable) -> None:
    agent, llm = make_agent(
        "R003",
        say("Namaste!"),
        call("get_cart"),  # unverified: refused, the model keeps calling tools
        call("get_cart"),
        call("get_cart"),  # the last step disallows tools; the model ignores that
        say("Kya main Friends Provisions se baat kar raha hoon?"),
        max_tool_steps=3,
    )
    agent.start()
    turn = agent.respond("Mera cart dikhao")
    assert turn.fallback_reason == "TOOL_STEP_LIMIT"
    assert turn.text == FALLBACK_LINES["Hindi"]
    assert [r.allow_tool_calls for r in llm.requests[1:4]] == [True, True, False]
    assert [c.error_code for c in turn.tool_calls] == ["IDENTITY_NOT_VERIFIED",
                                                       "IDENTITY_NOT_VERIFIED",
                                                       "TOOL_STEP_LIMIT"]  # fmt: skip
    # The history stays valid: every call answered, user/model still alternate.
    next_turn = agent.respond("Haan ji")
    assert next_turn.fallback_reason is None
    _assert_alternates(llm.requests[-1])


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (LLMRateLimitError("429 after retries"), "LLM_ERROR: LLMRateLimitError"),
        (RuntimeError("client bug"), "LLM_ERROR: RuntimeError"),
        (types.Content(role="model", parts=[]), "EMPTY_RESPONSE"),
    ],
)
def test_llm_failure_gives_a_fallback_line_and_the_call_continues(
    make_agent: Callable, failure: Any, reason: str
) -> None:
    agent, llm = make_agent("R003", say("Namaste!"), failure, say("Ji, boliye?"))
    agent.start()
    turn = agent.respond("Hello?")
    assert turn.fallback_reason.startswith(reason) and turn.text == FALLBACK_LINES["Hindi"]
    assert agent.history[-1].role == "model"  # the fallback line keeps the alternation
    assert agent.respond("Haan ji").text == "Ji, boliye?"
    _assert_alternates(llm.requests[-1])


def test_end_call_without_words_gets_one_tool_free_goodbye(make_agent: Callable) -> None:
    agent, llm = make_agent(
        "R003",
        say("Namaste!"),
        call("schedule_callback", reason="BUSY", requested_text="Shaam 5 baje karo",
             requested_after="17:00"),
        call("end_call", outcome="CALLBACK_SCHEDULED"),
        say("Theek hai, shaam 5 baje call karenge. Namaste!"),
    )  # fmt: skip
    agent.start()
    turn = agent.respond("Abhi busy hoon, shaam 5 baje karo.")
    assert turn.ended and turn.text == "Theek hai, shaam 5 baje call karenge. Namaste!"
    goodbye_request = llm.requests[-1]
    assert goodbye_request.allow_tool_calls is False
    assert goodbye_request.tools  # earlier declarations kept so the history stays valid
    assert "has ended" in goodbye_request.system_instruction


def test_tool_call_after_end_is_not_run(make_agent: Callable, repo: Repository) -> None:
    agent, _ = make_agent(
        "R003",
        say("Namaste!"),
        call("end_call", outcome="NOT_INTERESTED"),
        call("record_dnc", caller_statement="Nahi chahiye"),  # ignored: the call is over
    )
    agent.start()
    turn = agent.respond("Nahi chahiye")
    assert turn.ended and turn.fallback_reason == "TOOL_CALL_AFTER_END"
    assert turn.text == GOODBYE_LINES["Hindi"]
    assert repo.get_preferences("R003").do_not_call_flag == "No"


def test_respond_requires_start_and_non_empty_text(make_agent: Callable) -> None:
    agent, _ = make_agent("R003", say("Namaste!"))
    with pytest.raises(RuntimeError):
        agent.respond("Hello")
    agent.start()
    with pytest.raises(RuntimeError):
        agent.start()
    with pytest.raises(ValueError):
        agent.respond("   ")


# ----------------------------------------------------------------------------- events


def test_event_stream_order_and_payloads(make_agent: Callable) -> None:
    agent, _, _, events = _run(make_agent, ORDER_CONVERSATION)
    session = agent.session

    assert events == agent.events.history  # the subscriber saw exactly the history
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    assert {e.call_id for e in events} == {session.call_id}
    assert {e.type for e in events} == set(EVENT_TYPES)
    for event in events:
        assert json.loads(json.dumps(event.to_dict())) == event.to_dict()  # JSON-safe

    # Each tool call is followed by its result, then cart/state/order events, in that order.
    rank = {"tool_result": 0, "cart_update": 1, "state_change": 2, "order_placed": 3}
    for i, event in enumerate(events):
        if event.type != "tool_call":
            continue
        result = events[i + 1]
        assert result.type == "tool_result"
        assert result.payload["name"] == event.payload["name"]
        assert result.payload["call_ref"] == event.payload["call_ref"]
        tail = []
        for follower in events[i + 2 :]:
            if follower.type not in ("cart_update", "state_change", "order_placed"):
                break
            tail.append(rank[follower.type])
        assert tail == sorted(tail) and len(tail) == len(set(tail))

    turns = [e for e in events if e.type == "turn"]
    assert [t.payload["speaker"] for t in turns] == ["agent"] + ["retailer", "agent"] * 4
    assert [t.payload["turn_index"] for t in turns] == list(range(9))
    assert events[-1].type == "turn" and events[-1].payload["speaker"] == "agent"
    assert not any(t.payload.get("fallback") for t in turns)

    identity = next(e for e in events if e.type == "state_change"
                    and "identity_status" in e.payload["changes"])  # fmt: skip
    assert identity.payload["changes"]["identity_status"] == ["UNVERIFIED", "VERIFIED"]
    assert "set_line_quantity" in identity.payload["available_tools"]

    carts = [e.payload for e in events if e.type == "cart_update"]
    assert [c["cart"]["total_units"] for c in carts] == [13]  # the refused 15 changed nothing
    assert carts[0]["cart"]["total_value_inr"] == 1976

    placed = next(e for e in events if e.type == "order_placed").payload
    order = OmsOrder.model_validate(placed["order"])
    assert order.order_id == session.placed_order_id and order.order_value_inr == 1976
    assert placed["inventory_after"] == [
        {"sku_id": "P009", "available_stock_units": 0, "stock_status": "Out of stock"}
    ]
    ended = [e for e in events if e.type == "state_change" and "ended" in e.payload["changes"]]
    assert ended[-1].payload["outcome"] == "ORDER_PLACED"
    assert ended[-1].payload["available_tools"] == []


def test_a_broken_listener_does_not_break_the_call(make_agent: Callable) -> None:
    agent, _ = make_agent("R003", say("Namaste!"))

    def broken(_: AgentEvent) -> None:
        raise RuntimeError("UI crashed")

    seen: list[AgentEvent] = []
    agent.subscribe(broken)
    unsubscribe = agent.subscribe(seen.append)
    assert agent.start().text == "Namaste!"
    assert [e.type for e in seen] == ["turn"]
    unsubscribe()
    assert len(seen) == 1


def test_fallback_turn_event_is_flagged(make_agent: Callable) -> None:
    agent, _ = make_agent("R003", LLMRateLimitError("quota"))
    seen: list[AgentEvent] = []
    agent.subscribe(seen.append)
    agent.start()
    assert seen[-1].payload["fallback"] is True
    assert seen[-1].payload["fallback_reason"].startswith("LLM_ERROR")


def test_the_agent_runs_without_any_network(make_agent: Callable) -> None:
    agent, llm = make_agent("R003", say("Namaste!"))
    assert isinstance(llm, ScriptedLLM) and isinstance(agent, CallAgent)
    agent.start()
    assert llm.requests[0].contents[0].parts[0].text.startswith("[Call connected")
