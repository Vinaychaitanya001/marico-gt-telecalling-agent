"""scripts/chat_cli.py offline: fake LLM, scripted input, and the source DB left untouched."""

from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import io
import json
from collections.abc import Callable, Iterable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from fakes import ScriptedLLM, call, call_part, place_order_with, reply, say
from marico_agent.config import PROJECT_ROOT, Settings, load_settings
from marico_agent.db.ingest import AuditReport


def _load_cli() -> ModuleType:
    spec = importlib.util.spec_from_file_location("chat_cli", PROJECT_ROOT / "scripts/chat_cli.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


chat_cli = _load_cli()


def _inputs(lines: Iterable[str]) -> Callable[[str], str]:
    pending = list(lines)

    def read(_prompt: str) -> str:
        if not pending:
            raise EOFError
        return pending.pop(0)

    return read


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def settings(built_db: tuple[Path, AuditReport]) -> Settings:
    # Never the user's real key or database in tests.
    return dataclasses.replace(load_settings(), db_path=built_db[0], gemini_api_key=None)


def _run(settings: Settings, argv: list[str], lines: Iterable[str] = (), llm: Any = None):
    out = io.StringIO()

    def factory(_settings: Settings, _args: Any) -> Any:
        if llm is None:
            raise AssertionError("the LLM must not be created for this run")
        return llm

    code = chat_cli.main(argv, llm_factory=factory, input_fn=_inputs(lines), out=out,
                         settings=settings)  # fmt: skip
    return code, out.getvalue()


def test_do_not_call_retailer_is_refused_before_any_llm_call(settings: Settings) -> None:
    code, output = _run(settings, ["--retailer", "R001"])
    assert code == chat_cli.EXIT_REFUSED
    assert "DO_NOT_CALL" in output


def test_outside_the_calling_window_is_refused(settings: Settings) -> None:
    code, output = _run(settings, ["--retailer", "R003", "--time", "09:00"])
    assert code == chat_cli.EXIT_REFUSED and "OUTSIDE_CALLING_WINDOW" in output


def test_missing_api_key_is_a_clear_config_error(settings: Settings) -> None:
    out = io.StringIO()
    code = chat_cli.main(["--retailer", "R003"], input_fn=_inputs([]), out=out, settings=settings)
    assert code == chat_cli.EXIT_CONFIG
    assert "GEMINI_API_KEY is not set" in out.getvalue()


def test_assamese_retailer_shows_the_tts_fallback(settings: Settings) -> None:
    llm = ScriptedLLM(say("Namaste! Kya National Agency se baat ho rahi hai?"))
    code, output = _run(settings, ["--retailer", "R020"], llm=llm)
    assert code == chat_cli.EXIT_OK
    assert "preferred Assamese -> TTS Hindi [hi-IN] (TTS fallback applied)" in output
    assert "Simulated time 10:00, calling window 10:00-12:00" in output
    assert "agent> Namaste! Kya National Agency" in output


def test_commands_respect_the_privacy_gate(settings: Settings) -> None:
    llm = ScriptedLLM(say("Namaste!"))
    code, output = _run(settings, ["--retailer", "R003"], ["/brief", "/state", "/cart", "/quit"],
                        llm=llm)  # fmt: skip
    assert code == chat_cli.EXIT_OK
    assert "[refused] IDENTITY_NOT_VERIFIED" in output
    assert '"identity_status": "UNVERIFIED"' in output
    assert "[cart v0 DRAFT] empty" in output
    assert "left open" in output


def test_full_order_through_the_cli_leaves_the_source_db_untouched(
    settings: Settings, built_db: tuple[Path, AuditReport]
) -> None:
    before = _sha256(built_db[0])
    llm = ScriptedLLM(
        say("Namaste! Kya Friends Provisions se baat ho rahi hai?"),
        call("confirm_identity", caller_statement="Haan ji"),
        say("Dhanyavaad! Saffola Oats 500 gram kitne bhejun?"),
        call("set_line_quantity", sku_id="P009", quantity_units=15, spoken_quantity="15"),
        say("Sirf 13 hain. 13 kar doon?"),
        call("set_line_quantity", sku_id="P009", quantity_units=13, spoken_quantity="13"),
        call("get_order_summary"),
        say("Saffola Oats 500 gram, 13 piece, 1976 rupaye. Confirm?"),
        place_order_with("Haan, bhej do"),
        reply("Order ho gaya. Dhanyavaad!", call_part("end_call", outcome="ORDER_PLACED")),
    )
    lines = ["Haan ji", "15 bhej do", "13 kar do", "/cart", "Haan, bhej do"]
    code, output = _run(settings, ["--retailer", "R003", "--verbose"], lines, llm=llm)

    assert code == chat_cli.EXIT_OK
    assert "-> set_line_quantity(sku_id='P009', quantity_units=15" in output
    assert "<- EXCEEDS_STOCK: Only 13 units" in output
    assert "[state] identity_status: UNVERIFIED -> VERIFIED" in output
    assert "[cart v1 DRAFT] P009 Saffola Oats 500 g x 13 | 13 units, Rs 1976" in output
    assert "[cart v1 READ_BACK_PENDING]" in output  # the /cart command after the read-back
    assert "Call ended: ORDER_PLACED" in output
    oms = json.loads(output.split("OMS order JSON:\n", 1)[1])
    assert oms["order_value_inr"] == 1976 and oms["lines"][0]["sku_id"] == "P009"
    assert _sha256(built_db[0]) == before  # the run used a throwaway copy


def test_reset_db_builds_a_fresh_copy_from_the_workbook(settings: Settings) -> None:
    llm = ScriptedLLM(say("Namaste!"))
    code, output = _run(settings, ["--retailer", "R003", "--reset-db"], llm=llm)
    assert code == chat_cli.EXIT_OK
    assert "temporary fresh build of the Excel workbook" in output


def test_json_events_mode_prints_machine_readable_lines(settings: Settings) -> None:
    llm = ScriptedLLM(say("Namaste!"))
    _, output = _run(settings, ["--retailer", "R003", "--json-events"], llm=llm)
    events = [json.loads(line) for line in output.splitlines() if line.startswith('{"seq"')]
    assert [e["type"] for e in events] == ["turn"]
    assert events[0]["payload"]["speaker"] == "agent"
