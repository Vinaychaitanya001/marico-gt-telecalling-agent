"""Sarvam REST adapter on httpx.MockTransport: request shapes, error mapping, no key leaks.

No request leaves the process: every test client is wired to a mock transport.
"""

from __future__ import annotations

import email.parser
import email.policy
import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import httpx
import pytest

from fakes import wav_bytes
from helpers import XLSX_NAME
from marico_agent.config import AS_OF_DATE, PROJECT_ROOT, Settings
from marico_agent.voice.base import UnavailableVoiceClient, VoiceError
from marico_agent.voice.sarvam import (
    TTS_LANGUAGE_CODES,
    TTS_MAX_CHARS,
    SarvamVoiceClient,
    fit_tts_text,
    make_voice_client,
)

KEY = "sk-test-0123456789abcdef"
STT_URL = "https://api.sarvam.ai/speech-to-text"
TTS_URL = "https://api.sarvam.ai/text-to-speech"

Responder = httpx.Response | Callable[[httpx.Request], httpx.Response] | Exception


class Recorder:
    """A mock transport handler: replays responses in order and keeps every request."""

    def __init__(self, *responses: Responder) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response(request) if callable(response) else response


def ticking_clock(step: float = 0.25) -> Callable[[], float]:
    now = [0.0]

    def clock() -> float:
        now[0] += step
        return now[0]

    return clock


def sarvam(*responses: Responder, **kwargs: Any) -> tuple[SarvamVoiceClient, Recorder]:
    recorder = Recorder(*responses)
    http = httpx.Client(transport=httpx.MockTransport(recorder))
    return SarvamVoiceClient(KEY, http_client=http, clock=ticking_clock(), **kwargs), recorder


def form_fields(request: httpx.Request) -> dict[str, tuple[str | None, str, bytes]]:
    """Parse a multipart body: name -> (filename, content type, payload)."""
    head = f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode()
    message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + request.content)
    fields = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        fields[name] = (part.get_filename(), part.get_content_type(), part.get_payload(decode=True))
    return fields


def settings(**overrides: Any) -> Settings:
    base = Settings(
        xlsx_path=PROJECT_ROOT / XLSX_NAME,
        db_path=PROJECT_ROOT / "data" / "marico.db",
        as_of_date=AS_OF_DATE,
        gemini_model="gemini-3.5-flash-lite",
        sarvam_stt_model="saaras:v3",
        sarvam_tts_model="bulbul:v3",
    )
    return replace(base, **overrides)


# ----------------------------------------------------------------------------- STT


def test_transcribe_posts_multipart_with_auto_language_detection() -> None:
    audio = wav_bytes(1.0)
    body = {"request_id": "req-1", "transcript": "  Parachute 500 ml bhej do  ",
            "language_code": "hi-IN", "language_probability": 0.91}  # fmt: skip
    client, recorder = sarvam(httpx.Response(200, json=body))

    result = client.transcribe(audio, filename="turn.wav", content_type="audio/wav")

    (request,) = recorder.requests
    assert (request.method, str(request.url)) == ("POST", STT_URL)
    assert request.headers["api-subscription-key"] == KEY
    assert request.headers["content-type"].startswith("multipart/form-data")
    fields = form_fields(request)
    assert fields["model"][2] == b"saaras:v3"
    assert fields["language_code"][2] == b"unknown"  # Sarvam auto-detects (CS05 switch)
    assert fields["mode"][2] == b"transcribe"
    assert fields["file"] == ("turn.wav", "audio/wav", audio)

    assert result.transcript == "Parachute 500 ml bhej do"
    assert result.detected_language_code == "hi-IN"
    assert result.language_probability == pytest.approx(0.91)
    assert result.request_id == "req-1"
    assert result.latency_ms == 250


def test_transcribe_sends_a_chosen_language_and_mode() -> None:
    client, recorder = sarvam(
        httpx.Response(200, json={"transcript": "send five packs", "language_code": "en-IN"}),
        stt_mode="codemix",
    )
    result = client.transcribe(b"\x1aE\xdf\xa3webm", filename="turn.webm",
                               content_type="audio/webm", language_code="en-IN")  # fmt: skip
    fields = form_fields(recorder.requests[0])
    assert fields["language_code"][2] == b"en-IN"
    assert fields["mode"][2] == b"codemix"
    assert fields["file"][:2] == ("turn.webm", "audio/webm")
    assert result.language_probability is None


