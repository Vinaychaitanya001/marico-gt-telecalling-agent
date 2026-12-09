"""Phase 3 voice: Sarvam speech-to-text and text-to-speech behind a small protocol."""

from marico_agent.voice.base import (
    SttResult,
    TtsResult,
    UnavailableVoiceClient,
    VoiceClient,
    VoiceError,
)
from marico_agent.voice.sarvam import SarvamVoiceClient, make_voice_client

__all__ = [
    "SarvamVoiceClient",
    "SttResult",
    "TtsResult",
    "UnavailableVoiceClient",
    "VoiceClient",
    "VoiceError",
    "make_voice_client",
]
