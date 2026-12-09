"""TTS language choice per reply (CS05 English switch, Assamese -> Hindi fallback), script
checks for brand spelling, and local audio checks that save Sarvam credits."""

from __future__ import annotations

import pytest

from fakes import wav_bytes
from helpers import window_start
from marico_agent.calls import start_call
from marico_agent.db.repository import Repository
from marico_agent.domain.session import CallSession
from marico_agent.voice.audio import MAX_AUDIO_BYTES, check_audio
from marico_agent.voice.base import VoiceError
from marico_agent.voice.language import (
    choose_tts_language,
    looks_english,
    mixed_script_words,
    text_language_code,
)

ASSAMESE_RETAILERS = ["R020", "R040", "R060", "R080", "R100"]


def session_for(repo: Repository, retailer_id: str) -> CallSession:
    return start_call(repo, retailer_id, simulated_time=window_start(repo, retailer_id))


# ----------------------------------------------------------------------------- TTS language


def test_hindi_retailer_hears_hindi_for_devanagari_and_romanised_replies(repo: Repository) -> None:
    session = session_for(repo, "R003")
    devanagari = choose_tts_language("जी, पैराशूट 500 ml के 10 पीस भेज दूँ?", session)
    assert (devanagari.language_code, devanagari.reason, devanagari.fallback_applied) == (
        "hi-IN", "reply_in_devanagari", False
    )  # fmt: skip
    romanised = choose_tts_language("Haan ji, Parachute 500 ml ke 10 piece bhej doon?", session)
    assert romanised.language_code == "hi-IN"
    assert romanised.reason == "romanised_reply_uses_session_voice"


def test_caller_switching_to_english_switches_the_voice(repo: Repository) -> None:
    """CS05: the retailer says "let's continue in English"; the agent answers in English."""
    session = session_for(repo, "R003")
    reply = "Sure, we can continue in English. How many packs of Saffola Gold would you like?"
    switched = choose_tts_language(reply, session, heard_language_code="en-IN")
    assert (switched.language_code, switched.reason) == ("en-IN", "caller_switched_to_english")
    assert choose_tts_language(reply, session).reason == "reply_in_english"
    # A Latin reply with no vocabulary signal follows what the caller was heard speaking.
    neutral = "Saffola Gold 1 L: 5."
    assert (
        choose_tts_language(neutral, session, heard_language_code="en-IN").language_code == "en-IN"
    )
    assert (
        choose_tts_language(neutral, session, heard_language_code="hi-IN").language_code == "hi-IN"
    )


@pytest.mark.parametrize("retailer_id", ASSAMESE_RETAILERS)
def test_assamese_retailers_hear_the_hindi_voice_with_the_fallback_flag(
    repo: Repository, retailer_id: str
) -> None:
    session = session_for(repo, retailer_id)
    assert session.preferred_language == "Assamese"
    assert (session.tts_language_code, session.tts_fallback_applied) == ("hi-IN", True)
    for reply in ("नमस्ते! मैं मैरिको से बोल रहा हूँ।", "Namaste ji, Marico se bol raha hoon."):
        choice = choose_tts_language(reply, session)
        assert (choice.language_code, choice.fallback_applied) == ("hi-IN", True)
        assert "Assamese has no TTS voice" in choice.reason


def test_assamese_script_is_read_by_the_bengali_voice(repo: Repository) -> None:
    choice = choose_tts_language("নমস্কাৰ, আপুনি কেনে আছে?", session_for(repo, "R020"))
    assert (choice.language_code, choice.requested_language_code) == ("bn-IN", "bn-IN")
    assert choice.fallback_applied


def test_english_reply_to_an_assamese_retailer_is_not_a_fallback(repo: Repository) -> None:
    choice = choose_tts_language(
        "Thank you, your order is confirmed.",
        session_for(repo, "R020"),
        heard_language_code="en-IN",
    )
    assert (choice.language_code, choice.fallback_applied) == ("en-IN", False)


def test_marathi_and_tamil_replies_get_their_own_voices(repo: Repository) -> None:
    marathi = choose_tts_language("होय, पॅराशूट पाठवतो.", session_for(repo, "R008"))
    assert marathi.language_code == "mr-IN"
    tamil = choose_tts_language("வணக்கம், மாரிகோ நிறுவனத்திலிருந்து அழைக்கிறேன்.",
                                session_for(repo, "R010"))  # fmt: skip
    assert tamil.language_code == "ta-IN"


