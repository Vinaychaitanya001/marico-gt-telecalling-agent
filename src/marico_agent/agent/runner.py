"""`CallAgent`: one outbound call, turn by turn, with server-side tools.

Per retailer turn:

1. The words go into the session transcript (`place_order`/`confirm_identity` quote them)
   and the model history.
2. Up to `max_tool_steps` model calls. Before each call the system prompt and tool list are
   rebuilt from the session: unverified tools and prompt until `confirm_identity` succeeds,
   then the verified set with the brief, with order tools withdrawn once the order is placed.
   The last step disables tool calls so the model has to speak.
3. Function calls run through `ToolDispatcher` (validation, privacy gate, audit). The
   model's reply is appended to the history unchanged, keeping Gemini 3 thought signatures.
4. If the model fails (rate limit, outage, empty reply) or ignores the step limit, the
   retailer hears a short fallback line, and the history still alternates user/model so the
   next turn is a valid request.

Every step is emitted on an `EventBus` (see agent.events) for the CLI and the Phase 3 UI.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from google.genai import types

from marico_agent.agent.events import AgentEvent, EventBus, json_safe
from marico_agent.agent.gemini_schemas import to_gemini_tool
from marico_agent.agent.llm import LLMClient, LLMError, LLMRequest
from marico_agent.agent.prompts import OPENING_CUE, build_system_prompt
from marico_agent.config import DEFAULT_AGENT_MAX_TOOL_STEPS
from marico_agent.db.repository import Repository
from marico_agent.domain.errors import CallEndedError
from marico_agent.domain.session import CallSession, Turn
from marico_agent.tools.registry import ToolDispatcher

log = logging.getLogger(__name__)

FALLBACK_LINES = {
    "Hindi": "Maaf kijiye, main theek se samajh nahi paaya. Kya aap ek baar phir bata sakte hain?",
    "English": "Sorry, I didn't catch that. Could you please say it once more?",
}
GOODBYE_LINES = {
    "Hindi": "Aapke samay ke liye dhanyavaad. Namaste!",
    "English": "Thank you for your time. Goodbye!",
}
STEP_LIMIT_ERROR = {
    "code": "TOOL_STEP_LIMIT",
    "message": "Too many tool calls in one turn; this call was not run. Reply to the retailer.",
    "details": {},
}


@dataclass(frozen=True)
class ToolCallRecord:
    step: int
    name: str
    arguments: dict[str, Any]
    ok: bool
    error_code: str | None


@dataclass(frozen=True)
class AgentTurn:
    """What the agent said in one turn, and what it did to get there."""

    text: str
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    ended: bool = False
    fallback_reason: str | None = None


class CallAgent:
    def __init__(
        self,
        repo: Repository,
        session: CallSession,
        llm: LLMClient,
        *,
        max_tool_steps: int = DEFAULT_AGENT_MAX_TOOL_STEPS,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if max_tool_steps < 2:
            raise ValueError("max_tool_steps must allow at least one tool round and a reply")
        self.repo = repo
        self.session = session
        self.llm = llm
        self.max_tool_steps = max_tool_steps
        self.dispatcher = ToolDispatcher(repo, session)
        self.events = EventBus(session.call_id, clock or session.clock)
        self.history: list[types.Content] = []
        self._started = False
        self._last_tool: types.Tool | None = None

    # ------------------------------------------------------------------ public API

    def subscribe(self, listener: Callable[[AgentEvent], None]) -> Callable[[], None]:
        return self.events.subscribe(listener)

    def system_prompt(self) -> str:
        return build_system_prompt(self.session, self.dispatcher.ctx.private)

    def start(self) -> AgentTurn:
        """The agent's opening line (the model speaks first on an outbound call)."""
        if self._started:
            raise RuntimeError("the call has already started")
        self._started = True
        self.history.append(_user_text(OPENING_CUE))
        return self._run_turn()

    def respond(self, retailer_text: str) -> AgentTurn:
        """Feed one retailer utterance; returns the agent's reply."""
        if not self._started:
            raise RuntimeError("call start() before respond()")
        if self.session.ended:
            raise CallEndedError("The call has ended.", outcome=self.session.outcome)
        text = retailer_text.strip()
        if not text:
            raise ValueError("empty retailer utterance")
        self._emit_turn(self.session.add_turn("retailer", text))
        self.history.append(_user_text(text))
        return self._run_turn()

    # ------------------------------------------------------------------ turn loop

    def _run_turn(self) -> AgentTurn:
        spoken: list[str] = []
        records: list[ToolCallRecord] = []
        fallback_reason: str | None = None
        goodbye_requested = False

        for step in range(1, self.max_tool_steps + 1):
            last_step = step == self.max_tool_steps
            allow_tools = not last_step and not self.session.ended
            try:
                content = self.llm.generate(self._request(allow_tools))
            except LLMError as exc:
                log.warning("LLM failed: %s", exc)
                fallback_reason = f"LLM_ERROR: {type(exc).__name__}: {exc}"
                break
            except Exception as exc:  # a client bug must not drop the call
                log.exception("LLM client raised")
                fallback_reason = f"LLM_ERROR: {type(exc).__name__}"
                break

            if not content.parts:
                fallback_reason = "EMPTY_RESPONSE"
                break
            self.history.append(content)  # verbatim: keeps Gemini 3 thought signatures
            text = _spoken_text(content)
            if text:
                spoken.append(text)
            calls = [part.function_call for part in content.parts if part.function_call]
            if not calls:
                break

            responses = [self._execute(call, step, records, allowed=allow_tools) for call in calls]
            self.history.append(types.Content(role="user", parts=responses))

            if not allow_tools:  # the model called tools when it was told to speak
                fallback_reason = "TOOL_CALL_AFTER_END" if self.session.ended else "TOOL_STEP_LIMIT"
                break
            if self.session.ended:
                if spoken or goodbye_requested:
                    break
                goodbye_requested = True  # one tool-free call for the goodbye line
        else:
            fallback_reason = fallback_reason or "TOOL_STEP_LIMIT"

        if not spoken or fallback_reason:
            line = self._fallback_line(ended=self.session.ended)
            spoken.append(line)
            if self.history and self.history[-1].role == "user":
                # keep user/model alternation for the next request
                self.history.append(types.Content(role="model", parts=[types.Part(text=line)]))
            fallback_reason = fallback_reason or "EMPTY_RESPONSE"

        reply = " ".join(spoken).strip()
        self._emit_turn(self.session.add_turn("agent", reply), fallback_reason=fallback_reason)
        return AgentTurn(text=reply, tool_calls=records, ended=self.session.ended,
                         fallback_reason=fallback_reason)  # fmt: skip

    def _request(self, allow_tools: bool) -> LLMRequest:
        tool = to_gemini_tool(self.dispatcher.tool_definitions())
        if tool is None:
            # No tools are available (call ended). If earlier turns used tools, keep their
            # declarations so the history stays valid, but forbid new calls.
            tool, allow_tools = self._last_tool, False
        else:
            self._last_tool = tool
        return LLMRequest(
            contents=list(self.history),
            system_instruction=self.system_prompt(),
            tools=[tool] if tool is not None else None,
            allow_tool_calls=allow_tools and tool is not None,
        )

    # ------------------------------------------------------------------ tools and events

    def _execute(
        self,
        call: types.FunctionCall,
        step: int,
        records: list[ToolCallRecord],
        *,
        allowed: bool,
    ) -> types.Part:
        name = call.name or ""
        arguments = json_safe(dict(call.args or {}))
        self.events.emit("tool_call", {"step": step, "call_ref": call.id, "name": name,
                                       "arguments": arguments})  # fmt: skip
        before = self._state()
        if allowed:
            response = json_safe(self.dispatcher.dispatch(name, arguments))
        else:
            response = {"ok": False, "tool": name, "error": STEP_LIMIT_ERROR}
        outcome_key = "result" if response["ok"] else "error"
        self.events.emit("tool_result", {"step": step, "call_ref": call.id, "name": name,
                                         "ok": response["ok"],
                                         outcome_key: response[outcome_key]})  # fmt: skip
        self._emit_changes(before, name, response)
        records.append(
            ToolCallRecord(
                step=step,
                name=name,
                arguments=arguments,
                ok=response["ok"],
                error_code=None if response["ok"] else response["error"]["code"],
            )
        )
        return types.Part.from_function_response(name=name, response=response, id=call.id)

    def _state(self) -> dict[str, Any]:
        s = self.session
        return {
            "identity_status": str(s.identity_status),
            "confirmation_state": str(s.confirmation_state),
            "ended": s.ended,
            "cart_version": s.cart.version,
        }

    def _emit_changes(self, before: dict[str, Any], name: str, response: dict[str, Any]) -> None:
        after = self._state()
        session = self.session
        if after["cart_version"] != before["cart_version"]:
            self.events.emit(
                "cart_update",
                {
                    "cart": session.cart.snapshot(),
                    "confirmation_state": after["confirmation_state"],
                    "pending_summary_id": session.pending_summary_id,
                },
            )
        changes = {
            key: [before[key], after[key]]
            for key in ("identity_status", "confirmation_state", "ended")
            if before[key] != after[key]
        }
        if changes:
            self.events.emit(
                "state_change",
                {
                    "changes": changes,
                    "session": session.metadata(),
                    "outcome": session.outcome,
                    "available_tools": self.dispatcher.available_tool_names(),
                },
            )
        if name == "place_order" and response["ok"]:
            result = response["result"]
            self.events.emit(
                "order_placed",
                {"order": result["order"], "inventory_after": result["inventory_after"]},
            )

    def _emit_turn(self, turn: Turn, *, fallback_reason: str | None = None) -> None:
        payload: dict[str, Any] = {"speaker": turn.speaker, "text": turn.text,
                                   "turn_index": turn.index}  # fmt: skip
        if turn.speaker == "agent":
            payload["fallback"] = fallback_reason is not None
            payload["fallback_reason"] = fallback_reason
        self.events.emit("turn", payload)

    def _fallback_line(self, *, ended: bool) -> str:
        lines = GOODBYE_LINES if ended else FALLBACK_LINES
        language = self.session.tts_language
        return lines.get(language, lines["English"])


def _user_text(text: str) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=text)])


def _spoken_text(content: types.Content) -> str:
    """The model's spoken words: text parts that are not thought summaries."""
    return "".join(p.text for p in content.parts or [] if p.text and not p.thought).strip()
