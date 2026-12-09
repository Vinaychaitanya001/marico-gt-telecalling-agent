"""CS15 end to end through the agent: what the model can see before and after verification."""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from fakes import call, call_part, declared_tools, reply, say, tool_responses
from helpers import PRE_VERIFICATION_TOOLS, PRIVATE_TOOLS
from marico_agent.agent.llm import LLMRequest
from marico_agent.db.repository import Repository

#: Facts about R003 that only the verified brief contains.
R003_PRIVATE_MARKERS = [
    "Saffola", "Parachute", "Nihar", "Set Wet", "Livon", "Oats", "4813", "Mini-mart",
    "Medium segment", "D001", "last order", "suggested", "in stock", "Rs ", "Cross-sell",
    "Preferred brands", "R003",
]  # fmt: skip
SKU_ID = re.compile(r"\bP\d{3}\b")


def _leaks(text: str) -> list[str]:
    found = [marker for marker in R003_PRIVATE_MARKERS if marker in text]
    return found + SKU_ID.findall(text)


def _visible_to_model(request: LLMRequest) -> str:
    """What the server gives the model: system prompt, user turns (retailer words and tool
    results) and tool declarations. The model's own turns are excluded: a hallucinated
    `sku_id="P001"` in its function call is not data we disclosed."""
    history = json.dumps(
        [c.model_dump(mode="json", exclude_none=True) for c in request.contents if c.role == "user"]
    )
    tools = json.dumps([t.model_dump(mode="json", exclude_none=True) for t in request.tools or []])
    return "\n".join([request.system_instruction, history, tools])


def test_unverified_prompt_has_only_store_city_and_language(make_agent: Callable) -> None:
    agent, llm = make_agent("R003", say("Namaste! Kya Friends Provisions se baat ho rahi hai?"))
    agent.start()
    request = llm.requests[0]
    prompt = request.system_instruction
    assert "Friends Provisions" in prompt and "Delhi" in prompt and "Hindi" in prompt
    assert "NOT confirmed" in prompt
    assert _leaks(prompt) == []
    assert declared_tools(request) == PRE_VERIFICATION_TOOLS
    assert _leaks(_visible_to_model(request)) == []


def test_private_data_stays_locked_until_identity_is_confirmed(
    make_agent: Callable, repo: Repository
) -> None:
    agent, llm = make_agent(
        "R003",
        say("Namaste! Kya Friends Provisions se baat ho rahi hai?"),
        # A curious caller asks first; a misbehaving model tries private tools anyway.
        call("get_retailer_brief"),
        call("set_line_quantity", sku_id="P001", quantity_units=5, spoken_quantity="5"),
        say("Pehle bata dijiye, kya main Friends Provisions se baat kar raha hoon?"),
        # Now the caller confirms.
        call("confirm_identity", caller_statement="Haan ji, main hi hoon."),
        say("Dhanyavaad! Saffola Oats ka order lena hai?"),
    )
    agent.start()
    first = agent.respond("Pichhli baar maine kya order kiya tha?")
    assert [c.error_code for c in first.tool_calls] == ["IDENTITY_NOT_VERIFIED",
                                                        "IDENTITY_NOT_VERIFIED"]  # fmt: skip
    assert agent.session.cart.is_empty
    for request in llm.requests[:4]:  # every request made before verification
        assert _leaks(_visible_to_model(request)) == [], request.system_instruction
        assert not declared_tools(request) & PRIVATE_TOOLS
    denied = [
        e for e in repo.audit_events(agent.session.call_id) if e["event_type"] == "ACCESS_DENIED"
    ]
    assert len(denied) == 2

    agent.respond("Haan ji, main hi hoon.")
    before_tool, after_tool = llm.requests[4], llm.requests[5]
    assert "NOT confirmed" in before_tool.system_instruction  # same turn, before the tool ran
    unlocked = after_tool.system_instruction
    assert "identity CONFIRMED" in unlocked
    assert "P009 Saffola Oats 500 g" in unlocked and "Livon Serum" in unlocked  # brief injected
    assert declared_tools(after_tool) >= PRIVATE_TOOLS