def test_mode_is_only_sent_to_saaras_models() -> None:
    client, recorder = sarvam(
        httpx.Response(200, json={"transcript": "haan", "language_code": "hi-IN"}),
        stt_model="saarika:v2.5",
    )
    client.transcribe(wav_bytes(0.5), filename="turn.wav", content_type="audio/wav")
    assert "mode" not in form_fields(recorder.requests[0])


def test_empty_audio_is_refused_before_any_request() -> None:
    client, recorder = sarvam()
    with pytest.raises(VoiceError) as caught:
        client.transcribe(b"", filename="turn.wav", content_type="audio/wav")
    assert caught.value.code == "AUDIO_EMPTY"
    assert recorder.requests == []


# ----------------------------------------------------------------------------- TTS


def test_synthesize_posts_json_and_returns_base64_wav() -> None:
    client, recorder = sarvam(
        httpx.Response(200, json={"request_id": "t-1", "audios": ["UklGRg=="]})
    )

    result = client.synthesize("नमस्ते! मैं मैरिको से बोल रहा हूँ।", language_code="hi-IN")

    (request,) = recorder.requests
    assert (request.method, str(request.url)) == ("POST", TTS_URL)
    assert request.headers["api-subscription-key"] == KEY
    assert json.loads(request.content) == {
        "text": "नमस्ते! मैं मैरिको से बोल रहा हूँ।",
        "language_code": "hi-IN",  # the REST field is language_code, not target_language_code
        "model": "bulbul:v3",
        "speaker": "shubh",
        "speech_sample_rate": 22050,
        "output_audio_codec": "wav",
    }
    assert (result.audio_base64, result.mime_type, result.language_code) == (
        "UklGRg==", "audio/wav", "hi-IN"
    )  # fmt: skip
    assert result.speaker == "shubh" and not result.truncated
    assert result.characters == len("नमस्ते! मैं मैरिको से बोल रहा हूँ।")
    assert "UklGRg" not in repr(result)  # audio is kept out of logs


def test_assamese_has_no_tts_voice_and_is_refused_without_a_request() -> None:
    assert "as-IN" not in TTS_LANGUAGE_CODES and "hi-IN" in TTS_LANGUAGE_CODES
    client, recorder = sarvam()
    with pytest.raises(VoiceError) as caught:
        client.synthesize("নমস্কাৰ", language_code="as-IN")
    assert caught.value.code == "TTS_LANGUAGE_UNSUPPORTED"
    assert caught.value.stage == "tts"
    assert recorder.requests == []


def test_long_replies_are_cut_at_a_sentence_end() -> None:
    text = "Parachute 500 ml ke das piece. " * 120  # ~3600 characters
    cut, truncated = fit_tts_text(text)
    assert truncated and len(cut) <= TTS_MAX_CHARS and cut.endswith(".")
    assert fit_tts_text("Short reply.") == ("Short reply.", False)

    client, recorder = sarvam(httpx.Response(200, json={"audios": ["UklGRg=="]}))
    result = client.synthesize(text, language_code="hi-IN")
    assert result.truncated
    assert len(json.loads(recorder.requests[0].content)["text"]) <= TTS_MAX_CHARS


def test_blank_text_is_not_sent() -> None:
    client, recorder = sarvam()
    with pytest.raises(VoiceError) as caught:
        client.synthesize("   ", language_code="hi-IN")
    assert caught.value.code == "TTS_EMPTY_TEXT"
    assert recorder.requests == []


# ----------------------------------------------------------------------------- errors


