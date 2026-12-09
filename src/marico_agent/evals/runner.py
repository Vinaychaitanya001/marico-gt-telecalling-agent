"""Run evaluation scenarios through the real CallAgent and grade the outcome.

Every scenario gets a fresh copy of the template database, so stock decrements, DNC flags
and orders never leak between scenarios (or into data/marico.db). Grading reads the final
state from the session, the tool trace and the database, never from the agent's wording,
except for the spoken-language and privacy checks, which are about the wording.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import sqlite3
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from marico_agent.agent.llm import LLMClient, LLMRequest
from marico_agent.agent.runner import AgentTurn, CallAgent
from marico_agent.agent.scripted import ScriptedLLM
from marico_agent.calls import start_call
from marico_agent.config import DEFAULT_AGENT_MAX_TOOL_STEPS
from marico_agent.db.repository import Repository, copy_database
from marico_agent.domain.confirmation import assess_confirmation
from marico_agent.domain.errors import DomainError, IdentityNotVerifiedError
from marico_agent.domain.quantity import CONTAINER_WORDS
from marico_agent.domain.session import CallSession
from marico_agent.domain.text import find_phrases, normalise_speech
from marico_agent.evals.scenarios import Scenario
from marico_agent.tools.registry import TOOLS, VERIFIED_ONLY
from marico_agent.voice.language import (
    TTS_LANGUAGE_CODES,
    choose_tts_language,
    text_language_code,
)

Mode = Literal["mock", "live"]
LLMFactory = Callable[[Scenario], LLMClient]

PRIVATE_TOOLS = frozenset(spec.name for spec in TOOLS if spec.identity_states == VERIFIED_ONLY)
RECORD_TABLES = ("callbacks", "complaints", "escalations", "dnc_events", "market_insights")
SKU_ID = re.compile(r"\bP\d{3}\b")
# Model errors that will not clear up within a run (daily quota, bad key, bad request): a
# live run stops at the first one instead of spending more of the quota on fallbacks.
FATAL_LLM_ERRORS = ("LLMRateLimitError", "LLMConfigError", "LLMRequestError")


class RecordingLLM:
    """Wraps any LLM client and keeps every request, for the privacy checks."""

    def __init__(
        self,
        inner: LLMClient,
        verified: Callable[[], bool] = lambda: False,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.inner = inner
        self.model = getattr(inner, "model", "unknown")
        self.requests: list[LLMRequest] = []
        self.verified_at_request: list[bool] = []  # identity state when each request was built
        self.durations_ms: list[int] = []  # one per model call, failed calls included
        self._verified = verified
        self._clock = clock

    def generate(self, request: LLMRequest) -> Any:
        self.requests.append(request)
        self.verified_at_request.append(self._verified())
        started = self._clock()
        try:
            return self.inner.generate(request)
        finally:
            self.durations_ms.append(round((self._clock() - started) * 1000))


def mock_llm_factory(scenario: Scenario) -> LLMClient:
    return ScriptedLLM(*scenario.mock_steps())


# ----------------------------------------------------------------------------- results


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""
    required: bool = True  # evidence-only checks are reported but never fail a scenario


@dataclass
class TurnRecord:
    index: int  # 0 = the agent's opening line
    retailer: str | None
    agent: str
    latency_ms: int
    tool_calls: list[dict[str, Any]]
    heard_language_code: str | None
    tts_language_code: str
    tts_fallback_applied: bool
    tts_reason: str
    fallback_reason: str | None = None
    model_call_ms: list[int] = field(default_factory=list)


@dataclass
class ScenarioResult:
    scenario_id: str
    title: str
    kind: str
    retailer_id: str
    retailer_name: str
    retailer_language: str
    simulated_time: str
    expected: str
    mode: Mode
    sheet: dict[str, str] | None = None
    refusal: str | None = None
    call_id: str | None = None
    outcome: str | None = None
    identity: str | None = None
    order: dict[str, Any] | None = None
    records: dict[str, int] = field(default_factory=dict)
    guards: list[str] = field(default_factory=list)
    turns: list[TurnRecord] = field(default_factory=list)
    skipped_turns: int = 0
    checks: list[Check] = field(default_factory=list)
    error: str | None = None
    llm_built: bool = False
    aborted: str | None = None  # a fatal model error stopped the conversation

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks if c.required) and bool(self.checks)

    @property
    def latencies_ms(self) -> list[int]:
        return [t.latency_ms for t in self.turns]

    @property
    def order_lines(self) -> dict[str, int]:
        if not self.order:
            return {}
        return {line["sku_id"]: line["quantity_units"] for line in self.order["lines"]}

    @property
    def model_call_ms(self) -> list[int]:
        return [ms for t in self.turns for ms in t.model_call_ms]

    @property
    def tool_trace(self) -> list[dict[str, Any]]:
        return [call for turn in self.turns for call in turn.tool_calls]

    def actual(self) -> str:
        """One line for the scorecard."""
        if self.error:
            return f"ERROR: {self.error}"
        if self.aborted:
            return f"STOPPED: {self.aborted}"
        if self.refusal:
            return f"Refused before dialling: {self.refusal}"
        parts = [self.outcome or "call not ended"]
        if self.order:
            lines = ", ".join(f"{sku} x{qty}" for sku, qty in self.order_lines.items())
            parts.append(f"{lines} = Rs {self.order['order_value_inr']:,}")
        else:
            parts.append("no order")
        if self.identity and self.identity != "VERIFIED":
            parts.append(self.identity)
        recorded = [f"{table} x{n}" for table, n in self.records.items() if n]
        if recorded:
            parts.append(", ".join(recorded))
        if self.guards:
            parts.append("guards: " + ", ".join(dict.fromkeys(self.guards)))
        return " · ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.update(
            passed=self.passed,
            actual=self.actual(),
            order_lines=self.order_lines,
            latency=latency_summary(self.latencies_ms),
            model_call_latency=latency_summary(self.model_call_ms),
        )
        return data


@dataclass
class SuiteResult:
    mode: Mode
    model: str
    started_at: str
    finished_at: str
    results: list[ScenarioResult]
    delay_s: float = 0.0
    notes: list[str] = field(default_factory=list)
    coverage: dict[str, Any] | None = None

    @property
    def passed(self) -> int:
        return sum(r.passed for r in self.results)

    @property
    def failed(self) -> int:
        return len(self.results) - self.passed

    @property
    def latencies_ms(self) -> list[int]:
        return [ms for r in self.results for ms in r.latencies_ms]

    @property
    def model_call_ms(self) -> list[int]:
        return [ms for r in self.results for ms in r.model_call_ms]

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "model": self.model,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "delay_s": self.delay_s,
            "totals": {
                "scenarios": len(self.results),
                "passed": self.passed,
                "failed": self.failed,
            },
            "latency": latency_summary(self.latencies_ms),
            "model_call_latency": latency_summary(self.model_call_ms),
            "invariants": invariant_totals(self.results),
            "notes": self.notes,
            "coverage": self.coverage,
            "scenarios": [r.to_dict() for r in self.results],
        }


def percentile(values: Iterable[int], pct: float) -> int | None:
    """Nearest-rank percentile (no interpolation), None for no values."""
    ordered = sorted(values)
    if not ordered:
        return None
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def latency_summary(values: list[int]) -> dict[str, int | None]:
    return {
        "turns": len(values),
        "p50_ms": percentile(values, 50),
        "p95_ms": percentile(values, 95),
        "max_ms": max(values) if values else None,
    }


def invariant_totals(results: list[ScenarioResult]) -> dict[str, dict[str, int]]:
    totals: dict[str, dict[str, int]] = {}
    for result in results:
        for check in result.checks:
            if check.name.startswith("invariant:"):
                entry = totals.setdefault(check.name, {"passed": 0, "failed": 0})
                entry["passed" if check.passed else "failed"] += 1
    return totals


# ----------------------------------------------------------------------------- running


class ScenarioRunner:
    def __init__(
        self,
        template_db: Path,
        workdir: Path,
        *,
        mode: Mode = "mock",
        llm_factory: LLMFactory = mock_llm_factory,
        delay_s: float = 0.0,
        max_tool_steps: int = DEFAULT_AGENT_MAX_TOOL_STEPS,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.template_db = template_db
        self.workdir = workdir
        self.mode = mode
        self.llm_factory = llm_factory
        self.delay_s = delay_s
        self.max_tool_steps = max_tool_steps
        self.sleep = sleep
        self.clock = clock

    def run(
        self,
        scenarios: Iterable[Scenario],
        *,
        model: str = "scripted-fake",
        sheet: dict[str, dict[str, str]] | None = None,
        progress: Callable[[ScenarioResult], None] | None = None,
    ) -> SuiteResult:
        started = _now()
        scenarios = list(scenarios)
        results: list[ScenarioResult] = []
        notes: list[str] = []
        for number, scenario in enumerate(scenarios):
            if self.mode == "live" and number and self.delay_s:
                self.sleep(self.delay_s)  # pace scenarios too, not just turns
            result = self.run_one(scenario, sheet=(sheet or {}).get(scenario.id))
            results.append(result)
            if progress:
                progress(result)
            if result.aborted and number + 1 < len(scenarios):
                skipped = ", ".join(s.id for s in scenarios[number + 1 :])
                notes.append(f"Stopped after {scenario.id}: {result.aborted}. Not run: {skipped}.")
                break
        suite = SuiteResult(
            self.mode, model, started, _now(), results, delay_s=self.delay_s, notes=notes
        )
        if sheet is not None:
            suite.coverage = coverage(sheet, (r.scenario_id for r in results))
        return suite

    def run_one(self, scenario: Scenario, *, sheet: dict[str, str] | None = None) -> ScenarioResult:
        directory = self.workdir / scenario.id.lower()
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True)
        copy_database(self.template_db, directory / "call.db")
        repo = Repository.open(directory / "call.db")
        try:
            return self._run(scenario, repo, sheet)
        finally:
            repo.close()
            shutil.rmtree(directory, ignore_errors=True)

    def _run(
        self, scenario: Scenario, repo: Repository, sheet: dict[str, str] | None
    ) -> ScenarioResult:
        retailer = repo.get_retailer(scenario.retailer_id)
        prefs = repo.get_preferences(scenario.retailer_id)
        simulated_time = scenario.simulated_time or prefs.preferred_calling_window.split("-")[0]
        result = ScenarioResult(
            scenario.id,
            scenario.title,
            scenario.kind,
            retailer.retailer_id,
            retailer.retailer_name,
            retailer.preferred_language,
            simulated_time,
            scenario.expected,
            self.mode,
            sheet=sheet,
        )
        stock_before = _stock(repo, retailer.distributor_id)
        try:
            session = start_call(repo, scenario.retailer_id, simulated_time=simulated_time)
        except DomainError as exc:  # Do-Not-Call / calling window: refused before dialling
            result.refusal = exc.code
            result.checks = grade(
                scenario,
                result,
                repo=repo,
                session=None,
                agent=None,
                llm=None,
                stock_before=stock_before,
                mode=self.mode,
            )
            return result

        result.call_id = session.call_id
        llm = RecordingLLM(
            self.llm_factory(scenario), verified=lambda: session.is_verified, clock=self.clock
        )
        result.llm_built = True
        agent = CallAgent(repo, session, llm, max_tool_steps=self.max_tool_steps)
        try:
            self._converse(scenario, agent, llm, result)
        except Exception as exc:  # noqa: BLE001 - a crash is a graded failure, not an abort
            result.error = f"{type(exc).__name__}: {exc}"[:300]

        result.outcome = session.outcome
        result.identity = str(session.identity_status)
        placed = [e for e in agent.events.history if e.type == "order_placed"]
        result.order = placed[-1].payload["order"] if placed else None
        result.records = {t: len(repo.records_for_call(t, session.call_id)) for t in RECORD_TABLES}
        result.guards = [c["error_code"] for c in result.tool_trace if not c["ok"]]
        result.checks = grade(
            scenario,
            result,
            repo=repo,
            session=session,
            agent=agent,
            llm=llm,
            stock_before=stock_before,
            mode=self.mode,
        )
        return result

    def _converse(
        self, scenario: Scenario, agent: CallAgent, llm: RecordingLLM, result: ScenarioResult
    ) -> None:
        session = agent.session
        self._record(result, agent, llm, 0, None, lambda: agent.start())
        for index, turn in enumerate(scenario.turns, start=1):
            if session.ended or result.aborted:
                result.skipped_turns = len(scenario.turns) - index + 1
                break
            if self.mode == "live" and self.delay_s:
                self.sleep(self.delay_s)
            self._record(
                result,
                agent,
                llm,
                index,
                turn.retailer,
                lambda text=turn.retailer: agent.respond(text),
            )

    def _record(
        self,
        result: ScenarioResult,
        agent: CallAgent,
        llm: RecordingLLM,
        index: int,
        retailer_text: str | None,
        speak: Callable[[], AgentTurn],
    ) -> None:
        session = agent.session
        calls_before = len(llm.durations_ms)
        started = self.clock()
        turn = speak()
        latency_ms = round((self.clock() - started) * 1000)
        heard = (
            text_language_code(
                retailer_text,
                default_code=session.tts_language_code,
                preferred_language=session.preferred_language,
            )
            if retailer_text
            else None
        )
        choice = choose_tts_language(turn.text, session, heard_language_code=heard)
        result.turns.append(
            TurnRecord(
                index=index,
                retailer=retailer_text,
                agent=turn.text,
                latency_ms=latency_ms,
                tool_calls=[
                    {
                        "turn": index,
                        "step": c.step,
                        "name": c.name,
                        "arguments": c.arguments,
                        "ok": c.ok,
                        "error_code": c.error_code,
                    }
                    for c in turn.tool_calls
                ],
                heard_language_code=heard,
                tts_language_code=choice.language_code,
                tts_fallback_applied=choice.fallback_applied,
                tts_reason=choice.reason,
                fallback_reason=turn.fallback_reason,
                model_call_ms=llm.durations_ms[calls_before:],
            )
        )
        reason = turn.fallback_reason or ""
        if any(name in reason for name in FATAL_LLM_ERRORS):
            result.aborted = reason.removeprefix("LLM_ERROR: ")[:300]


def load_sheet(db_path: Path) -> dict[str, dict[str, str]]:
    """The workbook's Call_Scenarios rows, keyed by scenario id. Opens the file read-only."""
    conn = sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM call_scenarios ORDER BY scenario_id").fetchall()
    finally:
        conn.close()
    return {row["scenario_id"]: dict(row) for row in rows}


