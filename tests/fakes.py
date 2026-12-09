"""Offline test doubles: the scripted Gemini stand-in (re-exported from
marico_agent.agent.scripted, which the eval harness shares) and a fake Sarvam client."""

from __future__ import annotations

import base64
import io
import math
import struct
import wave
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from marico_agent.agent.scripted import (
    ScriptedLLM,
    Step,
    call,
    call_part,
    declared_tools,
    last_result,
    place_order_with,
    reply,
    say,
    tool_responses,
)
from marico_agent.voice.base import SttResult, TtsResult, VoiceError

__all__ = [
    "FAKE_TTS_AUDIO", "FakeVoiceClient", "ScriptedLLM", "Step", "call", "call_part",
    "declared_tools", "last_result", "place_order_with", "reply", "say", "tool_responses",
    "wav_bytes",
]  # fmt: skip


# ----------------------------------------------------------------------------- voice


FAKE_TTS_AUDIO = base64.b64encode(b"RIFF fake wav").decode()


@dataclass
class FakeVoiceClient:
    """An offline `VoiceClient`: queued transcripts, recorded TTS calls, injectable failures."""

    transcripts: deque[tuple[str, str | None]] = field(default_factory=deque)
    stt_calls: list[dict[str, Any]] = field(default_factory=list)
    tts_calls: list[tuple[str, str]] = field(default_factory=list)
    stt_error: VoiceError | None = None
    tts_error: VoiceError | None = None
    configured: bool = True

    def hear(self, transcript: str, language_code: str | None = "hi-IN") -> None:
        self.transcripts.append((transcript, language_code))

    def transcribe(
        self, audio: bytes, *, filename: str, content_type: str, language_code: str = "unknown"
    ) -> SttResult:
        call = {"bytes": len(audio), "filename": filename, "content_type": content_type,
                "language_code": language_code}  # fmt: skip
        self.stt_calls.append(call)
        if self.stt_error is not None:
            raise self.stt_error
        transcript, detected = self.transcripts.popleft()
        return SttResult(transcript=transcript, detected_language_code=detected, latency_ms=5,
                         language_probability=0.93, request_id="fake-stt")  # fmt: skip

    def synthesize(self, text: str, *, language_code: str) -> TtsResult:
        self.tts_calls.append((text, language_code))
        if self.tts_error is not None:
            raise self.tts_error
        return TtsResult(audio_base64=FAKE_TTS_AUDIO, mime_type="audio/wav",
                         language_code=language_code, speaker="shubh", latency_ms=7,
                         characters=len(text), request_id="fake-tts")  # fmt: skip


def wav_bytes(
    seconds: float = 1.0, *, amplitude: float = 0.3, rate: int = 16000, frequency: float = 220.0
) -> bytes:
    """A mono 16-bit PCM WAV: a sine tone, or silence with amplitude=0."""
    frames = int(seconds * rate)
    peak = amplitude * 32767
    samples = (round(peak * math.sin(2 * math.pi * frequency * n / rate)) for n in range(frames))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"".join(struct.pack("<h", s) for s in samples))
    return buffer.getvalue()