@pytest.mark.parametrize(
    ("status", "body", "code", "retryable"),
    [
        (429, {"error": {"code": "insufficient_quota_error", "message": "No credits left"}},
         "SARVAM_QUOTA_EXHAUSTED", False),
        (403, {"error": {"code": "invalid_api_key_error", "message": "Invalid key"}},
         "SARVAM_AUTH_FAILED", False),
        (401, {"error": {"message": "Unauthorized"}}, "SARVAM_AUTH_FAILED", False),
        (429, {"error": {"code": "rate_limit_exceeded_error", "message": "Slow down"}},
         "SARVAM_RATE_LIMITED", True),
        (400, {"error": {"code": "invalid_request_error", "message": "Bad speaker"}},
         "SARVAM_BAD_REQUEST", False),
        (503, "upstream down", "SARVAM_UNAVAILABLE", True),
        (418, {}, "SARVAM_ERROR", False),
    ],
)  # fmt: skip
def test_http_errors_map_to_stable_codes(
    status: int, body: Any, code: str, retryable: bool
) -> None:
    response = (
        httpx.Response(status, json=body) if isinstance(body, dict)
        else httpx.Response(status, text=body)
    )  # fmt: skip
    client, _ = sarvam(response)
    with pytest.raises(VoiceError) as caught:
        client.synthesize("Haan ji.", language_code="hi-IN")
    error = caught.value
    assert (error.code, error.stage, error.status_code, error.retryable) == (
        code, "tts", status, retryable
    )  # fmt: skip
    assert KEY not in str(error.to_dict())


def test_a_key_echoed_by_the_server_is_scrubbed() -> None:
    echo = {"error": {"code": "invalid_api_key_error", "message": f"Key {KEY} is invalid"}}
    client, _ = sarvam(httpx.Response(403, json=echo))
    with pytest.raises(VoiceError) as caught:
        client.transcribe(wav_bytes(0.5), filename="turn.wav", content_type="audio/wav")
    assert caught.value.stage == "stt"
    assert KEY not in caught.value.message and "***" in caught.value.message
    assert KEY not in repr(client)


@pytest.mark.parametrize(
    ("exception", "code"),
    [
        (httpx.ReadTimeout("read timed out"), "SARVAM_TIMEOUT"),
        (httpx.ConnectError("connection refused"), "SARVAM_UNAVAILABLE"),
    ],
)
def test_transport_failures_are_retryable_voice_errors(exception: Exception, code: str) -> None:
    client, _ = sarvam(exception)
    with pytest.raises(VoiceError) as caught:
        client.transcribe(wav_bytes(0.5), filename="turn.wav", content_type="audio/wav")
    assert caught.value.code == code and caught.value.retryable
    assert caught.value.__cause__ is None  # raised `from None`: no httpx internals


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>not json</html>"),
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(200, json={"request_id": "no-transcript"}),
    ],
)
def test_malformed_stt_bodies_are_bad_responses(response: httpx.Response) -> None:
    client, _ = sarvam(response)
    with pytest.raises(VoiceError) as caught:
        client.transcribe(wav_bytes(0.5), filename="turn.wav", content_type="audio/wav")
    assert caught.value.code == "SARVAM_BAD_RESPONSE"


def test_tts_without_audio_is_a_bad_response() -> None:
    client, _ = sarvam(httpx.Response(200, json={"audios": []}))
    with pytest.raises(VoiceError) as caught:
        client.synthesize("Theek hai.", language_code="hi-IN")
    assert caught.value.code == "SARVAM_BAD_RESPONSE"


# ----------------------------------------------------------------------------- factory


def test_missing_key_gives_a_text_only_client() -> None:
    client = make_voice_client(settings(sarvam_api_key=None))
    assert isinstance(client, UnavailableVoiceClient)
    assert client.configured is False
    for stage, attempt in (
        ("stt", lambda: client.transcribe(b"x", filename="a.wav", content_type="audio/wav")),
        ("tts", lambda: client.synthesize("Haan ji.", language_code="hi-IN")),
    ):
        with pytest.raises(VoiceError) as caught:
            attempt()
        assert (caught.value.code, caught.value.stage) == ("VOICE_NOT_CONFIGURED", stage)
        assert "SARVAM_API_KEY" in caught.value.message


def test_key_from_settings_builds_a_configured_sarvam_client() -> None:
    client = make_voice_client(settings(sarvam_api_key=KEY, sarvam_tts_speaker="anushka",
                                        sarvam_stt_mode="codemix"))  # fmt: skip
    assert isinstance(client, SarvamVoiceClient) and client.configured
    assert (client.stt_model, client.stt_mode, client.tts_model, client.tts_speaker) == (
        "saaras:v3", "codemix", "bulbul:v3", "anushka"
    )  # fmt: skip
    assert KEY not in repr(client)
    client.close()
    with pytest.raises(ValueError):
        SarvamVoiceClient("")
