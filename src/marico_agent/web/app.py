"""FastAPI dashboard server: the Phase 2 `CallAgent` plus Sarvam voice, behind a JSON API.

    GET    /                              single-file dashboard (static/index.html)
    GET    /api/config                    models and whether LLM / voice are configured
    GET    /api/retailers?simulated_time  100 retailers with DNC, window, language, eligibility
    POST   /api/calls                     start a call (DNC / window refusals are structured)
    POST   /api/calls/{id}/turn/text      text turn  -> agent (-> TTS)
    POST   /api/calls/{id}/turn/audio     audio turn -> STT -> agent (-> TTS)
    GET    /api/calls/{id}                state, cart, order JSON, transcript, events, audit log
    GET    /api/calls/{id}/brief          pre-call brief, 403 until identity is verified
    DELETE /api/calls/{id}                end & reset: drop the call and its database copy

Voice never blocks the call: a TTS failure still returns the text reply with `voice.error`;
an STT failure returns a structured error and the call carries on in text.
"""

from __future__ import annotations

import json
import logging
import shutil
import tempfile
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from marico_agent.agent.llm import GeminiClient, LLMClient, LLMConfigError
from marico_agent.agent.runner import AgentTurn
from marico_agent.config import LANGUAGE_CODES, Settings, load_settings
from marico_agent.db.ingest import build_database
from marico_agent.db.repository import Repository, copy_database
from marico_agent.domain.errors import (
    CallEndedError,
    DomainError,
    IdentityNotVerifiedError,
    UnknownRetailerError,
)
from marico_agent.engine.brief import plan_language
from marico_agent.engine.eligibility import evaluate_all
from marico_agent.voice.audio import MAX_AUDIO_BYTES, MAX_AUDIO_SECONDS, check_audio
from marico_agent.voice.base import SttResult, VoiceClient, VoiceError
from marico_agent.voice.language import (
    choose_tts_language,
    mixed_script_words,
    text_language_code,
)
from marico_agent.voice.sarvam import make_voice_client
from marico_agent.web.live import CallManager, CallNotFoundError, LiveCall

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).with_name("static")
TIME_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d$"
STT_LANGUAGE_CODES = frozenset({"unknown", *LANGUAGE_CODES.values()})

PRESETS = (
    ("R003", "R003 · Hindi order", "Identity check, stock guard, read-back, OMS order JSON."),
    ("R001", "R001 · Do-Not-Call", "Refused before dialling: the DNC flag is a hard gate."),
    ("R020", "R020 · Assamese → Hindi", "No Assamese TTS voice, so the agent speaks Hindi."),
)
#: One-click retailer lines for the Call_Scenarios sheet (R003 at D001 unless noted).
SCENARIO_SAMPLES = {
    "CS01": "Parachute 500 ml ka stock kam hai, 10 piece bhej do.",
    "CS02": "Abhi busy hoon, shaam 5 baje ke baad call karna.",
    "CS03": "Livon Serum 100 ml chahiye.",
    "CS04": "Parachute 500 ml 10 nahi, 15 kar do.",
    "CS05": "Let's continue in English. Please send Saffola Gold 1 litre, 5 packs.",
    "CS06": "Pichhli baar quantity galat aayi thi, 10 ki jagah 8 hi aaye.",
    "CS07": "Parachute 500 ml ke 2 box bhej do.",
    "CS08": "Thoda discount do na, 5 percent kam karo.",
    "CS09": "Nahi, abhi kuch nahi chahiye.",
    "CS10": "Mujhe kisi sales wale se baat karni hai.",
    "CS11": "Pichhli baar se thoda zyada bhej do.",
    "CS12": "Parachute ki chhoti bottle bhej do.",
    "CS13": "Saffola Oats 500 gram 15 piece bhej do.",
    "CS14": "Parachute 500 ml 6 piece bhej do.",
    "CS15": "Nahi, yeh Friends Provisions nahi hai. Galat number.",
    "CS16": "Mujhe dobara call mat karna.",
    "CS17": "Nahi, Oats 13 nahi, 10 kar do.",
    "CS18": "Woh... Saf... kuch... paanch... nahi...",
    "CS19": "Abhi stock full hai, aur ek doosri company 10 percent off de rahi hai.",
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details

    def response(self) -> JSONResponse:
        body = {"code": self.code, "message": self.message, "details": self.details}
        return JSONResponse({"ok": False, "error": body}, status_code=self.status)


class StartCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retailer_id: str = Field(pattern=r"^[Rr]\d{3}$")
    simulated_time: str | None = Field(default=None, pattern=TIME_PATTERN)
    voice_output: bool = False


class TextTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=1000)
    voice_output: bool | None = None


