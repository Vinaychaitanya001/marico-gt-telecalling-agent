"""The FastAPI dashboard end to end, offline: scripted Gemini, fake Sarvam, real tools and a
per-call copy of the real database."""

from __future__ import annotations

import hashlib
import json
import re
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fakes import (
    FAKE_TTS_AUDIO,
    FakeVoiceClient,
    ScriptedLLM,
    call,
    call_part,
    place_order_with,
    reply,
    say,
    wav_bytes,
)
from helpers import PRE_VERIFICATION_TOOLS, XLSX_NAME
from marico_agent.config import AS_OF_DATE, PROJECT_ROOT, Settings
from marico_agent.tools.schemas import OmsOrder
from marico_agent.voice.base import VoiceError
from marico_agent.web.app import create_app

GEMINI_SECRET = "gk-test-should-never-be-served"
SARVAM_SECRET = "sk-test-should-never-be-served"
CONFIRM = "Haan ji, Friends Provisions hi hai."
GREETING = "Namaste! Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?"
HINDI_GREETING = "नमस्ते! मैं मैरिको से बोल रहा हूँ। क्या नेशनल एजेंसी से बात हो रही है?"


def order_llm() -> ScriptedLLM:
    """R003 at D001: Saffola Oats 500 g (P009) has 13 units at Rs 152."""
    return ScriptedLLM(
        say(GREETING),
        call("confirm_identity", caller_statement=CONFIRM, signature=b"sig-confirm"),
        say("Dhanyavaad! Saffola Oats 500 gram pichhli baar 15 liye the. Kitne bhejun?"),
        call("set_line_quantity", sku_id="P009", quantity_units=15, spoken_quantity="15 piece"),
        say("Maaf kijiye, abhi sirf 13 piece available hain. 13 kar doon?"),
        call("set_line_quantity", sku_id="P009", quantity_units=13, spoken_quantity="13 kar do"),
        call("get_order_summary"),
        say("Saffola Oats 500 gram, 13 piece, total 1976 rupaye. Confirm karoon?"),
        place_order_with("Haan, bhej do."),
        reply("Order ho gaya, 1976 rupaye. Dhanyavaad!",
              call_part("end_call", signature=b"sig-end", outcome="ORDER_PLACED")),
    )  # fmt: skip


def ticking_clock(step: float = 0.1) -> Callable[[], float]:
    now = [0.0]

    def clock() -> float:
        now[0] += step
        return now[0]

    return clock


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass
class Web:
    client: TestClient
    app: FastAPI
    voice: FakeVoiceClient
    llms: deque[ScriptedLLM] = field(default_factory=deque)
    created: list[ScriptedLLM] = field(default_factory=list)

    @property
    def manager(self) -> Any:
        return self.app.state.service.manager

    def start(self, retailer_id: str = "R003", **body: Any) -> httpx.Response:
        return self.client.post("/api/calls", json={"retailer_id": retailer_id, **body})

    def start_ok(self, retailer_id: str = "R003", *steps: Any, **body: Any) -> dict[str, Any]:
        self.llms.append(ScriptedLLM(*steps) if steps else ScriptedLLM(say(GREETING)))
        response = self.start(retailer_id, **body)
        assert response.status_code == 201, response.text
        return response.json()

    def text(self, call_id: str, text: str, **body: Any) -> httpx.Response:
        return self.client.post(f"/api/calls/{call_id}/turn/text", json={"text": text, **body})

    def audio(
        self,
        call_id: str,
        data: bytes | None = None,
        *,
        content_type: str = "audio/wav",
        filename: str = "turn.wav",
        **form: Any,
    ) -> httpx.Response:
        fields = {k: str(v).lower() if isinstance(v, bool) else v for k, v in form.items()}
        audio = wav_bytes(1.0) if data is None else data
        return self.client.post(
            f"/api/calls/{call_id}/turn/audio",
            files={"file": (filename, audio, content_type)},
            data=fields,
        )


