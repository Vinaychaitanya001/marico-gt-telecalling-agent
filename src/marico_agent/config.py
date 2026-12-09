"""Single place for paths, business constants and environment settings."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# ---------------------------------------------------------------------------
# Business constants (agreed in design review)
# ---------------------------------------------------------------------------

#: Every Order_Date + Days_Since_Last_Order in the workbook equals this date, and every
#: inventory row is stamped with it. Using the wall clock would make every retailer overdue.
AS_OF_DATE = date(2026, 11, 20)

#: A SKU is "due" when Days_Since_Last_Order >= DUE_THRESHOLD_RATIO * Purchase_Frequency_Days.
DUE_THRESHOLD_RATIO = 0.8

#: Stock_Status bands. Mirrors the CHECK constraint in db/schema.sql.
LOW_STOCK_MAX_UNITS = 15

#: Days in a month for the suggested-quantity formula.
DAYS_PER_MONTH = 30

MAX_CROSS_SELL_PER_CALL = 1
MAX_ALTERNATIVES = 2

# ---------------------------------------------------------------------------
# Language support (Sarvam: saaras:v3 STT covers all 10 dataset languages;
# bulbul:v3 TTS covers 10 Indic languages + Indian English, but not Assamese).
# ---------------------------------------------------------------------------

LANGUAGE_CODES: dict[str, str] = {
    "Hindi": "hi-IN",
    "English": "en-IN",
    "Bengali": "bn-IN",
    "Tamil": "ta-IN",
    "Telugu": "te-IN",
    "Kannada": "kn-IN",
    "Malayalam": "ml-IN",
    "Marathi": "mr-IN",
    "Gujarati": "gu-IN",
    "Punjabi": "pa-IN",
    "Odia": "od-IN",
    "Assamese": "as-IN",
}

TTS_SUPPORTED_LANGUAGES = frozenset(
    {
        "Hindi",
        "English",
        "Bengali",
        "Tamil",
        "Telugu",
        "Kannada",
        "Malayalam",
        "Marathi",
        "Gujarati",
        "Punjabi",
        "Odia",
    }
)

#: Approved in design review: Assamese retailers hear Hindi.
TTS_FALLBACK_LANGUAGE = "Hindi"

#: gemini-3-flash-preview returned 404 on the live run; this model passed end to end.
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_SARVAM_STT_MODEL = "saaras:v3"
DEFAULT_SARVAM_TTS_MODEL = "bulbul:v3"
DEFAULT_SARVAM_STT_MODE = "transcribe"  # saaras modes: transcribe | codemix | translit | ...
DEFAULT_SARVAM_TTS_SPEAKER = "shubh"  # bulbul:v3 default voice
DEFAULT_SARVAM_TIMEOUT_S = 20.0

# Conversational agent (Phase 2)
DEFAULT_GEMINI_MAX_RETRIES = 4  # retries after the first attempt, on 429 / 5xx only
DEFAULT_GEMINI_MAX_RETRY_DELAY_S = 60.0  # a longer server-requested wait fails fast instead
DEFAULT_AGENT_MAX_TOOL_STEPS = 8  # model calls per retailer turn before a safe fallback line


# ---------------------------------------------------------------------------
# Environment settings
# ---------------------------------------------------------------------------


def _read_dotenv(path: Path) -> dict[str, str]:
    """KEY=VALUE pairs from a .env file via python-dotenv (no interpolation, no os.environ)."""
    if not path.is_file():
        return {}
    values = dotenv_values(path, interpolate=False, encoding="utf-8")
    return {key: value for key, value in values.items() if value is not None}


def _resolve(path_value: str) -> Path:
    path = Path(path_value)
    return path if path.is_absolute() else PROJECT_ROOT / path


@dataclass(frozen=True)
class Settings:
    xlsx_path: Path
    db_path: Path
    as_of_date: date
    gemini_model: str
    sarvam_stt_model: str
    sarvam_tts_model: str
    gemini_api_key: str | None = field(default=None, repr=False)
    sarvam_api_key: str | None = field(default=None, repr=False)
    gemini_thinking_level: str | None = None  # e.g. "low"; None keeps the model default
    gemini_max_retries: int = DEFAULT_GEMINI_MAX_RETRIES
    gemini_max_retry_delay_s: float = DEFAULT_GEMINI_MAX_RETRY_DELAY_S
    agent_max_tool_steps: int = DEFAULT_AGENT_MAX_TOOL_STEPS
    sarvam_stt_mode: str = DEFAULT_SARVAM_STT_MODE
    sarvam_tts_speaker: str = DEFAULT_SARVAM_TTS_SPEAKER
    sarvam_timeout_s: float = DEFAULT_SARVAM_TIMEOUT_S


def load_settings(env_file: Path | None = None) -> Settings:
    """Settings from the process environment, falling back to `.env`, then defaults."""
    file_values = _read_dotenv(env_file or PROJECT_ROOT / ".env")

    def get(key: str, default: str | None = None) -> str | None:
        value = os.environ.get(key, file_values.get(key))
        return value if value not in (None, "") else default

    return Settings(
        xlsx_path=_resolve(get("MARICO_XLSX_PATH", "Marico_Synthetic_Data.xlsx")),
        db_path=_resolve(get("MARICO_DB_PATH", "data/marico.db")),
        as_of_date=date.fromisoformat(get("AS_OF_DATE", AS_OF_DATE.isoformat())),
        gemini_model=get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL),
        sarvam_stt_model=get("SARVAM_STT_MODEL", DEFAULT_SARVAM_STT_MODEL),
        sarvam_tts_model=get("SARVAM_TTS_MODEL", DEFAULT_SARVAM_TTS_MODEL),
        gemini_api_key=get("GEMINI_API_KEY"),
        sarvam_api_key=get("SARVAM_API_KEY"),
        gemini_thinking_level=get("GEMINI_THINKING_LEVEL"),
        gemini_max_retries=int(get("GEMINI_MAX_RETRIES", str(DEFAULT_GEMINI_MAX_RETRIES))),
        gemini_max_retry_delay_s=float(
            get("GEMINI_MAX_RETRY_DELAY_S", str(DEFAULT_GEMINI_MAX_RETRY_DELAY_S))
        ),
        agent_max_tool_steps=int(get("AGENT_MAX_TOOL_STEPS", str(DEFAULT_AGENT_MAX_TOOL_STEPS))),
        sarvam_stt_mode=get("SARVAM_STT_MODE", DEFAULT_SARVAM_STT_MODE),
        sarvam_tts_speaker=get("SARVAM_TTS_SPEAKER", DEFAULT_SARVAM_TTS_SPEAKER),
        sarvam_timeout_s=float(get("SARVAM_TIMEOUT_S", str(DEFAULT_SARVAM_TIMEOUT_S))),
    )
