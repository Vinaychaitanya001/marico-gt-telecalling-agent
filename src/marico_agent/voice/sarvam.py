"""Sarvam AI REST adapter: saaras STT and bulbul TTS (https://docs.sarvam.ai/api-reference).

Contracts checked against the API reference before writing this module:

* STT  POST https://api.sarvam.ai/speech-to-text, multipart/form-data, header
  `api-subscription-key`. Fields: `file` (WAV, WebM, OGG, MP3, ...), `model`
  (saaras:v3 allowed; saaras:v4 is the API default), `mode` (saaras only: transcribe,
  translate, verbatim, translit, codemix), `language_code` ("unknown" = auto-detect).
  200 body: {request_id, transcript, language_code, language_probability?}. The REST
  endpoint is meant for audio under 30 seconds.
* TTS  POST https://api.sarvam.ai/text-to-speech, JSON, same header. Fields: `text`
  (1-2500 chars), `language_code` (11 codes; Assamese is not one of them), `model`
  (bulbul:v3), `speaker` (lower-case, must match the model; bulbul:v3 default "shubh"),
  `speech_sample_rate`, `output_audio_codec` (wav default). 200 body: {request_id, audios}.
* Errors: {"error": {"request_id", "message", "code"}}, e.g. insufficient_quota_error.

The key is only ever sent in the request header; it never appears in errors or logs.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from marico_agent.config import (
    LANGUAGE_CODES,
    TTS_SUPPORTED_LANGUAGES,
    Settings,
)
from marico_agent.voice.base import (
    SttResult,
    TtsResult,
    UnavailableVoiceClient,
    VoiceClient,
    VoiceError,
)

log = logging.getLogger(__name__)

SARVAM_BASE_URL = "https://api.sarvam.ai"
STT_PATH = "/speech-to-text"
TTS_PATH = "/text-to-speech"
TTS_MAX_CHARS = 2500
TTS_LANGUAGE_CODES = frozenset(LANGUAGE_CODES[name] for name in TTS_SUPPORTED_LANGUAGES)
DEFAULT_SAMPLE_RATE = 22050
_SENTENCE_END = re.compile(r"[.!?।]\s")


def fit_tts_text(text: str, limit: int = TTS_MAX_CHARS) -> tuple[str, bool]:
    """Text within the TTS limit, cut at the last sentence end (or space) if needed."""
    text = text.strip()
    if len(text) <= limit:
        return text, False
    window = text[: limit + 1]
    ends = [m.end() for m in _SENTENCE_END.finditer(window)]
    cut = ends[-1] if ends else (window.rfind(" ") if " " in window else limit)
    return text[:cut].strip(), True


def _error_from_response(response: httpx.Response, stage: str, secret: str) -> VoiceError:
    status = response.status_code
    provider_code, message = None, response.reason_phrase or "error"
    try:
        error = response.json().get("error", {})
        provider_code = error.get("code")
        message = str(error.get("message") or message)
    except (ValueError, AttributeError):
        pass
    message = message.replace(secret, "***")[:300]  # never echo the key back
    if provider_code == "insufficient_quota_error":
        code, retryable = "SARVAM_QUOTA_EXHAUSTED", False
    elif status in (401, 403) or provider_code in ("invalid_api_key_error", "authentication_error"):
        code, retryable = "SARVAM_AUTH_FAILED", False
    elif status == 429:
        code, retryable = "SARVAM_RATE_LIMITED", True
    elif status in (400, 422):
        code, retryable = "SARVAM_BAD_REQUEST", False
    elif status >= 500:
        code, retryable = "SARVAM_UNAVAILABLE", True
    else:
        code, retryable = "SARVAM_ERROR", False
    return VoiceError(
        code,
        f"Sarvam {stage.upper()} failed (HTTP {status}): {message}",
        stage=stage,
        status_code=status,
        provider_code=provider_code,
        retryable=retryable,
    )


class SarvamVoiceClient:
    """`VoiceClient` over Sarvam's REST API (synchronous httpx; one request per turn)."""

    def __init__(
        self,
        api_key: str,
        *,
        stt_model: str = "saaras:v3",
        stt_mode: str = "transcribe",
        tts_model: str = "bulbul:v3",
        tts_speaker: str = "shubh",
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        timeout_s: float = 20.0,
        base_url: str = SARVAM_BASE_URL,
        http_client: httpx.Client | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        if not api_key:
            raise ValueError("api_key is required; use UnavailableVoiceClient without one")
        self._headers = {"api-subscription-key": api_key}
        self._client = http_client or httpx.Client(timeout=timeout_s)
        self.base_url = base_url.rstrip("/")
        self._clock = clock
        self.stt_model = stt_model
        self.stt_mode = stt_mode
        self.tts_model = tts_model
        self.tts_speaker = tts_speaker
        self.sample_rate = sample_rate
        self.timeout_s = timeout_s

    def __repr__(self) -> str:  # never show the key
        return f"SarvamVoiceClient(stt={self.stt_model}, tts={self.tts_model})"

    @property
    def configured(self) -> bool:
        return True

    def close(self) -> None:
        self._client.close()

    # ------------------------------------------------------------------ STT

    def transcribe(
        self, audio: bytes, *, filename: str, content_type: str, language_code: str = "unknown"
    ) -> SttResult:
        if not audio:
            raise VoiceError("AUDIO_EMPTY", "No audio was uploaded.", stage="stt")
        data = {"model": self.stt_model, "language_code": language_code}
        if self.stt_model.startswith("saaras"):
            data["mode"] = self.stt_mode
        started = self._clock()
        body = self._post(
            STT_PATH, stage="stt", data=data, files={"file": (filename, audio, content_type)}
        )
        transcript = body.get("transcript")
        if not isinstance(transcript, str):
            raise VoiceError("SARVAM_BAD_RESPONSE", "STT response had no transcript.", stage="stt")
        probability = body.get("language_probability")
        return SttResult(
            transcript=transcript.strip(),
            detected_language_code=body.get("language_code"),
            latency_ms=self._elapsed_ms(started),
            language_probability=float(probability) if probability is not None else None,
            request_id=body.get("request_id"),
        )

    # ------------------------------------------------------------------ TTS

    def synthesize(self, text: str, *, language_code: str) -> TtsResult:
        if language_code not in TTS_LANGUAGE_CODES:
            raise VoiceError(
                "TTS_LANGUAGE_UNSUPPORTED",
                f"Sarvam TTS cannot speak {language_code}; choose a fallback language first.",
                stage="tts",
            )
        text, truncated = fit_tts_text(text)
        if not text:
            raise VoiceError("TTS_EMPTY_TEXT", "There is no text to speak.", stage="tts")
        payload = {
            "text": text,
            "language_code": language_code,
            "model": self.tts_model,
            "speaker": self.tts_speaker,
            "speech_sample_rate": self.sample_rate,
            "output_audio_codec": "wav",
        }
        started = self._clock()
        body = self._post(TTS_PATH, stage="tts", json=payload)
        audios = body.get("audios")
        if not isinstance(audios, list) or not audios or not isinstance(audios[0], str):
            raise VoiceError("SARVAM_BAD_RESPONSE", "TTS response had no audio.", stage="tts")
        if truncated:
            log.warning("TTS text cut to %d characters", len(text))
        return TtsResult(
            audio_base64=audios[0],
            mime_type="audio/wav",
            language_code=language_code,
            speaker=self.tts_speaker,
            latency_ms=self._elapsed_ms(started),
            characters=len(text),
            truncated=truncated,
            request_id=body.get("request_id"),
        )

    # ------------------------------------------------------------------ HTTP

    def _post(self, path: str, *, stage: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._client.post(f"{self.base_url}{path}", headers=self._headers, **kwargs)
        except httpx.TimeoutException:
            raise VoiceError(
                "SARVAM_TIMEOUT",
                f"Sarvam {stage.upper()} did not answer within {self.timeout_s:.0f}s.",
                stage=stage,
                retryable=True,
            ) from None
        except httpx.HTTPError as exc:
            raise VoiceError(
                "SARVAM_UNAVAILABLE",
                f"Could not reach Sarvam ({type(exc).__name__}).",
                stage=stage,
                retryable=True,
            ) from None
        if response.status_code != 200:
            raise _error_from_response(response, stage, self._headers["api-subscription-key"])
        try:
            body = response.json()
        except ValueError:
            raise VoiceError(
                "SARVAM_BAD_RESPONSE", "Sarvam returned non-JSON.", stage=stage
            ) from None
        if not isinstance(body, dict):
            raise VoiceError("SARVAM_BAD_RESPONSE", "Sarvam returned non-object.", stage=stage)
        return body

    def _elapsed_ms(self, started: float) -> int:
        return round((self._clock() - started) * 1000)


def make_voice_client(settings: Settings, **overrides: Any) -> VoiceClient:
    """Sarvam when SARVAM_API_KEY is set, otherwise a client that reports VOICE_NOT_CONFIGURED."""
    if not settings.sarvam_api_key:
        return UnavailableVoiceClient(
            "SARVAM_API_KEY is not set, so voice is off. Text chat still works; add a key "
            "from https://dashboard.sarvam.ai to .env to enable voice."
        )
    options: dict[str, Any] = {
        "stt_model": settings.sarvam_stt_model,
        "stt_mode": settings.sarvam_stt_mode,
        "tts_model": settings.sarvam_tts_model,
        "tts_speaker": settings.sarvam_tts_speaker,
        "timeout_s": settings.sarvam_timeout_s,
        **overrides,
    }
    return SarvamVoiceClient(settings.sarvam_api_key, **options)
