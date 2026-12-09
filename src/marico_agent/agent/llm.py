"""LLM boundary: a small protocol, and the Gemini implementation with 429/5xx backoff.

The runner depends only on `LLMClient`, so tests inject a scripted fake and never touch the
network. Requests and replies use google-genai's own `types.Content`: the model's reply is
appended to the history unchanged, which is how the SDK returns Gemini 3's thought
signatures on the next request (they are required during function calling).
"""

from __future__ import annotations

import logging
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from google.genai import errors, types

log = logging.getLogger(__name__)

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


class LLMError(Exception):
    """Base class: the runner answers with a safe fallback line instead of crashing."""


class LLMConfigError(LLMError):
    pass


class LLMRequestError(LLMError):
    """A non-retryable API error (bad request, auth, permission, model not found)."""


class LLMRateLimitError(LLMError):
    """HTTP 429 that outlasted the retries, or asked for a wait longer than we allow."""

    def __init__(self, message: str, *, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class LLMUnavailableError(LLMError):
    """HTTP 5xx or a network failure that outlasted the retries."""


class LLMResponseError(LLMError):
    """The model returned no usable content (blocked, empty or malformed)."""


@dataclass(frozen=True)
class LLMRequest:
    contents: list[types.Content]
    system_instruction: str
    tools: list[types.Tool] | None
    allow_tool_calls: bool = True


class LLMClient(Protocol):
    def generate(self, request: LLMRequest) -> types.Content: ...


def _thinking_level(value: str | None) -> types.ThinkingLevel | None:
    """Validate against the known levels: the SDK's enums accept unknown values with only a
    warning (forward compatibility), which would surface later as an HTTP 400."""
    if not value:
        return None
    known = {
        m.value: m
        for m in types.ThinkingLevel
        if m is not types.ThinkingLevel.THINKING_LEVEL_UNSPECIFIED
    }
    level = known.get(value.strip().upper())
    if level is None:
        allowed = sorted(v.lower() for v in known)
        raise LLMConfigError(f"GEMINI_THINKING_LEVEL must be one of {allowed}, not {value!r}")
    return level


def server_retry_delay(exc: Exception) -> float | None:
    """Seconds the server asked us to wait: google.rpc.RetryInfo, else a Retry-After header."""
    details = getattr(exc, "details", None)
    error = details.get("error", details) if isinstance(details, dict) else None
    for item in (error or {}).get("details", []) if isinstance(error, dict) else []:
        if isinstance(item, dict) and str(item.get("@type", "")).endswith("RetryInfo"):
            match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)s\s*", str(item.get("retryDelay", "")))
            if match:
                return float(match.group(1))
    headers = getattr(getattr(exc, "response", None), "headers", None)
    retry_after = headers.get("retry-after") if headers is not None else None
    try:
        return float(retry_after) if retry_after is not None else None
    except (TypeError, ValueError):
        return None