def test_model_cannot_confirm_identity_on_its_own(make_agent: Callable) -> None:
    """Calling confirm_identity before the caller says anything is refused."""
    agent, llm = make_agent(
        "R003",
        reply("Namaste!", call_part("confirm_identity", caller_statement="Haan ji")),
        say("Kya Friends Provisions se baat ho rahi hai?"),
    )
    turn = agent.start()
    assert [(c.name, c.error_code) for c in turn.tool_calls] == [
        ("confirm_identity", "STATEMENT_NOT_HEARD")
    ]
    assert not agent.session.is_verified
    assert "NOT confirmed" in llm.requests[-1].system_instruction
    assert _leaks(_visible_to_model(llm.requests[-1])) == []


def test_wrong_party_ends_cleanly_without_sharing_anything(
    make_agent: Callable, repo: Repository
) -> None:
    words = "Nahi, yeh Sharma General Store hai. Galat number."
    agent, llm = make_agent(
        "R003",
        say("Namaste! Kya Friends Provisions se baat ho rahi hai?"),
        call("report_wrong_party", caller_statement=words),
        reply("Maaf kijiye, galat number lag gaya. Namaste!",
              call_part("end_call", outcome="WRONG_PARTY")),
    )  # fmt: skip
    agent.start()
    turn = agent.respond(words)
    assert turn.ended and turn.text == "Maaf kijiye, galat number lag gaya. Namaste!"
    assert [(c.name, c.ok) for c in turn.tool_calls] == [("report_wrong_party", True),
                                                         ("end_call", True)]  # fmt: skip
    session = agent.session
    assert str(session.identity_status) == "WRONG_PARTY" and session.outcome == "WRONG_PARTY"
    row = repo.conn.execute(
        "SELECT identity_status, outcome FROM call_sessions WHERE call_id = ?", (session.call_id,)
    ).fetchone()
    assert tuple(row) == ("WRONG_PARTY", "WRONG_PARTY")
    for request in llm.requests:
        assert _leaks(_visible_to_model(request)) == []
    assert "WRONG PARTY" in llm.requests[-1].system_instruction
    assert declared_tools(llm.requests[-1]) == {"schedule_callback", "record_dnc", "end_call"}
    states = [e.payload["changes"] for e in agent.events.history if e.type == "state_change"]
    assert states[0] == {"identity_status": ["UNVERIFIED", "WRONG_PARTY"]}
    assert all("VERIFIED" not in json.dumps(s).replace("UNVERIFIED", "") for s in states)


def test_wrong_party_after_verification_locks_the_brief_again(make_agent: Callable) -> None:
    agent, llm = make_agent(
        "R003",
        say("Namaste! Kya Friends Provisions se baat ho rahi hai?"),
        call("confirm_identity", caller_statement="Haan ji"),
        call("set_line_quantity", sku_id="P001", quantity_units=5, spoken_quantity="5"),
        say("Parachute 500 ml, 5 piece. Aur kuch?"),
        call("report_wrong_party", caller_statement="Main to sirf helper hoon, malik bahar hain"),
        say("Koi baat nahi, main baad mein call karunga. Namaste!"),
    )
    agent.start()
    agent.respond("Haan ji, Parachute 500 ml 5 bhej do")
    assert not agent.session.cart.is_empty
    agent.respond("Main to sirf helper hoon, malik bahar hain")
    assert agent.session.cart.is_empty  # VERIFIED -> WRONG_PARTY clears the cart
    last = llm.requests[-1]
    assert "WRONG PARTY" in last.system_instruction
    assert _leaks(last.system_instruction) == []
    assert not declared_tools(last) & PRIVATE_TOOLS


def test_assamese_retailer_gets_hindi_voice_instructions(make_agent: Callable) -> None:
    agent, llm = make_agent("R020", say("Namaste! Kya National Agency se baat ho rahi hai?"))
    agent.start()
    prompt = llm.requests[0].system_instruction
    assert "National Agency" in prompt and "Guwahati" in prompt
    assert "prefers Assamese, which the voice cannot speak" in prompt
    assert "open in Hindi" in prompt
    assert agent.session.tts_fallback_applied and agent.session.tts_language_code == "hi-IN"


def test_tool_results_sent_to_the_model_before_verification_are_errors_only(
    make_agent: Callable,
) -> None:
    agent, llm = make_agent(
        "R003", say("Namaste!"), call("check_stock", sku_id="P009"), say("Kaun bol raha hai?")
    )
    agent.start()
    agent.respond("Saffola Oats ka stock kitna hai?")
    (response,) = [r["response"] for r in tool_responses(llm.requests[-1])]
    assert response["ok"] is False and response["error"]["code"] == "IDENTITY_NOT_VERIFIED"
    assert "result" not in response and _leaks(json.dumps(response)) == []
