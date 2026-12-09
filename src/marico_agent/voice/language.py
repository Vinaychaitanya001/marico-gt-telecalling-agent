"""Which voice speaks a reply, language tags for transcript bubbles, and script checks.

The voice must match the text it reads: a Devanagari reply needs hi-IN, an English reply
en-IN (CS05: the caller switched), and the 5 Assamese retailers hear hi-IN because Sarvam
TTS has no Assamese voice. Romanised Hindi ("haan ji, bhej deta hoon") keeps the session's
voice. Decisions are deterministic and explained in `reason` for the audit log.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any

from marico_agent.config import LANGUAGE_CODES, TTS_FALLBACK_LANGUAGE, TTS_SUPPORTED_LANGUAGES
from marico_agent.domain.session import CallSession
from marico_agent.domain.text import normalise_speech

TTS_LANGUAGE_CODES = frozenset(LANGUAGE_CODES[name] for name in TTS_SUPPORTED_LANGUAGES)
TTS_FALLBACK_CODE = LANGUAGE_CODES[TTS_FALLBACK_LANGUAGE]

_SCRIPT_BLOCKS = (
    (0x0900, 0x097F, "Devanagari"),
    (0x0980, 0x09FF, "Bengali"),
    (0x0A00, 0x0A7F, "Gurmukhi"),
    (0x0A80, 0x0AFF, "Gujarati"),
    (0x0B00, 0x0B7F, "Odia"),
    (0x0B80, 0x0BFF, "Tamil"),
    (0x0C00, 0x0C7F, "Telugu"),
    (0x0C80, 0x0CFF, "Kannada"),
    (0x0D00, 0x0D7F, "Malayalam"),
)
_SCRIPT_LANGUAGE = {
    "Bengali": "bn-IN", "Gurmukhi": "pa-IN", "Gujarati": "gu-IN", "Odia": "od-IN",
    "Tamil": "ta-IN", "Telugu": "te-IN", "Kannada": "kn-IN", "Malayalam": "ml-IN",
}  # fmt: skip

#: Grammar words that mark Latin-script text as English. Shop words that Hinglish borrows
#: every day ("order", "total", "confirm", "stock", "piece", "available", "sorry", "please")
#: are deliberately left out, as are words shared with romanised Hindi ("the", "do", "to",
#: "is", "in", "main"): "13 piece, total 1976 rupaye. Confirm karoon?" is Hindi.
ENGLISH_WORDS = frozenset(
    {
        "are", "was", "were", "will", "would", "you", "your", "we", "my", "our", "it",
        "this", "that", "what", "which", "how", "many", "much", "want", "need", "yes", "sure",
        "thank", "great", "good", "morning", "afternoon", "evening", "speaking", "can",
        "could", "shall", "does", "have", "has", "and", "for", "with", "of", "be", "am",
        "let", "lets", "continue", "english", "only", "just", "all", "nothing", "else",
        "like", "there", "here", "any", "anything", "some", "should"
    }
)  # fmt: skip
#: Words that mark Latin-script text as romanised Hindi (Hinglish).
HINGLISH_WORDS = frozenset(
    {
        "haan", "han", "haanji", "nahi", "nahin", "hai", "hain", "ho", "hoga", "hogi", "ji",
        "kya", "kar", "karo", "karna", "karoon", "karun", "karu", "karenge", "kariye",
        "karein", "kijiye", "lijiye", "do", "doon", "dun", "dijiye", "bhej", "bhejo",
        "bhejun", "bhejoon", "bhejiye", "theek", "thik", "sahi", "bilkul", "zaroor", "aap",
        "aapka", "aapke", "aapki", "mera", "meri", "hum", "hoon", "tha", "thi", "ke",
        "ka", "ki", "ko", "se", "mein", "pe", "par", "bhi", "aur", "kuch", "sirf", "kitne",
        "kitna", "chahiye", "rupaye", "rupay", "rupye", "namaste", "dhanyavaad",
        "dhanyawad", "shukriya", "acha", "achha", "accha", "bas", "abhi", "ab", "aaj", "kal",
        "baad", "pehle", "wala", "wali", "wale", "gaya", "gayi", "gaye", "diya", "liya",
        "liye", "raha", "rahi", "rahe", "sakte", "batao", "bataiye", "boliye", "bolo",
        "pichhli", "baar", "maaf", "toh"
    }
)  # fmt: skip


def char_script(ch: str) -> str | None:
    code = ord(ch)
    for start, end, name in _SCRIPT_BLOCKS:
        if start <= code <= end:
            return name
    if ch.isalpha() and code < 0x0250:  # Basic Latin + Latin-1 + Latin Extended-A/B
        return "Latin"
    return None


def dominant_script(text: str) -> str | None:
    counts = Counter(s for s in map(char_script, text) if s)
    return counts.most_common(1)[0][0] if counts else None


def mixed_script_words(text: str) -> list[str]:
    """Words whose letters come from two scripts (e.g. "मारico"): TTS mispronounces them."""
    found = []
    for word in text.split():
        scripts = {s for s in map(char_script, word) if s}
        if len(scripts) > 1:
            found.append(word)
    return found


def looks_english(text: str) -> bool | None:
    """True for English, False for romanised Hindi, None when there is no signal."""
    tokens = [t for t in normalise_speech(text).split() if t.isascii()]
    english = sum(t in ENGLISH_WORDS for t in tokens)
    hinglish = sum(t in HINGLISH_WORDS for t in tokens)
    if english == hinglish == 0:
        return None
    return english > hinglish


def text_language_code(text: str, *, default_code: str, preferred_language: str = "") -> str:
    """Best-effort language tag for a line of text (used for transcript bubbles)."""
    script = dominant_script(text)
    if script == "Devanagari":
        return "mr-IN" if preferred_language == "Marathi" else "hi-IN"
    if script in _SCRIPT_LANGUAGE:
        return _SCRIPT_LANGUAGE[script]
    if script == "Latin" and looks_english(text):
        return "en-IN"
    return default_code


@dataclass(frozen=True)
class TtsLanguageChoice:
    language_code: str  # what the TTS voice will speak
    requested_language_code: str  # what the text called for, before any fallback
    reason: str
    fallback_applied: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def choose_tts_language(
    reply_text: str, session: CallSession, *, heard_language_code: str | None = None
) -> TtsLanguageChoice:
    """Pick the TTS language for one agent reply.

    1. The reply's script decides when it is Indic (Devanagari -> hi-IN, or mr-IN for a
       Marathi retailer; Tamil script -> ta-IN; ...).
    2. Latin text: English (by vocabulary, or the caller was just heard in en-IN) -> en-IN;
       otherwise it is romanised Hindi etc. and keeps the session's voice.
    3. Anything TTS cannot speak (Assamese) falls back to the session voice (Hindi).
    """
    session_code = session.tts_language_code
    script = dominant_script(reply_text)
    if script == "Devanagari":
        requested = "mr-IN" if session.preferred_language == "Marathi" else "hi-IN"
        reason = "reply_in_devanagari"
    elif script == "Bengali" and session.preferred_language == "Assamese":
        # Assamese text uses the Bengali-Assamese script; the Bengali voice can read it.
        requested, reason = "bn-IN", "assamese_script_read_by_bengali_voice"
    elif script in _SCRIPT_LANGUAGE:
        requested, reason = _SCRIPT_LANGUAGE[script], f"reply_in_{script.lower()}_script"
    elif script == "Latin":
        english = looks_english(reply_text)
        if english or (english is None and heard_language_code == "en-IN"):
            requested = "en-IN"
            reason = (
                "caller_switched_to_english"
                if heard_language_code == "en-IN"
                else "reply_in_english"
            )
        else:
            requested, reason = session_code, "romanised_reply_uses_session_voice"
    else:
        requested, reason = session_code, "no_script_signal_uses_session_voice"

    code, fallback = requested, False
    if requested not in TTS_LANGUAGE_CODES:
        code = session_code if session_code in TTS_LANGUAGE_CODES else TTS_FALLBACK_CODE
        fallback, reason = True, f"{reason}; {requested} has no TTS voice"
    if session.tts_fallback_applied and code == session_code:
        fallback = True  # e.g. an Assamese retailer hearing the Hindi voice
        reason += f"; preferred {session.preferred_language} has no TTS voice"
    if script == "Bengali" and session.preferred_language == "Assamese":
        fallback = True
    return TtsLanguageChoice(code, requested, reason, fallback)
