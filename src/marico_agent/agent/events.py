"""Structured, JSON-safe event stream for one call.

The CLI prints it; Phase 3's web UI subscribes to the same stream. Event types:

    turn          a spoken line: {speaker, text, turn_index, fallback?, reason?}
    tool_call     the model asked for a tool: {step, call_ref, name, arguments}
    tool_result   what the server answered: {step, call_ref, name, ok, result | error}
    cart_update   the cart changed: {cart, confirmation_state, pending_summary_id}
    state_change  identity / confirmation / ended changed:
                  {changes: {field: [before, after]}, session, available_tools}
    order_placed  the OMS order and stock after the decrement: {order, inventory_after}

For one tool call the order is always tool_call, tool_result, cart_update, state_change,
order_placed (the last three only when they apply).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from marico_agent.domain.session import utc_now

log = logging.getLogger(__name__)

EventType = Literal["turn", "tool_call", "tool_result", "cart_update", "state_change",
                    "order_placed"]  # fmt: skip
EVENT_TYPES: tuple[str, ...] = (
    "turn", "tool_call", "tool_result", "cart_update", "state_change", "order_placed",
)  # fmt: skip

Listener = Callable[["AgentEvent"], None]


def json_safe(value: Any) -> Any:
    """A deep copy that `json.dumps` accepts (dates, Decimals, enums become strings)."""
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


@dataclass(frozen=True)
class AgentEvent:
    seq: int
    type: EventType
    call_id: str
    at: str
    payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {"seq": self.seq, "type": self.type, "call_id": self.call_id, "at": self.at,
                "payload": self.payload}  # fmt: skip


@dataclass
class EventBus:
    call_id: str
    clock: Callable[[], datetime] = utc_now
    history: list[AgentEvent] = field(default_factory=list)
    _listeners: list[Listener] = field(default_factory=list)

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Add a listener; returns a function that removes it."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    def emit(self, type_: EventType, payload: dict[str, Any]) -> AgentEvent:
        if type_ not in EVENT_TYPES:
            raise ValueError(f"unknown event type {type_!r}")
        event = AgentEvent(
            seq=len(self.history) + 1,
            type=type_,
            call_id=self.call_id,
            at=self.clock().isoformat(timespec="milliseconds"),
            payload=json_safe(payload),
        )
        self.history.append(event)
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception:  # a broken UI listener must not break the call
                log.exception("agent event listener failed")
        return event