def test_settings(db_path: Path, *, keys: bool = True) -> Settings:
    return Settings(
        xlsx_path=PROJECT_ROOT / XLSX_NAME,
        db_path=db_path,
        as_of_date=AS_OF_DATE,
        gemini_model="gemini-3.5-flash-lite",
        sarvam_stt_model="saaras:v3",
        sarvam_tts_model="bulbul:v3",
        gemini_api_key=GEMINI_SECRET if keys else None,
        sarvam_api_key=SARVAM_SECRET if keys else None,
    )


test_settings.__test__ = False  # a helper, not a test


@pytest.fixture
def make_web(built_db: tuple[Path, Any]) -> Callable[..., AbstractContextManager[Web]]:
    @contextmanager
    def _make(
        *, keys: bool = True, fake_llm: bool = True, fake_voice: bool = True, max_calls: int = 10
    ) -> Iterator[Web]:
        voice = FakeVoiceClient()
        llms: deque[ScriptedLLM] = deque()
        created: list[ScriptedLLM] = []

        def factory() -> ScriptedLLM:
            llm = llms.popleft() if llms else ScriptedLLM()
            created.append(llm)
            return llm

        app = create_app(
            test_settings(built_db[0], keys=keys),
            source_db=built_db[0],
            llm_factory=factory if fake_llm else None,
            voice_client=voice if fake_voice else None,
            max_calls=max_calls,
            clock=ticking_clock(),
        )
        with TestClient(app) as client:
            yield Web(client=client, app=app, voice=voice, llms=llms, created=created)

    return _make


@pytest.fixture
def web(make_web: Callable[..., AbstractContextManager[Web]]) -> Iterator[Web]:
    with make_web() as instance:
        yield instance