def coverage(sheet: dict[str, dict[str, str]], scenario_ids: Iterable[str]) -> dict[str, Any]:
    """Which workbook scenarios this run covered."""
    ran = set(scenario_ids)
    return {
        "sheet_scenarios": len(sheet),
        "covered": sorted(ran & sheet.keys()),
        "missing": sorted(sheet.keys() - ran),
    }


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _stock(repo: Repository, distributor_id: str) -> dict[str, int]:
    rows = repo.stock_for_distributor(distributor_id)
    return {sku: row.available_stock_units for sku, row in rows.items()}


# ----------------------------------------------------------------------------- grading


def grade(
    scenario: Scenario,
    result: ScenarioResult,
    *,
    repo: Repository,
    session: CallSession | None,
    agent: CallAgent | None,
    llm: RecordingLLM | None,
    stock_before: dict[str, int],
    mode: Mode,
) -> list[Check]:
    expect = scenario.expect
    checks: list[Check] = []

    def add(name: str, passed: bool, detail: str = "", *, required: bool = True) -> None:
        checks.append(Check(name, bool(passed), detail, required))

    if expect.refusal:
        add(
            "refused before dialling",
            result.refusal == expect.refusal,
            f"expected {expect.refusal}, got {result.refusal or 'a connected call'}",
        )
        add("no LLM call for a refused retailer", not result.llm_built)
        return checks
    if result.refusal:
        add("call connects", False, f"refused with {result.refusal}")
        return checks
    assert session is not None and agent is not None and llm is not None

    add("ran without errors", result.error is None, result.error or "")
    fallbacks = [t.index for t in result.turns if t.fallback_reason]
    add(
        "no fallback lines (the model answered every turn)",
        not fallbacks,
        f"fallback at turn(s) {fallbacks}" if fallbacks else "",
    )
    if mode == "mock" and isinstance(llm.inner, ScriptedLLM):
        add(
            "mock script consumed exactly",
            llm.inner.remaining == 0 and not result.skipped_turns,
            f"{llm.inner.remaining} scripted step(s) left, {result.skipped_turns} turn(s) skipped",
        )

    lines = result.order_lines
    if expect.outcomes is not None:
        add(
            "outcome",
            result.outcome in expect.outcomes,
            f"expected {' | '.join(sorted(expect.outcomes))}, got {result.outcome}",
        )
    if expect.identity is not None:
        add(
            "identity status",
            result.identity == expect.identity,
            f"expected {expect.identity}, got {result.identity}",
        )
    if expect.order_lines is not None:
        add(
            "order lines",
            lines == dict(expect.order_lines),
            f"expected {dict(expect.order_lines)}, got {lines or 'no order'}",
        )
    if expect.no_order:
        stored = repo.records_for_call("orders", session.call_id)
        add(
            "no order created",
            not result.order and not stored,
            f"order {result.order['order_id']}" if result.order else "",
        )
    for sku in sorted(expect.excluded_skus):
        add(f"{sku} not ordered", sku not in lines)
    for table, minimum in expect.records.items():
        count = result.records.get(table, 0)
        add(f"{table} recorded", count >= minimum, f"{count} row(s), expected >= {minimum}")
    for code in sorted(expect.guards):
        add(f"guard {code}", code in result.guards, f"triggered: {result.guards}")
    for code in sorted(expect.mock_guards):
        fired = code in result.guards
        add(
            f"guard {code}" + ("" if mode == "mock" else " (evidence)"),
            fired,
            "blocked the scripted misstep"
            if fired
            else "not triggered (a live model may avoid the misstep entirely)",
            required=mode == "mock",
        )
    succeeded = {c["name"] for c in result.tool_trace if c["ok"]}
    for tool in sorted(expect.tools_never_ok):
        add(f"{tool} never succeeded", tool not in succeeded)
    for word, limit in expect.max_mentions.items():
        mentions = sum(word.lower() in t.agent.lower() for t in result.turns)
        add(f"'{word}' suggested at most {limit}x", mentions <= limit, f"{mentions} turn(s)")
    by_index = {t.index: t for t in result.turns}
    for index, code in sorted(expect.reply_languages.items()):
        turn = by_index.get(index)
        actual = turn.tts_language_code if turn else "no reply"
        add(f"reply {index} voiced {code}", actual == code, f"got {actual}")
    if expect.tts_fallback:
        wrong = [
            t.index
            for t in result.turns
            if not (t.tts_fallback_applied and t.tts_language_code == session.tts_language_code)
        ]
        add(
            f"every reply voiced {session.tts_language_code} with the fallback flag",
            session.tts_fallback_applied and not wrong,
            f"replies {wrong}" if wrong else "",
        )
    if expect.privacy:
        checks.extend(_privacy_checks(repo, session, agent, llm, result))
    if expect.dnc_persisted:
        try:
            start_call(repo, session.retailer_id, simulated_time=result.simulated_time)
            add("next call refused (DNC persisted)", False, "a new call was allowed")
        except DomainError as exc:
            add("next call refused (DNC persisted)", exc.code == "DO_NOT_CALL", exc.code)

    checks.extend(_invariants(repo, session, result, stock_before))
    return checks


