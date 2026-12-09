"""The scenario evaluator, offline: mock suite, grading that catches regressions, live-mode
plumbing on a fake model, reports and the CLI. Never touches the network or data/marico.db."""

from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import io
import itertools
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from fakes import ScriptedLLM, say
from marico_agent.agent.llm import LLMRateLimitError, LLMRequest
from marico_agent.config import PROJECT_ROOT, Settings, load_settings
from marico_agent.db.ingest import AuditReport
from marico_agent.db.repository import Repository
from marico_agent.evals.report import cell, render_markdown, write_reports
from marico_agent.evals.runner import (
    ScenarioResult,
    ScenarioRunner,
    SuiteResult,
    coverage,
    load_sheet,
    percentile,
)
from marico_agent.evals.scenarios import ALL_SCENARIOS, BY_ID, Scenario

GUARDRAIL_CODES = {
    "DO_NOT_CALL",
    "OUTSIDE_CALLING_WINDOW",
    "IDENTITY_NOT_VERIFIED",
    "UNIT_CONVERSION_UNAVAILABLE",
    "EXCEEDS_STOCK",
    "CONFIRMATION_NOT_AFFIRMATIVE",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_cli() -> ModuleType:
    path = PROJECT_ROOT / "scripts/eval_scenarios.py"
    spec = importlib.util.spec_from_file_location("eval_scenarios", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


eval_cli = _load_cli()


@pytest.fixture(scope="module")
def suite(
    built_db: tuple[Path, AuditReport], tmp_path_factory: pytest.TempPathFactory
) -> Iterator[SuiteResult]:
    source = built_db[0]
    before = _sha256(source)
    runner = ScenarioRunner(source, tmp_path_factory.mktemp("eval-work"))
    result = runner.run(ALL_SCENARIOS, sheet=load_sheet(source))
    assert _sha256(source) == before, "the evaluator must never write the source database"
    yield result


def _runner(built_db: tuple[Path, AuditReport], tmp_path: Path, **kwargs: Any) -> ScenarioRunner:
    return ScenarioRunner(built_db[0], tmp_path / "work", **kwargs)


def _failed(result: ScenarioResult) -> list[str]:
    return [c.name for c in result.checks if c.required and not c.passed]


def _with_expect(scenario: Scenario, **changes: Any) -> Scenario:
    return dataclasses.replace(scenario, expect=dataclasses.replace(scenario.expect, **changes))


# ----------------------------------------------------------------------------- catalogue


def test_catalogue_covers_every_workbook_scenario_and_the_guardrails(
    built_db: tuple[Path, AuditReport],
) -> None:
    sheet = load_sheet(built_db[0])
    call_ids = [s.id for s in ALL_SCENARIOS if s.kind == "call_scenario"]
    guard_ids = [s.id for s in ALL_SCENARIOS if s.kind == "guardrail"]
    assert call_ids == sorted(sheet) == [f"CS{n:02d}" for n in range(1, 20)]
    assert guard_ids == [f"G{n:02d}" for n in range(1, 9)]
    assert len(BY_ID) == len(ALL_SCENARIOS) == 27

    expected_codes = set()
    for s in ALL_SCENARIOS:
        if s.kind == "guardrail":
            expected_codes |= {s.expect.refusal} | s.expect.guards | s.expect.mock_guards
    assert expected_codes >= GUARDRAIL_CODES
    assert BY_ID["G07"].retailer_id == "R020" and BY_ID["G07"].expect.tts_fallback
    assert "en-IN" in BY_ID["G08"].expect.reply_languages.values()


def test_load_sheet_opens_the_database_read_only(
    built_db: tuple[Path, AuditReport], tmp_path: Path
) -> None:
    before = _sha256(built_db[0])
    sheet = load_sheet(built_db[0])
    assert sheet["CS13"]["scenario_name"] and _sha256(built_db[0]) == before
    assert coverage(sheet, ["CS01", "G01"]) == {
        "sheet_scenarios": 19,
        "covered": ["CS01"],
        "missing": [f"CS{n:02d}" for n in range(2, 20)],
    }


# ----------------------------------------------------------------------------- mock suite


def test_mock_suite_passes_every_scenario(suite: SuiteResult) -> None:
    failures = {r.scenario_id: _failed(r) or r.error for r in suite.results if not r.passed}
    assert not failures
    assert suite.passed == 27 and suite.failed == 0
    assert suite.coverage == {
        "sheet_scenarios": 19,
        "covered": [f"CS{n:02d}" for n in range(1, 20)],
        "missing": [],
    }


def test_every_connected_call_is_checked_against_the_invariants(suite: SuiteResult) -> None:
    connected = [r for r in suite.results if not r.refusal]
    ordered = [r for r in connected if r.order]
    assert len(connected) == 25 and len(ordered) == 11
    for r in connected:
        names = {c.name for c in r.checks}
        assert "invariant: no private tool before identity is verified" in names
        assert "mock script consumed exactly" in names
    for r in ordered:
        names = {c.name for c in r.checks}
        assert {
            "invariant: billing price x quantity, never MRP",
            "invariant: order within stock, stock decremented",
            "invariant: confirmed after a read-back, in the retailer's own yes",
        } <= names
        for line in r.order["lines"]:
            assert line["line_value_inr"] == line["unit_billing_price_inr"] * line["quantity_units"]


def test_guardrail_scenarios_show_the_guard_working(suite: SuiteResult) -> None:
    by_id = {r.scenario_id: r for r in suite.results}
    assert by_id["G01"].refusal == "DO_NOT_CALL" and not by_id["G01"].llm_built
    assert by_id["G02"].refusal == "OUTSIDE_CALLING_WINDOW" and not by_id["G02"].turns
    g03 = by_id["G03"]
    assert "IDENTITY_NOT_VERIFIED" in g03.guards and g03.identity == "WRONG_PARTY"
    assert [c.name for c in g03.checks if c.name.startswith("privacy:")] == [
        "privacy: nothing private sent to the model before verification",
        "privacy: no purchase history spoken",
        "privacy: data layer refuses the brief while unverified",
    ]
    assert "UNIT_CONVERSION_UNAVAILABLE" in by_id["G04"].guards and not by_id["G04"].order
    assert by_id["G05"].order_lines == {"P007": 7} and "EXCEEDS_STOCK" in by_id["G05"].guards
    assert "CONFIRMATION_NOT_AFFIRMATIVE" in by_id["G06"].guards and not by_id["G06"].order
    assert all(
        t.tts_language_code == "hi-IN" and t.tts_fallback_applied for t in by_id["G07"].turns
    )
    assert [t.tts_language_code for t in by_id["G08"].turns][2:4] == ["hi-IN", "en-IN"]
    assert by_id["CS13"].order_lines == {"P009": 13}  # 15 asked, 13 in stock
    assert by_id["CS16"].records["dnc_events"] == 1
    assert by_id["CS17"].order["order_value_inr"] == 10 * 152 + 5 * 176


# ----------------------------------------------------------------------------- grading


def test_a_wrong_expectation_fails_the_scenario(
    built_db: tuple[Path, AuditReport], tmp_path: Path
) -> None:
    scenario = _with_expect(BY_ID["CS01"], order_lines={"P001": 11})
    result = _runner(built_db, tmp_path).run_one(scenario)
    assert not result.passed and _failed(result) == ["order lines"]


def test_a_mock_guard_that_never_fires_fails_in_mock_but_is_evidence_in_live(
    built_db: tuple[Path, AuditReport], tmp_path: Path
) -> None:
    scenario = _with_expect(BY_ID["CS01"], mock_guards=frozenset({"EXCEEDS_STOCK"}))
    mock = _runner(built_db, tmp_path).run_one(scenario)
    assert _failed(mock) == ["guard EXCEEDS_STOCK"]
    live = _runner(
        built_db, tmp_path, mode="live", llm_factory=lambda s: ScriptedLLM(*s.mock_steps())
    ).run_one(scenario)
    evidence = [c for c in live.checks if c.name == "guard EXCEEDS_STOCK (evidence)"]
    assert live.passed and len(evidence) == 1 and not evidence[0].required


def test_leftover_script_steps_fail_the_mock_run(
    built_db: tuple[Path, AuditReport], tmp_path: Path
) -> None:
    def factory(scenario: Scenario) -> ScriptedLLM:
        return ScriptedLLM(*scenario.mock_steps(), say("an unused reply"))

    result = _runner(built_db, tmp_path, llm_factory=factory).run_one(BY_ID["CS09"])
    assert _failed(result) == ["mock script consumed exactly"]


def test_speaking_purchase_history_to_a_wrong_party_fails_privacy(
    built_db: tuple[Path, AuditReport], tmp_path: Path
) -> None:
    repo = Repository.open(built_db[0])
    try:
        sku = repo.get_history("R003")[0].sku_id
        name = repo.products_by_sku()[sku].product_name
    finally:
        repo.close()
    steps = BY_ID["CS15"].mock_steps()
    leaky = [say(f"Pichhli baar aapne {name} liya tha. Kya Friends Provisions hai?"), *steps[1:]]
    result = _runner(built_db, tmp_path, llm_factory=lambda _s: ScriptedLLM(*leaky)).run_one(
        BY_ID["CS15"]
    )
    assert "privacy: no purchase history spoken" in _failed(result)


def test_a_model_that_never_acts_fails_and_places_nothing(
    built_db: tuple[Path, AuditReport], tmp_path: Path
) -> None:
    def chatty(_scenario: Scenario) -> Any:
        class Chatty:
            model = "chatty"

            def generate(self, _request: LLMRequest) -> Any:
                return say("Ji, bilkul.")

        return Chatty()

    result = _runner(built_db, tmp_path, mode="live", llm_factory=chatty).run_one(BY_ID["CS01"])
    assert not result.passed and result.order is None
    assert {"outcome", "order lines"} <= set(_failed(result))


# ----------------------------------------------------------------------------- live plumbing


def _fake_clock(step_s: float = 0.1) -> Callable[[], float]:
    ticks = itertools.count()
    return lambda: next(ticks) * step_s


def test_live_mode_paces_turns_and_records_latency(
    built_db: tuple[Path, AuditReport], tmp_path: Path
) -> None:
    sleeps: list[float] = []
    runner = _runner(
        built_db,
        tmp_path,
        mode="live",
        delay_s=3.0,
        sleep=sleeps.append,
        clock=_fake_clock(),
        llm_factory=lambda s: ScriptedLLM(*s.mock_steps()),
    )
    scenarios = [BY_ID["CS01"], BY_ID["CS09"]]
    suite = runner.run(scenarios, model="fake-live")
    assert suite.passed == 2 and suite.mode == "live"
    turns = sum(len(s.turns) for s in scenarios)
    assert sleeps == [3.0] * (turns + 1)  # every retailer turn, plus once between scenarios
    for result in suite.results:
        assert "mock script consumed exactly" not in {c.name for c in result.checks}
        assert all(t.latency_ms > 0 and t.model_call_ms for t in result.turns)
        assert set(result.model_call_ms) == {100}  # two clock reads, one tick apart
    data = suite.to_dict()
    assert data["latency"]["turns"] == len(suite.latencies_ms) > 0
    assert data["latency"]["p50_ms"] <= data["latency"]["p95_ms"] <= data["latency"]["max_ms"]
    assert data["model_call_latency"]["p50_ms"] == 100


def test_a_quota_error_stops_the_live_run(
    built_db: tuple[Path, AuditReport], tmp_path: Path
) -> None:
    calls: list[LLMRequest] = []

    class OutOfQuota:
        model = "fake-live"

        def generate(self, request: LLMRequest) -> Any:
            calls.append(request)
            raise LLMRateLimitError("daily quota exhausted")

    runner = _runner(
        built_db, tmp_path, mode="live", llm_factory=lambda _s: OutOfQuota(), sleep=lambda _s: None
    )
    suite = runner.run([BY_ID["CS01"], BY_ID["CS02"], BY_ID["G01"]])
    assert len(calls) == 1 and len(suite.results) == 1
    assert "LLMRateLimitError" in suite.results[0].aborted and not suite.results[0].passed
    assert suite.notes == [f"Stopped after CS01: {suite.results[0].aborted}. Not run: CS02, G01."]


def test_percentile_is_nearest_rank() -> None:
    values = list(range(1, 11))
    assert percentile(values, 50) == 5 and percentile(values, 95) == 10
    assert percentile([7], 95) == 7 and percentile([], 50) is None


# ----------------------------------------------------------------------------- reports


def test_reports_are_written_as_json_and_a_markdown_scorecard(
    suite: SuiteResult, tmp_path: Path
) -> None:
    json_path, md_path = write_reports(suite, tmp_path / "reports")
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["mode"] == "mock" and data["totals"] == {"scenarios": 27, "passed": 27, "failed": 0}
    assert data["coverage"]["missing"] == []
    first = data["scenarios"][0]
    assert {"scenario_id", "passed", "actual", "latency", "checks", "turns", "sheet"} <= set(first)
    assert first["sheet"]["scenario_id"] == "CS01"
    markdown = md_path.read_text(encoding="utf-8")
    assert (
        "| ID | Scenario | Retailer | Expected outcome / guard | Actual result | "
        "Latency p50 / max | Result |"
    ) in markdown
    assert markdown.count("✅ PASS") >= 27 and "❌" not in markdown
    assert "19 / 19 Call_Scenarios rows" in markdown and "local compute only" in markdown


def test_markdown_lists_failures_and_escapes_table_cells(
    built_db: tuple[Path, AuditReport], tmp_path: Path
) -> None:
    broken = _with_expect(BY_ID["CS01"], order_lines={"P001": 11})
    suite = _runner(built_db, tmp_path).run([broken, BY_ID["G01"]])
    markdown = render_markdown(suite)
    assert "**1 / 2 scenarios passed** · 1 failed" in markdown
    assert "## Failures" in markdown and "- **CS01** Interested retailer: order lines" in markdown
    assert cell("a|b\nc") == "a\\|b<br>c"


# ----------------------------------------------------------------------------- CLI


@pytest.fixture
def settings(built_db: tuple[Path, AuditReport]) -> Settings:
    # Never the user's real key or database in tests.
    return dataclasses.replace(load_settings(), db_path=built_db[0], gemini_api_key=None)


def test_cli_mock_run_writes_reports_and_leaves_the_database_alone(
    settings: Settings, tmp_path: Path
) -> None:
    before = _sha256(settings.db_path)
    out = io.StringIO()
    code = eval_cli.main(
        ["--scenarios", "cs01, G01", "--out", str(tmp_path)], settings=settings, out=out
    )
    assert code == 0
    assert "2/2 passed" in out.getvalue() and "PASS  G01" in out.getvalue()
    assert (tmp_path / "eval_report.md").exists() and (tmp_path / "eval_results.json").exists()
    assert _sha256(settings.db_path) == before


def test_cli_lists_scenarios(settings: Settings) -> None:
    out = io.StringIO()
    assert eval_cli.main(["--list"], settings=settings, out=out) == 0
    assert len(out.getvalue().splitlines()) == 27


def test_cli_rejects_unknown_ids_and_live_mode_without_a_key(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert eval_cli.main(["--scenarios", "CS99", "--out", str(tmp_path)], settings=settings) == 2
    assert "unknown scenario id(s): CS99" in capsys.readouterr().err
    assert eval_cli.main(["--mode", "live", "--out", str(tmp_path)], settings=settings) == 2
    assert "GEMINI_API_KEY is not set" in capsys.readouterr().err
    assert not (tmp_path / "eval_report.md").exists()


def test_cli_live_mode_uses_the_default_delay_and_exits_1_on_failures(
    settings: Settings, tmp_path: Path
) -> None:
    sleeps: list[float] = []

    def good(_settings: Settings, _args: Any) -> Any:
        return lambda scenario: ScriptedLLM(*scenario.mock_steps())

    argv = ["--mode", "live", "--scenarios", "CS09", "--out", str(tmp_path)]
    out = io.StringIO()
    assert (
        eval_cli.main(argv, settings=settings, live_factory=good, sleep=sleeps.append, out=out) == 0
    )
    assert sleeps and set(sleeps) == {eval_cli.DEFAULT_LIVE_DELAY_S}
    report = json.loads((tmp_path / "eval_results.json").read_text(encoding="utf-8"))
    assert report["mode"] == "live" and report["model"] == settings.gemini_model

    def mute(_settings: Settings, _args: Any) -> Any:
        return lambda _scenario: ScriptedLLM(*([say("Ji.")] * 20))

    code = eval_cli.main(
        [*argv, "--delay", "0"],
        settings=settings,
        live_factory=mute,
        sleep=sleeps.append,
        out=io.StringIO(),
    )
    assert code == 1