def _ms(started: float, clock: Callable[[], float]) -> int:
    return round((clock() - started) * 1000)


def _parse_json_columns(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for key in ("payload_json", "session_json"):
        if isinstance(out.get(key), str):
            out[key.removesuffix("_json")] = json.loads(out.pop(key))
        else:
            out[key.removesuffix("_json")] = out.pop(key, None)
    return out


class DashboardService:
    """Everything behind the routes; one instance per app."""

    def __init__(
        self,
        settings: Settings,
        manager: CallManager,
        llm_factory: Callable[[], LLMClient],
        voice: VoiceClient,
        *,
        llm_configured: bool,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.settings = settings
        self.manager = manager
        self.llm_factory = llm_factory
        self.voice = voice
        self.llm_configured = llm_configured
        self.clock = clock

    # ------------------------------------------------------------------ catalogue

    def config(self) -> dict[str, Any]:
        s = self.settings
        return {
            "ok": True,
            "gemini_model": s.gemini_model,
            "llm_configured": self.llm_configured,
            "voice_configured": self.voice.configured,
            "stt_model": s.sarvam_stt_model,
            "stt_mode": s.sarvam_stt_mode,
            "tts_model": s.sarvam_tts_model,
            "tts_speaker": s.sarvam_tts_speaker,
            "max_audio_seconds": MAX_AUDIO_SECONDS,
            "stt_languages": [
                {"code": code, "language": name} for name, code in LANGUAGE_CODES.items()
            ],
            "as_of_date": s.as_of_date.isoformat(),
        }

    def retailers(self, simulated_time: str) -> dict[str, Any]:
        repo = Repository.open(self.manager.template_db)
        try:
            decisions = {d.retailer_id: d for d in evaluate_all(repo, simulated_time)}
            rows = [
                self._retailer_row(repo, rid, decisions[rid]) for rid in repo.list_retailer_ids()
            ]
            scenarios = [
                {
                    "scenario_id": sc.scenario_id,
                    "scenario_name": sc.scenario_name,
                    "setup": sc.retailer_statement_or_setup,
                    "expected_agent_behaviour": sc.expected_agent_behaviour,
                    "pass_criteria": sc.pass_criteria,
                    "sample_utterance": SCENARIO_SAMPLES.get(sc.scenario_id),
                }
                for sc in repo.list_scenarios()
            ]
        finally:
            repo.close()
        by_id = {row["retailer_id"]: row for row in rows}
        presets = [
            {"retailer_id": rid, "label": label, "description": text,
             "simulated_time": by_id[rid]["calling_window"].split("-")[0]}
            for rid, label, text in PRESETS if rid in by_id
        ]  # fmt: skip
        return {
            "ok": True,
            "simulated_time": simulated_time,
            "counts": {
                "total": len(rows),
                "eligible": sum(r["eligible"] for r in rows),
                "do_not_call": sum(r["do_not_call"] for r in rows),
                "within_calling_window": sum(r["within_calling_window"] for r in rows),
                "tts_fallback": sum(r["tts_fallback_applied"] for r in rows),
            },
            "presets": presets,
            "scenarios": scenarios,
            "retailers": rows,
        }

    @staticmethod
    def _retailer_row(repo: Repository, retailer_id: str, decision: Any) -> dict[str, Any]:
        retailer, prefs = repo.get_retailer(retailer_id), repo.get_preferences(retailer_id)
        plan = plan_language(retailer.preferred_language)
        if decision.do_not_call:
            status = "DO_NOT_CALL"
        elif not decision.within_calling_window:
            status = "OUTSIDE_CALLING_WINDOW"
        elif not decision.due:
            status = "NOT_DUE"
        else:
            status = "ELIGIBLE"
        return {
            "retailer_id": retailer_id,
            "retailer_name": retailer.retailer_name,
            "city": retailer.city,
            "state": retailer.state,
            "preferred_language": plan.preferred_language,
            "tts_language": plan.tts_language,
            "tts_language_code": plan.tts_language_code,
            "tts_fallback_applied": plan.tts_fallback_applied,
            "calling_window": prefs.preferred_calling_window,
            "do_not_call": decision.do_not_call,
            "within_calling_window": decision.within_calling_window,
            "due": decision.due,
            "eligible": decision.eligible,
            "status": status,
            "reasons": decision.reasons,
            "top_urgency_score": decision.top_urgency_score,
        }

    # ------------------------------------------------------------------ call lifecycle

    def start_call(self, request: StartCallRequest) -> dict[str, Any]:
        retailer_id = request.retailer_id.upper()
        simulated_time = request.simulated_time or self._window_start(retailer_id)
        try:
            live = self.manager.open_call(
                retailer_id,
                simulated_time,
                voice_output=request.voice_output,
                llm_factory=self.llm_factory,
                max_tool_steps=self.settings.agent_max_tool_steps,
            )
        except UnknownRetailerError as exc:
            raise ApiError(404, exc.code, exc.message, **exc.details) from None
        except DomainError as exc:  # DO_NOT_CALL, OUTSIDE_CALLING_WINDOW
            details = {"simulated_time": simulated_time, **exc.details}
            raise ApiError(409, exc.code, exc.message, **details) from None
        except LLMConfigError as exc:
            raise ApiError(503, "LLM_NOT_CONFIGURED", str(exc)) from None

        with live.lock:
            started = self.clock()
            turn = live.agent.start()
            llm_ms = _ms(started, self.clock)
            voice, tts_ms = self._speak(live, turn.text, live.voice_output, heard=None)
            return self._turn_payload(
                live, 0, turn, voice, retailer=None, stt=None,
                latency={"stt_ms": None, "llm_ms": llm_ms, "tts_ms": tts_ms},
            )  # fmt: skip

    def text_turn(self, call_id: str, request: TextTurnRequest) -> dict[str, Any]:
        live = self._live(call_id)
        with live.lock:
            self._ensure_open(live)
            if request.voice_output is not None:
                live.voice_output = request.voice_output
            return self._respond(live, request.text.strip(), stt=None, stt_ms=None)

    def audio_turn(
        self,
        call_id: str,
        data: bytes,
        *,
        content_type: str | None,
        filename: str | None,
        voice_output: bool | None,
        language_code: str,
    ) -> dict[str, Any]:
        if language_code not in STT_LANGUAGE_CODES:
            raise ApiError(
                422, "INVALID_LANGUAGE_CODE", f"Unknown language code {language_code!r}."
            )
        live = self._live(call_id)
        with live.lock:
            self._ensure_open(live)
            if voice_output is not None:
                live.voice_output = voice_output
            try:
                info = check_audio(data, content_type=content_type, filename=filename)
            except VoiceError as exc:  # rejected locally: no Sarvam credits spent
                raise ApiError(422, exc.code, exc.message, stage="audio") from None

            started = self.clock()
            try:
                stt = self.voice.transcribe(
                    data,
                    filename=filename or f"turn.{info.format}",
                    content_type=info.content_type,
                    language_code=language_code,
                )
            except VoiceError as exc:
                self._audit_voice_error(live, exc)
                status = {"VOICE_NOT_CONFIGURED": 503, "SARVAM_TIMEOUT": 504}.get(exc.code, 502)
                details = {k: v for k, v in exc.to_dict().items() if k not in ("code", "message")}
                raise ApiError(status, exc.code, exc.message, **details) from None
            stt_ms = _ms(started, self.clock)
            live.repo.audit(
                "STT_TRANSCRIBED",
                session=live.agent.session,
                ok=True,
                payload={
                    "detected_language_code": stt.detected_language_code,
                    "language_probability": stt.language_probability,
                    "audio": info.to_dict(),
                    "latency_ms": stt_ms,
                },
            )
            if not stt.transcript:
                raise ApiError(422, "NO_SPEECH_DETECTED", "Sarvam heard no words in the recording.",
                               stt=stt.to_dict())  # fmt: skip
            return self._respond(live, stt.transcript, stt=stt, stt_ms=stt_ms)

    def call_detail(self, call_id: str) -> dict[str, Any]:
        live = self._live(call_id)
        with live.lock:
            session = live.agent.session
            return {
                "ok": True,
                "state": self._state(live),
                "transcript": [
                    {
                        "index": t.index,
                        "speaker": t.speaker,
                        "text": t.text,
                        "at": t.at.isoformat(timespec="seconds"),
                    }
                    for t in session.transcript
                ],  # fmt: skip
                "turns": live.turns,
                "events": [e.to_dict() for e in live.agent.events.history],
                "audit_log": [_parse_json_columns(r) for r in live.repo.audit_events(call_id)],
            }

    def brief(self, call_id: str) -> dict[str, Any]:
        live = self._live(call_id)
        with live.lock:
            try:  # the same data-layer gate the tools use (privacy gate, layer 3)
                brief = live.agent.dispatcher.ctx.private.brief()
            except IdentityNotVerifiedError as exc:
                details = {**exc.details, "privacy_gate": "LOCKED"}
                raise ApiError(403, exc.code, exc.message, **details) from None
            return {"ok": True, "privacy_gate": "UNLOCKED", "brief": brief.model_dump(mode="json")}

    def end_call(self, call_id: str) -> dict[str, Any]:
        if not self.manager.discard(call_id):
            raise ApiError(404, "CALL_NOT_FOUND", f"No live call {call_id}.")
        return {"ok": True, "call_id": call_id, "discarded": True}

    # ------------------------------------------------------------------ internals

    def _window_start(self, retailer_id: str) -> str:
        repo = Repository.open(self.manager.template_db)
        try:
            return repo.get_preferences(retailer_id).preferred_calling_window.split("-")[0]
        except UnknownRetailerError as exc:
            raise ApiError(404, exc.code, exc.message, **exc.details) from None
        finally:
            repo.close()

    def _live(self, call_id: str) -> LiveCall:
        try:
            return self.manager.get(call_id)
        except CallNotFoundError:
            raise ApiError(404, "CALL_NOT_FOUND", f"No live call {call_id}.") from None

    @staticmethod
    def _ensure_open(live: LiveCall) -> None:
        session = live.agent.session
        if session.ended:
            raise ApiError(409, CallEndedError.code, "The call has ended.", outcome=session.outcome)

    def _respond(
        self, live: LiveCall, text: str, *, stt: SttResult | None, stt_ms: int | None
    ) -> dict[str, Any]:
        session = live.agent.session
        start_seq = len(live.agent.events.history)
        if stt is not None and stt.detected_language_code:
            live.last_heard_language_code = stt.detected_language_code
        heard = (stt.detected_language_code if stt else None) or text_language_code(
            text, default_code=session.tts_language_code,
            preferred_language=session.preferred_language,
        )  # fmt: skip

        started = self.clock()
        turn = live.agent.respond(text)
        llm_ms = _ms(started, self.clock)
        voice, tts_ms = self._speak(live, turn.text, live.voice_output, heard=heard)
        retailer_turn = next(t for t in reversed(session.transcript) if t.speaker == "retailer")
        retailer = {
            "text": text,
            "turn_index": retailer_turn.index,
            "language_code": heard,
            "source": "audio" if stt else "text",
        }
        return self._turn_payload(
            live, start_seq, turn, voice, retailer=retailer, stt=stt,
            latency={"stt_ms": stt_ms, "llm_ms": llm_ms, "tts_ms": tts_ms},
        )  # fmt: skip

    def _speak(
        self, live: LiveCall, text: str, enabled: bool, *, heard: str | None
    ) -> tuple[dict[str, Any], int | None]:
        session = live.agent.session
        choice = choose_tts_language(text, session, heard_language_code=heard)
        payload: dict[str, Any] = {
            "enabled": enabled,
            **choice.to_dict(),
            "mixed_script_words": mixed_script_words(text),
            "audio_base64": None,
            "mime_type": None,
            "speaker": None,
            "error": None,
        }
        if not enabled or not text:
            return payload, None
        started = self.clock()
        try:
            tts = self.voice.synthesize(text, language_code=choice.language_code)
        except VoiceError as exc:
            payload["error"] = exc.to_dict()
            self._audit_voice_error(live, exc)
            return payload, _ms(started, self.clock)
        tts_ms = _ms(started, self.clock)
        payload.update(audio_base64=tts.audio_base64, mime_type=tts.mime_type,
                       speaker=tts.speaker, truncated=tts.truncated)  # fmt: skip
        live.last_tts_language_code = choice.language_code
        live.repo.audit(
            "TTS_SYNTHESIZED",
            session=session,
            ok=True,
            payload={**choice.to_dict(), "characters": tts.characters, "latency_ms": tts_ms},
        )
        return payload, tts_ms

    @staticmethod
    def _audit_voice_error(live: LiveCall, exc: VoiceError) -> None:
        live.repo.audit("VOICE_ERROR", session=live.agent.session, ok=False,
                        error_code=exc.code, payload=exc.to_dict())  # fmt: skip

    def _turn_payload(
        self,
        live: LiveCall,
        start_seq: int,
        turn: AgentTurn,
        voice: dict[str, Any],
        *,
        retailer: dict[str, Any] | None,
        stt: SttResult | None,
        latency: dict[str, int | None],
    ) -> dict[str, Any]:
        session = live.agent.session
        agent_turn = session.transcript[-1]
        agent = {
            "text": turn.text,
            "turn_index": agent_turn.index,
            "language_code": voice["language_code"],
            "fallback_reason": turn.fallback_reason,
            "ended": turn.ended,
        }
        latency = {**latency, "total_ms": sum(v for v in latency.values() if v is not None)}
        voice_meta = {k: v for k, v in voice.items() if k != "audio_base64"}
        live.turns.append({"retailer": retailer, "agent": agent, "latency": latency,
                           "voice": voice_meta, "stt": stt.to_dict() if stt else None})  # fmt: skip
        return {
            "ok": True,
            "call_id": live.call_id,
            "retailer": retailer,
            "stt": stt.to_dict() if stt else None,
            "agent": agent,
            "tool_calls": [asdict(record) for record in turn.tool_calls],
            "events": [e.to_dict() for e in live.agent.events.history[start_seq:]],
            "voice": voice,
            "latency": latency,
            "state": self._state(live),
        }

    def _state(self, live: LiveCall) -> dict[str, Any]:
        session = live.agent.session
        placed = [e for e in live.agent.events.history if e.type == "order_placed"]
        tools = live.agent.dispatcher.available_tool_names()
        return {
            "call_id": session.call_id,
            "retailer_id": session.retailer_id,
            "store_name": session.store_name,
            "city": session.city,
            "simulated_time": session.simulated_time.strftime("%H:%M"),
            "identity_status": str(session.identity_status),
            "confirmation_state": str(session.confirmation_state),
            "ended": session.ended,
            "outcome": session.outcome,
            "brief_unlocked": session.is_verified,
            "available_tools": tools,
            "available_tool_count": len(tools),
            "language": {
                "preferred_language": session.preferred_language,
                "tts_language": session.tts_language,
                "tts_language_code": session.tts_language_code,
                "tts_fallback_applied": session.tts_fallback_applied,
                "last_heard_language_code": live.last_heard_language_code,
                "last_tts_language_code": live.last_tts_language_code,
            },
            "cart": {**session.cart.snapshot(), "pending_summary_id": session.pending_summary_id},
            "placed_order_id": session.placed_order_id,
            "order": placed[-1].payload["order"] if placed else None,
            "voice_output": live.voice_output,
            "voice_configured": self.voice.configured,
            "turn_count": len(session.transcript),
        }


# ---------------------------------------------------------------------------- app factory


def _default_llm_factory(settings: Settings) -> Callable[[], LLMClient]:
    def factory() -> LLMClient:
        return GeminiClient(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            thinking_level=settings.gemini_thinking_level,
            max_retries=settings.gemini_max_retries,
            max_delay_s=settings.gemini_max_retry_delay_s,
        )

    return factory


def create_app(
    settings: Settings | None = None,
    *,
    source_db: Path | None = None,
    rebuild: bool = False,
    llm_factory: Callable[[], LLMClient] | None = None,
    voice_client: VoiceClient | None = None,
    max_calls: int = 10,
    clock: Callable[[], float] = time.perf_counter,
) -> FastAPI:
    """Build the app. The source database is copied once into a private template; every
    call then runs on its own copy of that template."""
    settings = settings or load_settings()
    workdir = Path(tempfile.mkdtemp(prefix="marico-web-"))
    template = workdir / "template.db"
    source = source_db or settings.db_path
    if rebuild or not source.exists():
        build_database(settings.xlsx_path, template, as_of_date=settings.as_of_date)
    else:
        copy_database(source, template)

    manager = CallManager(template, workdir, max_calls=max_calls)
    service = DashboardService(
        settings,
        manager,
        llm_factory or _default_llm_factory(settings),
        voice_client or make_voice_client(settings),
        llm_configured=llm_factory is not None or bool(settings.gemini_api_key),
        clock=clock,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):  # noqa: ANN202
        yield
        manager.close_all()
        shutil.rmtree(workdir, ignore_errors=True)

    app = FastAPI(title="Marico GT Telecalling Agent", version="0.3.0", lifespan=lifespan)
    app.state.service = service

    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return exc.response()

    @app.exception_handler(RequestValidationError)
    async def _invalid(_request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
                  for e in exc.errors()]  # fmt: skip
        return ApiError(422, "INVALID_REQUEST", "Invalid request.", errors=errors).response()

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/config")
    def get_config() -> dict[str, Any]:
        return service.config()

    @app.get("/api/retailers")
    def list_retailers(
        simulated_time: Annotated[str, Query(pattern=TIME_PATTERN)] = "15:30",
    ) -> dict[str, Any]:
        return service.retailers(simulated_time)

    @app.post("/api/calls", status_code=201)
    def start_call(request: StartCallRequest) -> dict[str, Any]:
        return service.start_call(request)

    @app.post("/api/calls/{call_id}/turn/text")
    def text_turn(call_id: str, request: TextTurnRequest) -> dict[str, Any]:
        return service.text_turn(call_id, request)

    @app.post("/api/calls/{call_id}/turn/audio")
    def audio_turn(
        call_id: str,
        file: Annotated[UploadFile, File(description="Recorded turn: WAV or WebM, < 30 s")],
        voice_output: Annotated[bool | None, Form()] = None,
        language_code: Annotated[str, Form()] = "unknown",
    ) -> dict[str, Any]:
        data = file.file.read(MAX_AUDIO_BYTES + 1)
        return service.audio_turn(
            call_id,
            data,
            content_type=file.content_type,
            filename=file.filename,
            voice_output=voice_output,
            language_code=language_code,
        )

    @app.get("/api/calls/{call_id}")
    def get_call(call_id: str) -> dict[str, Any]:
        return service.call_detail(call_id)

    @app.get("/api/calls/{call_id}/brief")
    def get_brief(call_id: str) -> dict[str, Any]:
        return service.brief(call_id)

    @app.delete("/api/calls/{call_id}")
    def end_call(call_id: str) -> dict[str, Any]:
        return service.end_call(call_id)

    return app
