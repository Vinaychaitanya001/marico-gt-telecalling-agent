"""Provider-neutral voice contract: results, errors and the client protocol.

The web app talks to `VoiceClient` only, so tests inject a fake and never spend Sarvam
credits. Every failure is a `VoiceError` with a stable code; the caller degrades to text.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Protocol


class VoiceError(Exception):
    """A structured voice failure. Never carries an API key."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        stage: str | None = None,
        status_code: int | None = None,
        provider_code: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.stage = stage
        self.status_code = status_code
        self.provider_code = provider_code
        self.retryable = retryable

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "stage": self.stage,
            "status_code": self.status_code,
            "provider_code": self.provider_code,
            "retryable": self.retryable,
        }


@dataclass(frozen=True)
class SttResult:
    transcript: str
    detected_language_code: str | None
    latency_ms: int
    language_probability: float | None = None
    request_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TtsResult:
    audio_base64: str = field(repr=False)
    mime_type: str
    language_code: str
    speaker: str
    latency_ms: int
    characters: int
    truncated: bool = False
    request_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class VoiceClient(Protocol):
    """Speech-to-text and text-to-speech. Both raise `VoiceError` on any failure."""

    @property
    def configured(self) -> bool: ...

    def transcribe(
        self, audio: bytes, *, filename: str, content_type: str, language_code: str = "unknown"
    ) -> SttResult: ...

    def synthesize(self, text: str, *, language_code: str) -> TtsResult: ...


class UnavailableVoiceClient:
    """Stand-in when no voice provider is configured: text mode keeps working."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    @property
    def configured(self) -> bool:
        return False

    def _fail(self, stage: str) -> VoiceError:
        return VoiceError("VOICE_NOT_CONFIGURED", self.reason, stage=stage)

    def transcribe(
        self, audio: bytes, *, filename: str, content_type: str, language_code: str = "unknown"
    ) -> SttResult:
        raise self._fail("stt")

    def synthesize(self, text: str, *, language_code: str) -> TtsResult:
        raise self._fail("tts")
