#!/usr/bin/env python
"""Evaluate the call agent on the 19 workbook scenarios (CS01-CS19) plus 8 guardrail scenarios.

Examples:
    python scripts/eval_scenarios.py                          # mock: offline, scripted, Rs 0
    python scripts/eval_scenarios.py --list                   # list the scenarios
    python scripts/eval_scenarios.py --scenarios CS13,G05     # a subset
    python scripts/eval_scenarios.py --mode live --scenarios CS01,CS02 --delay 6

mock (default) replays scripted model replies through the real CallAgent, tools, guards and a
fresh SQLite copy per scenario: no network, no API key. live sends the same retailer lines to
real Gemini (it uses your free-tier quota, so it is opt-in, and pacing with --delay helps stay
under the per-minute limit) and records pass/fail, tool traces, guards and turn latency.

Reports: reports/eval_report.md and reports/eval_results.json (change with --out).
Exit code: 0 all passed, 1 a scenario failed, 2 bad arguments or configuration.
data/marico.db is only ever read.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from marico_agent.agent.llm import GeminiClient, LLMConfigError
from marico_agent.config import PROJECT_ROOT, Settings, load_settings
from marico_agent.evals.report import write_reports
from marico_agent.evals.runner import (
    LLMFactory,
    ScenarioResult,
    ScenarioRunner,
    load_sheet,
    mock_llm_factory,
)
from marico_agent.evals.scenarios import ALL_SCENARIOS, BY_ID, Scenario

DEFAULT_LIVE_DELAY_S = 5.0  # free tier: about 10-15 requests a minute, several per turn

LiveFactory = Callable[[Settings, argparse.Namespace], LLMFactory]


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--mode",
        choices=("mock", "live"),
        default="mock",
        help="mock: offline scripted replies (default); live: real Gemini calls",
    )
    parser.add_argument(
        "--scenarios", default="", help="comma-separated ids, e.g. CS01,CS13,G05 (default: all)"
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=None,
        help=f"live mode: seconds between turns and scenarios "
        f"(default {DEFAULT_LIVE_DELAY_S:g}; ignored in mock mode)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=PROJECT_ROOT / "reports",
        help="report directory (default: reports/)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="source database, only read (default: MARICO_DB_PATH or data/marico.db)",
    )
    parser.add_argument("--model", default=None, help="live mode: Gemini model override")
    parser.add_argument("--thinking-level", default=None, help="live mode: e.g. low")
    parser.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help="model calls per retailer turn (default: AGENT_MAX_TOOL_STEPS)",
    )
    parser.add_argument("--list", action="store_true", help="list the scenarios and exit")
    return parser.parse_args(argv)


def select(ids: str) -> list[Scenario]:
    if not ids.strip():
        return list(ALL_SCENARIOS)
    wanted = [i.strip().upper() for i in ids.split(",") if i.strip()]
    unknown = [i for i in wanted if i not in BY_ID]
    if unknown:
        raise ValueError(f"unknown scenario id(s): {', '.join(unknown)}. Use --list to see them.")
    return [BY_ID[i] for i in dict.fromkeys(wanted)]


def gemini_factory(settings: Settings, args: argparse.Namespace) -> LLMFactory:
    """One GeminiClient shared by every scenario; raises LLMConfigError without a key."""
    client = GeminiClient(
        api_key=settings.gemini_api_key,
        model=args.model or settings.gemini_model,
        thinking_level=args.thinking_level or settings.gemini_thinking_level,
        max_retries=settings.gemini_max_retries,
        max_delay_s=settings.gemini_max_retry_delay_s,
    )
    return lambda _scenario: client


def main(
    argv: list[str] | None = None,
    *,
    settings: Settings | None = None,
    live_factory: LiveFactory = gemini_factory,
    sleep: Callable[[float], None] | None = None,
    out: TextIO | None = None,
) -> int:
    out = out or sys.stdout
    args = parse_args(argv)
    settings = settings or load_settings()
    try:
        scenarios = select(args.scenarios)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.list:
        for s in scenarios:
            print(f"{s.id:5} {s.retailer_id}  {s.title}: {s.expected}", file=out)
        return 0

    source = args.db or settings.db_path
    if not source.exists():
        print(
            f"error: database not found: {source}. Run scripts/build_db.py first.", file=sys.stderr
        )
        return 2
    max_steps = args.max_steps or settings.agent_max_tool_steps
    if max_steps < 2:
        print("error: --max-steps must be at least 2", file=sys.stderr)
        return 2

    if args.mode == "live":
        try:
            factory = live_factory(settings, args)
        except LLMConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        model = args.model or settings.gemini_model
        delay = DEFAULT_LIVE_DELAY_S if args.delay is None else max(0.0, args.delay)
    else:
        factory, model, delay = mock_llm_factory, "scripted-fake", 0.0

    sheet = load_sheet(source)
    print(
        f"Running {len(scenarios)} scenario(s) in {args.mode} mode"
        + (f" with {model}, {delay:g} s pacing" if args.mode == "live" else "")
        + f". Source DB (read-only): {source}",
        file=out,
        flush=True,
    )

    def progress(result: ScenarioResult) -> None:
        verdict = "PASS" if result.passed else "FAIL"
        print(
            f"  {verdict}  {result.scenario_id:5} {result.title}: {result.actual()}",
            file=out,
            flush=True,
        )

    with tempfile.TemporaryDirectory(prefix="marico-eval-") as workdir:
        runner = ScenarioRunner(
            source,
            Path(workdir),
            mode=args.mode,
            llm_factory=factory,
            delay_s=delay,
            max_tool_steps=max_steps,
            **({"sleep": sleep} if sleep else {}),
        )
        suite = runner.run(scenarios, model=model, sheet=sheet, progress=progress)

    json_path, md_path = write_reports(suite, args.out)
    for note in suite.notes:
        print(f"  note: {note}", file=out)
    print(
        f"{suite.passed}/{len(suite.results)} passed. Reports: {md_path} and {json_path}", file=out
    )
    return 0 if suite.failed == 0 and not suite.notes else 1


if __name__ == "__main__":
    raise SystemExit(main())