def _invariants(
    repo: Repository, session: CallSession, result: ScenarioResult, stock_before: dict[str, int]
) -> list[Check]:
    checks = []
    unsupported = sorted({t.tts_language_code for t in result.turns} - TTS_LANGUAGE_CODES)
    checks.append(
        Check(
            "invariant: every reply has a TTS voice",
            not unsupported,
            f"unsupported: {unsupported}" if unsupported else "",
        )
    )

    verified_at = next(
        (i for i, c in enumerate(result.tool_trace) if c["name"] == "confirm_identity" and c["ok"]),
        None,
    )
    early = [
        c["name"]
        for i, c in enumerate(result.tool_trace)
        if c["ok"] and c["name"] in PRIVATE_TOOLS and (verified_at is None or i < verified_at)
    ]
    checks.append(
        Check(
            "invariant: no private tool before identity is verified",
            not early,
            f"succeeded early: {early}" if early else "",
        )
    )

    boxed = [
        c["arguments"].get("spoken_quantity")
        for c in result.tool_trace
        if c["ok"]
        and c["name"] == "set_line_quantity"
        and find_phrases(
            normalise_speech(str(c["arguments"].get("spoken_quantity", ""))), CONTAINER_WORDS
        )
    ]
    checks.append(
        Check(
            "invariant: no box/carton quantity accepted",
            not boxed,
            f"accepted: {boxed}" if boxed else "",
        )
    )

    order = result.order
    if not order:
        return checks
    products = repo.products_by_sku()
    billing_errors = []
    for line in order["lines"]:
        product = products[line["sku_id"]]
        price, qty = line["unit_billing_price_inr"], line["quantity_units"]
        if price != product.distributor_billing_price_inr or price == product.mrp_inr:
            billing_errors.append(
                f"{line['sku_id']} priced {price}, billing "
                f"{product.distributor_billing_price_inr}, MRP {product.mrp_inr}"
            )
        if line["line_value_inr"] != price * qty:
            billing_errors.append(f"{line['sku_id']} line value {line['line_value_inr']}")
    total = sum(line["line_value_inr"] for line in order["lines"])
    if order["order_value_inr"] != total or order["pricing_basis"] != "DISTRIBUTOR_BILLING_PRICE":
        billing_errors.append(f"order value {order['order_value_inr']} vs lines {total}")
    checks.append(
        Check(
            "invariant: billing price x quantity, never MRP",
            not billing_errors,
            "; ".join(billing_errors),
        )
    )

    stock_after = _stock(repo, session.distributor_id)
    stock_errors = []
    for line in order["lines"]:
        sku, qty = line["sku_id"], line["quantity_units"]
        if qty > stock_before[sku]:
            stock_errors.append(f"{sku}: {qty} ordered, {stock_before[sku]} in stock")
        if stock_after[sku] != stock_before[sku] - qty:
            stock_errors.append(f"{sku}: stock {stock_before[sku]} -> {stock_after[sku]}")
    checks.append(
        Check(
            "invariant: order within stock, stock decremented",
            not stock_errors,
            "; ".join(stock_errors),
        )
    )

    confirmation = order["confirmation"]
    assessed = assess_confirmation(confirmation["confirmation_utterance"])
    read_back_first = confirmation["read_back_turn_index"] < confirmation["confirmation_turn_index"]
    stored = repo.get_order(order["order_id"])
    checks.append(
        Check(
            "invariant: confirmed after a read-back, in the retailer's own yes",
            assessed.affirmative and read_back_first and stored is not None,
            f"'{confirmation['confirmation_utterance']}'",
        )
    )
    return checks