def error(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["ok"] is False and body["error"]["code"] == code, body
    return body["error"]


# ----------------------------------------------------------------------------- page + catalogue


def test_dashboard_page_has_the_four_panes(web: Web) -> None:
    response = web.client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    html = response.text
    for element_id in ("pane-transcript", "pane-tools", "pane-state", "pane-cart", "btn-mic",
                       "text-input", "retailer-search", "sim-time", "btn-start", "btn-reset",
                       "btn-voice"):  # fmt: skip
        assert f'id="{element_id}"' in html
    assert "Hold / Click to Speak" in html and "Copy JSON" in html
    # Server text is only ever rendered via textContent: no HTML-parsing sinks in the page.
    assert not re.search(r"\.(innerHTML|outerHTML)\s*=|insertAdjacentHTML|document\.write", html)


def test_config_reports_models_and_never_keys(web: Web) -> None:
    response = web.client.get("/api/config")
    assert response.status_code == 200
    body = response.json()
    assert body["gemini_model"] == "gemini-3.5-flash-lite"
    assert (body["stt_model"], body["tts_model"], body["tts_speaker"]) == (
        "saaras:v3", "bulbul:v3", "shubh"
    )  # fmt: skip
    assert body["llm_configured"] and body["voice_configured"]
    assert {"code": "as-IN", "language": "Assamese"} in body["stt_languages"]
    assert GEMINI_SECRET not in response.text and SARVAM_SECRET not in response.text
    assert not any("key" in name for name in body)


def test_retailer_list_flags_dnc_window_language_and_fallback(web: Web) -> None:
    body = web.client.get("/api/retailers", params={"simulated_time": "15:30"}).json()
    rows = {row["retailer_id"]: row for row in body["retailers"]}
    assert len(rows) == body["counts"]["total"] == 100
    assert body["counts"]["do_not_call"] == 3 and body["counts"]["tts_fallback"] == 5

    assert rows["R001"]["do_not_call"] and rows["R001"]["status"] == "DO_NOT_CALL"
    r003 = rows["R003"]
    assert (r003["calling_window"], r003["within_calling_window"], r003["preferred_language"]) == (
        "15:00-17:00", True, "Hindi"
    )  # fmt: skip
    r020 = rows["R020"]
    assert r020["preferred_language"] == "Assamese"
    assert (r020["tts_language_code"], r020["tts_fallback_applied"]) == ("hi-IN", True)
    for row in rows.values():
        assert row["status"] in {"ELIGIBLE", "DO_NOT_CALL", "OUTSIDE_CALLING_WINDOW", "NOT_DUE"}
        assert row["eligible"] == (row["status"] == "ELIGIBLE")

    assert [p["retailer_id"] for p in body["presets"]] == ["R003", "R001", "R020"]
    assert body["presets"][0]["simulated_time"] == "15:00"  # start of R003's window
    assert [s["scenario_id"] for s in body["scenarios"]] == [f"CS{n:02d}" for n in range(1, 20)]
    assert all(s["sample_utterance"] for s in body["scenarios"])


def test_eligibility_follows_the_simulated_time(web: Web) -> None:
    morning = web.client.get("/api/retailers", params={"simulated_time": "09:00"}).json()
    r003 = next(r for r in morning["retailers"] if r["retailer_id"] == "R003")
    assert (r003["status"], r003["eligible"]) == ("OUTSIDE_CALLING_WINDOW", False)


@pytest.mark.parametrize("bad", ["25:00", "9:00", "noon"])
def test_retailers_rejects_a_bad_time(web: Web, bad: str) -> None:
    error(web.client.get("/api/retailers", params={"simulated_time": bad}), 422, "INVALID_REQUEST")


# ----------------------------------------------------------------------------- refusals


def test_dnc_retailer_is_refused_before_any_llm_or_call_copy(web: Web) -> None:
    refused = error(web.start("R001"), 409, "DO_NOT_CALL")
    assert refused["details"]["simulated_time"]
    assert web.created == []  # no LLM client was even built
    assert len(web.manager) == 0
    assert not list(web.manager.workdir.glob("call-*"))


def test_outside_window_unknown_and_malformed_requests_are_refused(web: Web) -> None:
    error(web.start("R003", simulated_time="09:00"), 409, "OUTSIDE_CALLING_WINDOW")
    error(web.start("R999"), 404, "UNKNOWN_RETAILER")
    invalid = error(web.start("X1"), 422, "INVALID_REQUEST")
    assert invalid["details"]["errors"][0]["field"] == "body.retailer_id"
    error(web.client.post("/api/calls", json={"retailer_id": "R003", "extra": 1}),
          422, "INVALID_REQUEST")  # fmt: skip
    assert web.created == [] and len(web.manager) == 0


def test_unknown_call_ids_are_404(web: Web) -> None:
    error(web.text("CALL-NOPE", "hello"), 404, "CALL_NOT_FOUND")
    error(web.audio("CALL-NOPE"), 404, "CALL_NOT_FOUND")
    error(web.client.get("/api/calls/CALL-NOPE"), 404, "CALL_NOT_FOUND")
    error(web.client.get("/api/calls/CALL-NOPE/brief"), 404, "CALL_NOT_FOUND")
    error(web.client.delete("/api/calls/CALL-NOPE"), 404, "CALL_NOT_FOUND")


# ----------------------------------------------------------------------------- full order


def test_voice_order_lifecycle_from_greeting_to_oms_json(web: Web, built_db: tuple) -> None:
    source_hash = sha256(built_db[0])
    web.llms.append(order_llm())

    # Start: greeting spoken in Hindi; privacy gate closed; only pre-verification tools.
    started = web.start("r003", voice_output=True)
    assert started.status_code == 201, started.text
    body = started.json()
    call_id = body["call_id"]
    assert (body["agent"]["text"], body["retailer"], body["stt"]) == (GREETING, None, None)
    assert body["voice"]["audio_base64"] == FAKE_TTS_AUDIO
    assert (body["voice"]["language_code"], body["voice"]["mime_type"]) == ("hi-IN", "audio/wav")
    assert body["latency"] == {"stt_ms": None, "llm_ms": 100, "tts_ms": 100, "total_ms": 200}
    state = body["state"]
    assert (state["retailer_id"], state["simulated_time"]) == ("R003", "15:00")
    assert (state["identity_status"], state["brief_unlocked"]) == ("UNVERIFIED", False)
    assert set(state["available_tools"]) == PRE_VERIFICATION_TOOLS
    assert state["cart"]["lines"] == [] and state["order"] is None

    locked = error(web.client.get(f"/api/calls/{call_id}/brief"), 403, "IDENTITY_NOT_VERIFIED")
    assert locked["details"]["privacy_gate"] == "LOCKED"

    # Turn 1 (audio): identity confirmed by voice.
    web.voice.hear(CONFIRM, "hi-IN")
    turn1 = web.audio(call_id).json()
    assert turn1["retailer"]["text"] == CONFIRM
    assert (turn1["retailer"]["source"], turn1["retailer"]["language_code"]) == ("audio", "hi-IN")
    assert turn1["stt"]["detected_language_code"] == "hi-IN"
    assert turn1["agent"]["turn_index"] == turn1["retailer"]["turn_index"] + 1
    assert [(c["name"], c["ok"]) for c in turn1["tool_calls"]] == [("confirm_identity", True)]
    assert turn1["latency"]["stt_ms"] == 100 and turn1["latency"]["total_ms"] == 300
    assert (turn1["state"]["identity_status"], turn1["state"]["brief_unlocked"]) == (
        "VERIFIED", True
    )  # fmt: skip
    assert turn1["state"]["available_tool_count"] > len(PRE_VERIFICATION_TOOLS)
    assert "state_change" in [e["type"] for e in turn1["events"]]
    assert web.voice.stt_calls[-1] == {
        "bytes": len(wav_bytes(1.0)),
        "filename": "turn.wav",
        "content_type": "audio/wav",
        "language_code": "unknown",
    }

    unlocked = web.client.get(f"/api/calls/{call_id}/brief").json()
    assert unlocked["privacy_gate"] == "UNLOCKED"
    assert unlocked["brief"]["retailer"]["retailer_id"] == "R003"
    assert unlocked["brief"]["replenishment"]

    # Turn 2 (text): 15 is more than the 13 in stock -> EXCEEDS_STOCK, nothing added.
    turn2 = web.text(call_id, "Saffola Oats 500 gram 15 piece bhej do.").json()
    assert turn2["retailer"]["source"] == "text" and turn2["latency"]["stt_ms"] is None
    (rejected,) = turn2["tool_calls"]
    assert (rejected["name"], rejected["ok"], rejected["error_code"]) == (
        "set_line_quantity", False, "EXCEEDS_STOCK"
    )  # fmt: skip
    result = next(e for e in turn2["events"] if e["type"] == "tool_result")
    assert result["payload"]["error"]["details"]["available"] == 13
    assert turn2["state"]["cart"]["lines"] == []

    # Turn 3 (text): 13 + stop cue -> cart, read-back pending.
    turn3 = web.text(call_id, "Theek hai, 13 kar do. Bas itna hi.").json()
    cart = turn3["state"]["cart"]
    (line,) = cart["lines"]
    assert (line["sku_id"], line["quantity_units"], line["unit_billing_price_inr"],
            line["line_value_inr"]) == ("P009", 13, 152, 1976)  # fmt: skip
    assert (cart["total_value_inr"], cart["pricing_basis"]) == (1976, "DISTRIBUTOR_BILLING_PRICE")
    assert "mrp" not in json.dumps(cart).lower()
    assert turn3["state"]["confirmation_state"] == "READ_BACK_PENDING"
    assert cart["pending_summary_id"].startswith("SUM-")
    assert [e["type"] for e in turn3["events"]].count("cart_update") == 1

    # Turn 4 (audio): "haan, bhej do" -> order placed, call ended.
    web.voice.hear("Haan, bhej do.", "hi-IN")
    turn4 = web.audio(call_id, voice_output=True).json()
    assert [(c["name"], c["ok"]) for c in turn4["tool_calls"]] == [
        ("place_order", True), ("end_call", True)
    ]  # fmt: skip
    assert turn4["agent"]["ended"] and turn4["state"]["ended"]
    assert turn4["state"]["outcome"] == "ORDER_PLACED"
    assert turn4["state"]["confirmation_state"] == "PLACED"
    order = OmsOrder.model_validate(turn4["state"]["order"])
    assert order.order_id == turn4["state"]["placed_order_id"]
    assert (order.order_value_inr, order.total_units) == (1976, 13)
    assert order.confirmation.confirmation_utterance == "Haan, bhej do."
    assert "order_placed" in [e["type"] for e in turn4["events"]]

    error(web.text(call_id, "Hello?"), 409, "CALL_ENDED")
    error(web.audio(call_id), 409, "CALL_ENDED")

    # Full record: transcript, per-turn latency, audit trail of STT/TTS and the order.
    detail = web.client.get(f"/api/calls/{call_id}").json()
    assert [t["speaker"] for t in detail["transcript"]] == ["agent"] + ["retailer", "agent"] * 4
    assert len(detail["turns"]) == 5
    assert all("audio_base64" not in t["voice"] for t in detail["turns"])
    audit = [row["event_type"] for row in detail["audit_log"]]
    assert audit.count("STT_TRANSCRIBED") == 2 and audit.count("TTS_SYNTHESIZED") == 5
    assert "ORDER_PLACED" in audit
    assert detail["state"]["order"]["order_id"] == order.order_id
    assert [code for _, code in web.voice.tts_calls] == ["hi-IN"] * 5

    # End & reset: the call and its database copy are gone; the source is untouched.
    directory = web.manager.get(call_id).directory
    assert web.client.delete(f"/api/calls/{call_id}").json() == {
        "ok": True, "call_id": call_id, "discarded": True
    }  # fmt: skip
    assert not directory.exists()
    error(web.client.get(f"/api/calls/{call_id}"), 404, "CALL_NOT_FOUND")
    assert sha256(built_db[0]) == source_hash


def test_each_call_starts_from_fresh_stock(web: Web) -> None:
    for _ in range(2):  # the first order empties P009; the second call still sees 13
        web.llms.append(order_llm())
        call_id = web.start("R003").json()["call_id"]
        web.text(call_id, CONFIRM)
        assert (
            web.text(call_id, "Saffola Oats 500 gram 15 piece bhej do.").json()["tool_calls"][0][
                "error_code"
            ]
            == "EXCEEDS_STOCK"
        )
        web.text(call_id, "Theek hai, 13 kar do. Bas itna hi.")
        done = web.text(call_id, "Haan, bhej do.").json()
        assert done["state"]["order"]["order_value_inr"] == 1976


# ----------------------------------------------------------------------------- voice degradation


def test_tts_failure_still_returns_the_text_reply(web: Web) -> None:
    web.voice.tts_error = VoiceError(
        "SARVAM_QUOTA_EXHAUSTED", "Sarvam TTS failed (HTTP 429): No credits left",
        stage="tts", status_code=429, provider_code="insufficient_quota_error",
    )  # fmt: skip
    body = web.start_ok("R003", voice_output=True)
    assert body["agent"]["text"] == GREETING
    assert body["voice"]["audio_base64"] is None
    assert body["voice"]["error"]["code"] == "SARVAM_QUOTA_EXHAUSTED"
    assert body["latency"]["tts_ms"] == 100

    audit = web.client.get(f"/api/calls/{body['call_id']}").json()["audit_log"]
    voice_errors = [row for row in audit if row["event_type"] == "VOICE_ERROR"]
    assert [row["error_code"] for row in voice_errors] == ["SARVAM_QUOTA_EXHAUSTED"]


def test_voice_output_off_never_calls_tts(web: Web) -> None:
    body = web.start_ok("R003")
    assert body["voice"]["enabled"] is False and body["voice"]["audio_base64"] is None
    assert body["latency"]["tts_ms"] is None
    assert web.voice.tts_calls == []


@pytest.mark.parametrize(
    ("code", "status"),
    [("SARVAM_UNAVAILABLE", 502), ("SARVAM_TIMEOUT", 504), ("SARVAM_QUOTA_EXHAUSTED", 502)],
)
def test_stt_failure_is_structured_and_the_call_continues_in_text(
    web: Web, code: str, status: int
) -> None:
    call_id = web.start_ok(
        "R003",
        say(GREETING),
        call("confirm_identity", caller_statement=CONFIRM),
        say("Dhanyavaad!"),
    )["call_id"]
    web.voice.stt_error = VoiceError(code, "Sarvam STT failed.", stage="stt", retryable=True)
    failed = error(web.audio(call_id), status, code)
    assert failed["details"]["stage"] == "stt" and failed["details"]["retryable"] is True

    web.voice.stt_error = None
    recovered = web.text(call_id, CONFIRM)
    assert recovered.status_code == 200
    assert recovered.json()["state"]["identity_status"] == "VERIFIED"
    audit = web.client.get(f"/api/calls/{call_id}").json()["audit_log"]
    assert [r["error_code"] for r in audit if r["event_type"] == "VOICE_ERROR"] == [code]


def test_unusable_audio_never_reaches_sarvam(web: Web) -> None:
    call_id = web.start_ok("R003")["call_id"]
    silent = error(web.audio(call_id, wav_bytes(1.0, amplitude=0.0)), 422, "AUDIO_SILENT")
    assert silent["details"]["stage"] == "audio"
    error(web.audio(call_id, wav_bytes(0.1)), 422, "AUDIO_TOO_SHORT")
    error(web.audio(call_id, b"hello", content_type="text/plain", filename="note.txt"),
          422, "AUDIO_FORMAT_UNSUPPORTED")  # fmt: skip
    error(web.audio(call_id, language_code="xx-YY"), 422, "INVALID_LANGUAGE_CODE")
    assert web.voice.stt_calls == []  # no credits spent


def test_webm_upload_is_passed_to_stt_as_webm(web: Web) -> None:
    call_id = web.start_ok(
        "R003",
        say(GREETING),
        call("confirm_identity", caller_statement=CONFIRM),
        say("Dhanyavaad!"),
    )["call_id"]
    web.voice.hear(CONFIRM, "hi-IN")
    response = web.audio(call_id, b"\x1aE\xdf\xa3" + b"\x42" * 4096,
                         content_type="audio/webm;codecs=opus", filename="blob.webm")  # fmt: skip
    assert response.status_code == 200, response.text
    assert web.voice.stt_calls[-1]["content_type"] == "audio/webm"


def test_no_words_heard_is_422_and_the_agent_is_not_called(web: Web) -> None:
    llm = ScriptedLLM(say(GREETING))
    web.llms.append(llm)
    call_id = web.start("R003").json()["call_id"]
    web.voice.hear("", None)
    error(web.audio(call_id), 422, "NO_SPEECH_DETECTED")
    assert len(llm.requests) == 1  # only the greeting


def test_missing_keys_mean_503_for_calls_and_a_text_only_voice(
    make_web: Callable[..., AbstractContextManager[Web]],
) -> None:
    with make_web(keys=False, fake_llm=False, fake_voice=False) as web:
        config = web.client.get("/api/config").json()
        assert (config["llm_configured"], config["voice_configured"]) == (False, False)
        error(web.start("R003"), 503, "LLM_NOT_CONFIGURED")
        assert len(web.manager) == 0
        assert not list(web.manager.workdir.glob("call-*"))


def test_voice_not_configured_keeps_text_working(
    make_web: Callable[..., AbstractContextManager[Web]],
) -> None:
    with make_web(keys=False, fake_voice=False) as web:
        body = web.start_ok("R003", voice_output=True)
        assert body["agent"]["text"] == GREETING
        assert body["voice"]["error"]["code"] == "VOICE_NOT_CONFIGURED"
        assert body["state"]["voice_configured"] is False
        failed = error(web.audio(body["call_id"]), 503, "VOICE_NOT_CONFIGURED")
        assert "SARVAM_API_KEY" in failed["message"]


# ----------------------------------------------------------------------------- languages


def test_assamese_retailer_hears_hindi_with_the_fallback_flag(web: Web) -> None:
    body = web.start_ok("R020", say(HINDI_GREETING), voice_output=True)
    voice = body["voice"]
    assert (voice["language_code"], voice["fallback_applied"]) == ("hi-IN", True)
    assert "Assamese has no TTS voice" in voice["reason"]
    assert voice["mixed_script_words"] == []
    assert web.voice.tts_calls == [(HINDI_GREETING, "hi-IN")]
    language = body["state"]["language"]
    assert (language["preferred_language"], language["tts_language_code"]) == ("Assamese", "hi-IN")
    assert language["tts_fallback_applied"] and language["last_tts_language_code"] == "hi-IN"


def test_caller_switching_to_english_switches_the_tts_voice(web: Web) -> None:
    english = "Sure, we can continue in English. How many packs of Saffola Gold would you like?"
    call_id = web.start_ok(
        "R003",
        say(GREETING),
        call("confirm_identity", caller_statement=CONFIRM),
        say("Dhanyavaad! Kya bhejun?"),
        say(english),
        voice_output=True,
    )["call_id"]
    web.text(call_id, CONFIRM)

    web.voice.hear("Let's continue in English please.", "en-IN")
    body = web.audio(call_id).json()
    assert body["retailer"]["language_code"] == "en-IN"
    assert (body["voice"]["language_code"], body["voice"]["reason"]) == (
        "en-IN", "caller_switched_to_english"
    )  # fmt: skip
    assert web.voice.tts_calls[-1] == (english, "en-IN")
    language = body["state"]["language"]
    assert (language["last_heard_language_code"], language["last_tts_language_code"]) == (
        "en-IN", "en-IN"
    )  # fmt: skip


def test_mixed_script_replies_are_flagged_for_review(web: Web) -> None:
    body = web.start_ok("R003", say("नमस्ते! मैं मारico से बोल रहा हूँ।"))
    assert body["voice"]["mixed_script_words"] == ["मारico"]


# ----------------------------------------------------------------------------- lifecycle


def test_oldest_call_is_evicted_at_capacity(
    make_web: Callable[..., AbstractContextManager[Web]],
) -> None:
    with make_web(max_calls=1) as web:
        first = web.start_ok("R003")["call_id"]
        first_directory = web.manager.get(first).directory
        second = web.start_ok("R003")["call_id"]
        error(web.client.get(f"/api/calls/{first}"), 404, "CALL_NOT_FOUND")
        assert not first_directory.exists()
        assert web.client.get(f"/api/calls/{second}").status_code == 200


def test_shutdown_removes_every_call_copy(
    make_web: Callable[..., AbstractContextManager[Web]],
) -> None:
    with make_web() as web:
        web.start_ok("R003")
        workdir = web.manager.workdir
        assert list(workdir.glob("call-*"))
    assert not workdir.exists()


def test_settings_helper_is_independent_of_dotenv(built_db: tuple) -> None:
    settings = test_settings(built_db[0], keys=False)
    assert replace(settings, gemini_api_key="x").gemini_api_key == "x"
    assert settings.sarvam_api_key is None and settings.gemini_api_key is None
