"""Checks on uploaded microphone audio before it is sent to Sarvam (which bills per second).

Empty, oversized, over-long, too-short and silent recordings are rejected locally, so no
credits are spent on them. Duration and loudness are measured for PCM WAV (what the
dashboard uploads); other formats (WebM/Opus straight from MediaRecorder) are size-checked
and passed through, since Sarvam accepts them.
"""

from __future__ import annotations

import io
import math
import sys
import wave
from array import array
from dataclasses import asdict, dataclass
from pathlib import PurePath
from typing import Any

from marico_agent.voice.base import VoiceError

MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_AUDIO_SECONDS = 30.0  # Sarvam's REST STT is for short clips (< 30 s)
MIN_AUDIO_SECONDS = 0.3
#: RMS below this (full scale = 1.0) is treated as silence, about -48 dBFS.
SILENCE_RMS = 0.004

_FORMATS_BY_TYPE = {
    "audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav", "audio/vnd.wave": "wav",
    "audio/webm": "webm", "video/webm": "webm", "audio/ogg": "ogg", "audio/opus": "opus",
    "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "mp4", "audio/x-m4a": "m4a",
    "audio/m4a": "m4a", "audio/aac": "aac", "audio/flac": "flac", "audio/x-flac": "flac",
}  # fmt: skip
_FORMATS_BY_SUFFIX = {
    ".wav": "wav", ".webm": "webm", ".ogg": "ogg", ".opus": "opus", ".mp3": "mp3",
    ".mp4": "mp4", ".m4a": "m4a", ".aac": "aac", ".flac": "flac",
}  # fmt: skip
CONTENT_TYPES = {
    "wav": "audio/wav", "webm": "audio/webm", "ogg": "audio/ogg", "opus": "audio/ogg",
    "mp3": "audio/mpeg", "mp4": "audio/mp4", "m4a": "audio/mp4", "aac": "audio/aac",
    "flac": "audio/flac",
}  # fmt: skip


@dataclass(frozen=True)
class AudioInfo:
    format: str
    content_type: str
    size_bytes: int
    duration_s: float | None = None
    rms: float | None = None
    sample_rate: int | None = None
    channels: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _fail(code: str, message: str) -> VoiceError:
    return VoiceError(code, message, stage="audio")


def _detect_format(data: bytes, content_type: str | None, filename: str | None) -> str:
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    base = (content_type or "").split(";")[0].strip().lower()
    if base in _FORMATS_BY_TYPE:
        return _FORMATS_BY_TYPE[base]
    suffix = PurePath(filename or "").suffix.lower()
    if suffix in _FORMATS_BY_SUFFIX:
        return _FORMATS_BY_SUFFIX[suffix]
    raise _fail(
        "AUDIO_FORMAT_UNSUPPORTED",
        f"Unsupported audio type {content_type or 'unknown'!r}; upload WAV or WebM.",
    )


def _pcm_rms(frames: bytes, sample_width: int) -> float | None:
    if sample_width == 2:
        samples = array("h")
        samples.frombytes(frames[: len(frames) - len(frames) % 2])
        if sys.byteorder == "big":
            samples.byteswap()
        scale = 32768.0
    elif sample_width == 1:
        samples = array("h", (b - 128 for b in frames))
        scale = 128.0
    else:
        return None
    if not samples:
        return 0.0
    step = max(1, len(samples) // 200_000)  # sample at most ~200k points
    picked = samples[::step]
    return math.sqrt(sum(s * s for s in picked) / len(picked)) / scale


def _inspect_wav(data: bytes) -> tuple[float, float | None, int, int] | None:
    try:
        with wave.open(io.BytesIO(data)) as wav:
            rate, channels, width = wav.getframerate(), wav.getnchannels(), wav.getsampwidth()
            frames = wav.readframes(wav.getnframes())
    except (wave.Error, EOFError):
        return None  # e.g. float WAV: let Sarvam decide
    if not rate:
        return None
    duration = len(frames) / (rate * channels * width) if channels and width else 0.0
    return duration, _pcm_rms(frames, width), rate, channels


def check_audio(data: bytes, *, content_type: str | None, filename: str | None) -> AudioInfo:
    """Validate an upload; raises `VoiceError` (stage "audio") instead of calling Sarvam."""
    if not data:
        raise _fail("AUDIO_EMPTY", "The recording is empty.")
    if len(data) > MAX_AUDIO_BYTES:
        raise _fail("AUDIO_TOO_LARGE", f"Recordings are limited to {MAX_AUDIO_BYTES // 2**20} MB.")
    fmt = _detect_format(data, content_type, filename)
    info = AudioInfo(fmt, CONTENT_TYPES[fmt], len(data))
    if fmt != "wav":
        return info
    measured = _inspect_wav(data)
    if measured is None:
        return info
    duration, rms, rate, channels = measured
    info = AudioInfo(fmt, CONTENT_TYPES[fmt], len(data), round(duration, 3),
                     None if rms is None else round(rms, 5), rate, channels)  # fmt: skip
    if duration > MAX_AUDIO_SECONDS:
        raise _fail(
            "AUDIO_TOO_LONG",
            f"{duration:.1f}s is longer than {MAX_AUDIO_SECONDS:.0f}s; speak one turn at a time.",
        )
    if duration < MIN_AUDIO_SECONDS:
        raise _fail("AUDIO_TOO_SHORT", "The recording is too short to contain speech.")
    if rms is not None and rms < SILENCE_RMS:
        raise _fail("AUDIO_SILENT", "No speech detected (the recording is silent).")
    return info
