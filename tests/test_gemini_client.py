"""GeminiClient: request config and 429/5xx backoff, against a fake SDK client (no network)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import errors, types

from fakes import say
from marico_agent.agent.llm import (
    TRANSPORT_ERRORS,
    GeminiClient,
    LLMConfigError,
    LLMRateLimitError,
    LLMRequest,
    LLMRequestError,
    LLMResponseError,
    LLMUnavailableError,
    server_retry_delay,
)


def _response(content: types.Content | None = None, **candidate: Any) -> Any:
    if content is None and not candidate:
        return types.GenerateContentResponse(candidates=[])
    return types.GenerateContentResponse(candidates=[types.Candidate(content=content, **candidate)])


def _api_error(code: int, retry_delay: str | None = None) -> errors.APIError:
    details = (
        [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry_delay}]
        if retry_delay
        else []
    )
    body = {"error": {"code": code, "message": "boom", "status": "X", "details": details}}
    return (errors.ClientError if code < 500 else errors.ServerError)(code, body)


class FakeModels:
    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _client(*outcomes: Any, **kwargs: Any) -> tuple[GeminiClient, FakeModels, list[float]]:
    models = FakeModels(*outcomes)
    sleeps: list[float] = []
    client = GeminiClient(
        api_key=None,
        model="gemini-3-flash-preview",
        client=SimpleNamespace(models=models),
        sleep=sleeps.append,
        jitter=lambda: 0.0,
        **kwargs,
    )
    return client, models, sleeps


REQUEST = LLMRequest(
    contents=[types.Content(role="user", parts=[types.Part(text="hi")])],
    system_instruction="be brief",
    tools=None,
)
OK = _response(say("Namaste!"))


def test_success_returns_the_candidate_content_unchanged() -> None:
    content = say("Namaste!")
    client, models, sleeps = _client(_response(content))
    assert client.generate(REQUEST) is content
    assert sleeps == [] and models.calls[0]["model"] == "gemini-3-flash-preview"
    assert models.calls[0]["contents"] is REQUEST.contents


def test_429_backs_off_exponentially_then_succeeds() -> None:
    client, models, sleeps = _client(_api_error(429), _api_error(429), _api_error(503), OK)
    assert client.generate(REQUEST).parts[0].text == "Namaste!"
    assert sleeps == [2.0, 4.0, 8.0] and len(models.calls) == 4


def test_server_retry_info_is_honoured_when_longer() -> None:
    client, _, sleeps = _client(_api_error(429, "7s"), _api_error(429, "1.5s"), OK)
    client.generate(REQUEST)
    assert sleeps == [7.0, 4.0]  # max(backoff, server delay)


def test_jitter_adds_at_most_a_quarter() -> None:
    client, _, sleeps = _client(_api_error(429), OK)
    client._jitter = lambda: 1.0
    client.generate(REQUEST)
    assert sleeps == [2.5]


def test_gives_up_after_max_retries() -> None:
    client, models, sleeps = _client(*[_api_error(429)] * 3, max_retries=2)
    with pytest.raises(LLMRateLimitError, match="3 attempt"):
        client.generate(REQUEST)
    assert sleeps == [2.0, 4.0] and len(models.calls) == 3


def test_a_long_server_wait_fails_fast_instead_of_freezing_the_call() -> None:
    client, _, sleeps = _client(_api_error(429, "3600s"), max_delay_s=60)
    with pytest.raises(LLMRateLimitError) as info:
        client.generate(REQUEST)
    assert sleeps == [] and info.value.retry_after_s == 3600


@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_client_errors_are_not_retried(code: int) -> None:
    client, models, sleeps = _client(_api_error(code))
    with pytest.raises(LLMRequestError, match=str(code)):
        client.generate(REQUEST)
    assert sleeps == [] and len(models.calls) == 1


def test_5xx_and_network_errors_are_retried() -> None:
    assert TRANSPORT_ERRORS, "google-genai's HTTP stack (httpx or httpx2) is importable"
    network = TRANSPORT_ERRORS[0]("connection reset")
    client, _, sleeps = _client(_api_error(500), network, OK)
    client.generate(REQUEST)
    assert sleeps == [2.0, 4.0]
    client, _, _ = _client(_api_error(503), _api_error(503), max_retries=1)
    with pytest.raises(LLMUnavailableError):
        client.generate(REQUEST)


def test_unexpected_exceptions_propagate() -> None:
    client, _, sleeps = _client(KeyError("bug"))
    with pytest.raises(KeyError):
        client.generate(REQUEST)
    assert sleeps == []


@pytest.mark.parametrize(
    "response",
    [_response(), _response(None, finish_reason=types.FinishReason.SAFETY),
     _response(types.Content(role="model", parts=[]))],
)  # fmt: skip
def test_empty_or_blocked_responses_raise(response: Any) -> None:
    client, _, _ = _client(response)
    with pytest.raises(LLMResponseError):
        client.generate(REQUEST)


def test_config_disables_auto_calling_and_switches_tool_mode() -> None:
    tool = types.Tool(function_declarations=[types.FunctionDeclaration(name="end_call")])
    client, _, _ = _client(thinking_level="low")
    config = client.build_config(LLMRequest(contents=[], system_instruction="s", tools=[tool]))
    assert config.system_instruction == "s" and config.tools == [tool]
    assert config.automatic_function_calling.disable is True
    assert config.tool_config.function_calling_config.mode is types.FunctionCallingConfigMode.AUTO
    assert config.thinking_config.thinking_level is types.ThinkingLevel.LOW

    no_calls = client.build_config(
        LLMRequest(contents=[], system_instruction="s", tools=[tool], allow_tool_calls=False)
    )
    assert no_calls.tool_config.function_calling_config.mode is (
        types.FunctionCallingConfigMode.NONE
    )
    bare = client.build_config(REQUEST)
    assert bare.tools is None and bare.tool_config is None


def test_configuration_errors() -> None:
    with pytest.raises(LLMConfigError, match="GEMINI_API_KEY"):
        GeminiClient(api_key=None, model="m")
    with pytest.raises(LLMConfigError, match="GEMINI_THINKING_LEVEL"):
        _client(thinking_level="turbo")


def test_retry_after_header_is_a_fallback_for_retry_info() -> None:
    error = _api_error(429)
    error.response = SimpleNamespace(headers={"retry-after": "12"})
    assert server_retry_delay(error) == 12.0
    assert server_retry_delay(_api_error(429, "30s")) == 30.0
    assert server_retry_delay(_api_error(429)) is None


def test_the_real_sdk_serialises_our_requests_offline(make_call: Any) -> None:
    """Build real request bodies with google-genai, intercepted before any HTTP call.

    Catches SDK-side refusals of our declarations or config (e.g. a `default` value, which
    the Gemini Developer API rejects) without a key or network. Uses the SDK's private
    request hook, so it skips rather than fails if a future SDK moves it.
    """
    from google import genai

    from marico_agent.agent.prompts import OPENING_CUE
    from marico_agent.agent.runner import CallAgent

    sdk = genai.Client(api_key="offline-dummy-key")
    if not hasattr(getattr(sdk.models, "_api_client", None), "request"):
        pytest.skip("google-genai internals changed; the request hook is not available")

    class Intercepted(Exception):
        pass

    bodies: list[dict[str, Any]] = []

    def capture(_method: str, _path: str, request_dict: dict[str, Any], *_: Any, **__: Any):
        bodies.append(request_dict)
        raise Intercepted

    sdk.models._api_client.request = capture
    client = GeminiClient(api_key=None, model="gemini-3-flash-preview", client=sdk,
                          thinking_level="low", max_retries=0)  # fmt: skip

    session, dispatcher = make_call(verified=False)
    agent = CallAgent(dispatcher.ctx.repo, session, client)
    agent.history = [types.Content(role="user", parts=[types.Part(text=OPENING_CUE)])]
    with pytest.raises(Intercepted):
        client.generate(agent._request(True))

    session.add_turn("retailer", "Haan ji")
    agent.dispatcher.dispatch("confirm_identity", {"caller_statement": "Haan ji"})
    signed = types.Part(function_call=types.FunctionCall(name="get_cart", args={}),
                        thought_signature=b"sig")  # fmt: skip
    agent.history = [
        types.Content(role="user", parts=[types.Part(text="Haan ji")]),
        types.Content(role="model", parts=[signed]),
        types.Content(role="user", parts=[types.Part.from_function_response(
            name="get_cart", response={"ok": True})]),
    ]  # fmt: skip
    with pytest.raises(Intercepted):
        client.generate(agent._request(False))

    unverified, verified = bodies
    names = [[d["name"] for d in b["tools"][0]["functionDeclarations"]] for b in bodies]
    assert len(names[0]) == 6 and len(names[1]) == 16
    assert "thoughtSignature" in json.dumps(verified["contents"][1], default=str)
    assert str(verified["toolConfig"]["functionCallingConfig"]["mode"]).endswith("NONE")
    body_text = json.dumps(bodies, default=str)
    assert '"title"' not in body_text and "additionalProperties" not in body_text
    assert '"default"' not in body_text