# ----------------------------------------------------------------------------- script checks


def test_mixed_script_words_are_flagged() -> None:
    assert mixed_script_words("मारico का नया तेल") == ["मारico"]
    assert mixed_script_words("मैरिको का नया तेल, Marico Parachute 500 ml") == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("बस इतना ही", "hi-IN"),
        ("Let's continue in English please", "en-IN"),
        ("haan ji bhej do", "hi-IN"),
        ("500 ml", "hi-IN"),
    ],
)
def test_text_language_code(text: str, expected: str) -> None:
    assert text_language_code(text, default_code="hi-IN") == expected


def test_marathi_devanagari_is_tagged_marathi() -> None:
    assert (
        text_language_code("होय पाठवा", default_code="mr-IN", preferred_language="Marathi")
        == "mr-IN"
    )


def test_looks_english() -> None:
    assert looks_english("Could you send ten pieces to my shop?") is True
    assert looks_english("Haan ji, das piece bhej do") is False
    assert looks_english("Parachute 500") is None


@pytest.mark.parametrize(
    "hinglish",
    [
        "Saffola Oats 500 gram, 13 piece, total 1976 rupaye. Confirm karoon?",
        "Maaf kijiye, abhi sirf 13 piece available hain. 13 kar doon?",
        "Order ho gaya, 1976 rupaye. Dhanyavaad!",
        "Saffola Oats 500 gram pichhli baar 15 liye the. Kitne bhejun?",
        "Sorry, stock available nahi hai. Please kal call karein?",
    ],
)
def test_hinglish_with_borrowed_shop_words_keeps_the_hindi_voice(
    repo: Repository, hinglish: str
) -> None:
    assert looks_english(hinglish) is False
    assert choose_tts_language(hinglish, session_for(repo, "R003")).language_code == "hi-IN"


@pytest.mark.parametrize(
    "english",
    [
        "Sure, we can continue in English. How many packs of Saffola Gold would you like?",
        "Thank you, your order is confirmed.",
        "Let's continue in English. Please send Saffola Gold 1 litre, 5 packs.",
    ],
)
def test_english_sentences_are_recognised(english: str) -> None:
    assert looks_english(english) is True


# ----------------------------------------------------------------------------- audio checks


def test_a_spoken_wav_passes_with_measurements() -> None:
    info = check_audio(wav_bytes(1.2), content_type="audio/wav", filename="turn.wav")
    assert (info.format, info.content_type, info.sample_rate, info.channels) == (
        "wav", "audio/wav", 16000, 1
    )  # fmt: skip
    assert info.duration_s == pytest.approx(1.2, abs=0.01)
    assert info.rms == pytest.approx(0.3 / 2**0.5, rel=0.05)


@pytest.mark.parametrize(
    ("data", "content_type", "code"),
    [
        (b"", "audio/wav", "AUDIO_EMPTY"),
        (wav_bytes(1.0, amplitude=0.0), "audio/wav", "AUDIO_SILENT"),
        (wav_bytes(0.1), "audio/wav", "AUDIO_TOO_SHORT"),
        (wav_bytes(30.5, rate=8000), "audio/wav", "AUDIO_TOO_LONG"),
        (b"\x1aE\xdf\xa3" + b"\0" * MAX_AUDIO_BYTES, "audio/webm", "AUDIO_TOO_LARGE"),
        (b"hello", "text/plain", "AUDIO_FORMAT_UNSUPPORTED"),
    ],
)
def test_unusable_recordings_are_rejected_locally(
    data: bytes, content_type: str, code: str
) -> None:
    with pytest.raises(VoiceError) as caught:
        check_audio(data, content_type=content_type, filename="turn.bin")
    assert (caught.value.code, caught.value.stage) == (code, "audio")


def test_webm_from_media_recorder_passes_through_unmeasured() -> None:
    info = check_audio(b"\x1aE\xdf\xa3" + b"\x42" * 2048, content_type="audio/webm;codecs=opus",
                       filename="blob")  # fmt: skip
    assert (info.format, info.content_type, info.duration_s) == ("webm", "audio/webm", None)


def test_wav_is_recognised_by_its_header_whatever_the_label() -> None:
    info = check_audio(wav_bytes(0.5), content_type="application/octet-stream", filename="blob")
    assert info.format == "wav"