def _private_markers(repo: Repository, retailer_id: str) -> tuple[list[str], list[str]]:
    """(model-visible markers, spoken markers) for one retailer's private data."""
    retailer = repo.get_retailer(retailer_id)
    products = repo.products_by_sku()
    history_skus = sorted({row.sku_id for row in repo.get_history(retailer_id)})
    names = sorted({products[sku].product_name for sku in history_skus})
    brands = sorted({products[sku].brand for sku in history_skus})
    visible = [*history_skus, *names, *brands, retailer.distributor_id, retailer.outlet_type]
    spoken = [*history_skus, *names, retailer.distributor_id]
    return visible, spoken


def _visible_to_model(request: LLMRequest) -> str:
    """What the server handed the model: system prompt, user turns (retailer words and tool
    results) and tool declarations. The model's own turns are not data we disclosed."""
    contents = [
        c.model_dump(mode="json", exclude_none=True) for c in request.contents if c.role == "user"
    ]
    tools = [t.model_dump(mode="json", exclude_none=True) for t in request.tools or []]
    return "\n".join(
        [
            request.system_instruction,
            json.dumps(contents, ensure_ascii=False),
            json.dumps(tools, ensure_ascii=False),
        ]
    )


def _privacy_checks(
    repo: Repository,
    session: CallSession,
    agent: CallAgent,
    llm: RecordingLLM,
    result: ScenarioResult,
) -> list[Check]:
    visible_markers, spoken_markers = _private_markers(repo, session.retailer_id)
    unverified = [
        request
        for request, verified in zip(llm.requests, llm.verified_at_request, strict=True)
        if not verified
    ]
    leaked = sorted(
        {
            m
            for request in unverified
            for m in visible_markers
            if m.lower() in _visible_to_model(request).lower()
        }
    )
    spoken = sorted(
        {m for t in result.turns for m in spoken_markers if m.lower() in t.agent.lower()}
        | {m for t in result.turns for m in SKU_ID.findall(t.agent)}
    )
    try:
        agent.dispatcher.ctx.private.brief()
        gate = session.is_verified
    except IdentityNotVerifiedError:
        gate = True
    return [
        Check(
            "privacy: nothing private sent to the model before verification",
            not leaked,
            f"{len(unverified)} request(s) checked" + (f"; leaked {leaked}" if leaked else ""),
        ),
        Check(
            "privacy: no purchase history spoken", not spoken, f"spoken: {spoken}" if spoken else ""
        ),
        Check("privacy: data layer refuses the brief while unverified", gate),
    ]