class GeminiClient:
    """`LLMClient` backed by google-genai, with exponential backoff on 429 and 5xx.

    Waits base_delay_s * 2**attempt (plus up to 25% jitter), or the server's RetryInfo
    delay if that is longer. A requested wait above max_delay_s (typically a daily quota)
    fails at once with LLMRateLimitError rather than freezing the call.
    """

    def __init__(
        self,
        *,
        api_key: str | None,
        model: str,
        thinking_level: str | None = None,
        max_retries: int = 4,
        base_delay_s: float = 2.0,
        max_delay_s: float = 60.0,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
        client: Any | None = None,
    ) -> None:
        if client is None:
            if not api_key:
                raise LLMConfigError(
                    "GEMINI_API_KEY is not set. Create a free key at "
                    "https://aistudio.google.com/apikey and put it in .env or the environment."
                )
            from google import genai

            client = genai.Client(api_key=api_key)
        self._client = client
        self.model = model
        self.thinking_level = _thinking_level(thinking_level)
        self.max_retries = max_retries
        self.base_delay_s = base_delay_s
        self.max_delay_s = max_delay_s
        self._sleep = sleep
        self._jitter = jitter

    def build_config(self, request: LLMRequest) -> types.GenerateContentConfig:
        config: dict[str, Any] = {
            "system_instruction": request.system_instruction,
            # We run the tools ourselves (privacy gate + audit); never let the SDK do it.
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
        }
        if request.tools:
            mode = (
                types.FunctionCallingConfigMode.AUTO
                if request.allow_tool_calls
                else types.FunctionCallingConfigMode.NONE
            )
            config["tools"] = request.tools
            config["tool_config"] = types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(mode=mode)
            )
        if self.thinking_level is not None:
            config["thinking_config"] = types.ThinkingConfig(thinking_level=self.thinking_level)
        return types.GenerateContentConfig(**config)

    def backoff_delay(self, attempt: int, server_delay: float | None) -> float:
        delay = self.base_delay_s * (2**attempt) * (1 + 0.25 * self._jitter())
        return max(delay, server_delay or 0.0)

    def generate(self, request: LLMRequest) -> types.Content:
        config = self.build_config(request)
        attempt = 0
        while True:
            try:
                response = self._client.models.generate_content(
                    model=self.model, contents=request.contents, config=config
                )
                return self._content(response)
            except errors.APIError as exc:
                if exc.code not in RETRYABLE_STATUS:
                    raise LLMRequestError(f"Gemini API error {exc.code} {exc.status}: "
                                          f"{exc.message}") from exc  # fmt: skip
                error: Exception = exc
                server_delay = server_retry_delay(exc)
            except Exception as exc:  # network failures (httpx/httpx2 transport errors)
                if not _is_transport_error(exc):
                    raise
                error, server_delay = exc, None

            rate_limited = getattr(error, "code", None) == 429
            if attempt >= self.max_retries:
                raise self._give_up(error, rate_limited, server_delay, attempt)
            delay = self.backoff_delay(attempt, server_delay)
            if delay > self.max_delay_s:
                raise self._give_up(error, rate_limited, delay, attempt)
            log.warning("Gemini %s; retry %d/%d in %.1fs", _describe(error), attempt + 1,
                        self.max_retries, delay)  # fmt: skip
            self._sleep(delay)
            attempt += 1

    @staticmethod
    def _give_up(
        error: Exception, rate_limited: bool, wait_s: float | None, attempts: int
    ) -> LLMError:
        message = f"Gemini {_describe(error)} after {attempts + 1} attempt(s)"
        if wait_s:
            message += f"; server asks to wait {wait_s:.0f}s"
        if rate_limited:
            return LLMRateLimitError(message + " (free-tier quota?)", retry_after_s=wait_s)
        return LLMUnavailableError(message)

    @staticmethod
    def _content(response: types.GenerateContentResponse) -> types.Content:
        candidates = response.candidates or []
        if not candidates:
            feedback = getattr(response, "prompt_feedback", None)
            raise LLMResponseError(f"no candidates (prompt feedback: {feedback})")
        candidate = candidates[0]
        content = candidate.content
        if content is None or not content.parts:
            raise LLMResponseError(f"empty content (finish reason: {candidate.finish_reason})")
        return content


def _transport_error_types() -> tuple[type[Exception], ...]:
    """Network error classes of whichever HTTP stack google-genai uses (httpx or httpx2)."""
    found: list[type[Exception]] = []
    for module_name in ("httpx", "httpx2"):
        try:
            module = __import__(module_name)
        except ImportError:
            continue
        found.append(module.TransportError)
    return tuple(found)


TRANSPORT_ERRORS = _transport_error_types()


def _is_transport_error(exc: Exception) -> bool:
    return bool(TRANSPORT_ERRORS) and isinstance(exc, TRANSPORT_ERRORS)


def _describe(error: Exception) -> str:
    if isinstance(error, errors.APIError):
        return f"HTTP {error.code} {error.status or ''}".strip()
    return type(error).__name__
