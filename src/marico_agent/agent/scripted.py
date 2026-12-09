"""Deterministic replay of model turns: the offline stand-in for Gemini.

`ScriptedLLM` replays scripted model replies and records every request. Replies are real
google-genai `types.Content` objects, so `CallAgent` runs exactly as with the live API,
thought signatures included. A step may be a Content, a callable `(request) -> Content`
(to react to earlier tool results, e.g. use the real summary_id), or an exception to raise.

Used by the offline test suite and by the mock mode of scripts/eval_scenarios.py.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import Any

from google.genai import types

from marico_agent.agent.llm import LLMRequest

Step = types.Content | Callable[[LLMRequest], types.Content] | BaseException


class ScriptedLLM:
    model = "scripted-fake"

    def __init__(self, *steps: Step) -> None:
        self._steps: deque[Step] = deque(steps)
        self.requests: list[LLMRequest] = []
        self.replies: list[types.Content] = []

    def add(self, *steps: Step) -> None:
        self._steps.extend(steps)

    @property
    def remaining(self) -> int:
        return len(self._steps)

    def generate(self, request: LLMRequest) -> types.Content:
        self.requests.append(request)
        if not self._steps:
            raise AssertionError("ScriptedLLM has no scripted reply left")
        step = self._steps.popleft()
        if isinstance(step, BaseException):
            raise step
        reply = step(request) if callable(step) else step
        self.replies.append(reply)
        return reply


# ----------------------------------------------------------------------------- builders


def say(text: str) -> types.Content:
    return types.Content(role="model", parts=[types.Part(text=text)])


def call_part(
    name: str, *, signature: bytes | None = None, call_id: str | None = None, **args: Any
) -> types.Part:
    return types.Part(
        function_call=types.FunctionCall(name=name, args=args, id=call_id),
        thought_signature=signature,
    )


def call(name: str, *, signature: bytes | None = b"sig", **args: Any) -> types.Content:
    """A model turn with one function call (Gemini 3 signs the first call of a step)."""
    return types.Content(role="model", parts=[call_part(name, signature=signature, **args)])


def reply(*parts: types.Part | str) -> types.Content:
    """A model turn mixing text and function-call parts."""
    return types.Content(
        role="model",
        parts=[types.Part(text=p) if isinstance(p, str) else p for p in parts],
    )


# ----------------------------------------------------------------------------- inspection


def tool_responses(request: LLMRequest) -> list[dict[str, Any]]:
    """Every function response sent so far, oldest first: {name, response}."""
    found = []
    for content in request.contents:
        for part in content.parts or []:
            if part.function_response is not None:
                found.append(
                    {
                        "name": part.function_response.name,
                        "response": part.function_response.response,
                    }
                )
    return found


def last_result(request: LLMRequest, name: str) -> dict[str, Any]:
    """The latest successful result of tool `name` in the request history."""
    for item in reversed(tool_responses(request)):
        if item["name"] == name and item["response"]["ok"]:
            return item["response"]["result"]
    raise AssertionError(f"no successful {name} result in the history")


def declared_tools(request: LLMRequest) -> set[str]:
    return {
        declaration.name
        for tool in request.tools or []
        for declaration in tool.function_declarations or []
    }


def place_order_with(words: str) -> Callable[[LLMRequest], types.Content]:
    """Call place_order with the summary_id the server actually returned."""

    def step(request: LLMRequest) -> types.Content:
        summary_id = last_result(request, "get_order_summary")["summary_id"]
        return call("place_order", summary_id=summary_id, confirmation_utterance=words)

    return step
