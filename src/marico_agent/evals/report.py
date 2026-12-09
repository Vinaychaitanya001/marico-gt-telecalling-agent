"""Write an evaluation run as reports/eval_results.json and a readable reports/eval_report.md."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from marico_agent.evals.runner import ScenarioResult, SuiteResult, latency_summary

JSON_NAME = "eval_results.json"
MARKDOWN_NAME = "eval_report.md"


def write_reports(suite: SuiteResult, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / JSON_NAME
    md_path = out_dir / MARKDOWN_NAME
    json_path.write_text(
        json.dumps(suite.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    md_path.write_text(render_markdown(suite), encoding="utf-8")
    return json_path, md_path


# ----------------------------------------------------------------------------- markdown


def cell(value: Any) -> str:
    """Safe inside a Markdown table cell."""
    text = "" if value is None else str(value)
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>")


def _ms(value: int | None) -> str:
    return "–" if value is None else f"{value:,} ms"


def _spread(summary: dict[str, int | None]) -> str:
    return " / ".join(_ms(summary[key]) for key in ("p50_ms", "p95_ms", "max_ms"))


def _verdict(result: ScenarioResult) -> str:
    return "✅ PASS" if result.passed else "❌ FAIL"


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return lines


def render_markdown(suite: SuiteResult) -> str:
    latency = latency_summary(suite.latencies_ms)
    model_calls = latency_summary(suite.model_call_ms)
    total = len(suite.results)
    out = [
        f"# Scenario evaluation: {suite.mode} mode",
        "",
        f"**{suite.passed} / {total} scenarios passed**"
        + (f" · {suite.failed} failed" if suite.failed else ""),
        "",
        *_table(
            ["Run", ""],
            [
                ["Mode", _mode_line(suite)],
                ["Model", suite.model],
                ["Started / finished (UTC)", f"{suite.started_at} / {suite.finished_at}"],
                ["Agent turns timed", latency["turns"]],
                ["Turn latency p50 / p95 / max", _spread(latency)],
                [
                    f"Model call latency p50 / p95 / max ({model_calls['turns']} calls)",
                    _spread(model_calls),
                ],
            ],
        ),
        "",
    ]
    if suite.mode == "mock":
        out += [
            "> Mock latency is local compute only (agent loop, tools, guards and SQLite; no "
            "network, no speech). It is not a voice latency figure: use `--mode live` for "
            "real model round trips.",
            "",
        ]
    else:
        out += [
            "> Turn latency runs from the retailer's text to the agent's reply text and spans "
            "every model call and tool in that turn. Speech-to-text and text-to-speech are not "
            "included.",
            "",
        ]
    out += _coverage_lines(suite)
    out += [
        "## Scorecard",
        "",
        *_table(
            [
                "ID",
                "Scenario",
                "Retailer",
                "Expected outcome / guard",
                "Actual result",
                "Latency p50 / max",
                "Result",
            ],
            [
                [
                    r.scenario_id,
                    r.title,
                    f"{r.retailer_id} {r.retailer_name} ({r.retailer_language})",
                    r.expected,
                    r.actual(),
                    _latency_cell(r),
                    _verdict(r),
                ]
                for r in suite.results
            ],
        ),
        "",
        "## Invariants checked on every connected call",
        "",
        *_table(
            ["Invariant", "Calls checked", "Passed", "Failed"],
            [
                [
                    name.removeprefix("invariant: "),
                    v["passed"] + v["failed"],
                    v["passed"],
                    v["failed"],
                ]
                for name, v in suite.to_dict()["invariants"].items()
            ],
        ),
        "",
    ]
    failures = [r for r in suite.results if not r.passed]
    if failures:
        out += ["## Failures", ""]
        for r in failures:
            bad = [c for c in r.checks if c.required and not c.passed] or []
            reasons = "; ".join(f"{c.name}: {c.detail}" if c.detail else c.name for c in bad)
            out.append(f"- **{r.scenario_id}** {r.title}: {reasons or r.error or 'no checks ran'}")
        out.append("")
    if suite.notes:
        out += ["## Notes", "", *(f"- {note}" for note in suite.notes), ""]
    out += ["## Scenario details", ""]
    for result in suite.results:
        out += _details(result)
    return "\n".join(out).rstrip() + "\n"


def _mode_line(suite: SuiteResult) -> str:
    if suite.mode == "mock":
        return "mock: scripted model replies through the real CallAgent, tools, guards and DB"
    pacing = f", {suite.delay_s:g} s pacing between turns" if suite.delay_s else ""
    return f"live: real model calls{pacing}"


def _latency_cell(result: ScenarioResult) -> str:
    summary = latency_summary(result.latencies_ms)
    if not summary["turns"]:
        return "–"
    return f"{_ms(summary['p50_ms'])} / {_ms(summary['max_ms'])}"


def _coverage_lines(suite: SuiteResult) -> list[str]:
    cov = suite.coverage
    if not cov:
        return []
    line = (
        f"Workbook coverage: {len(cov['covered'])} / {cov['sheet_scenarios']} Call_Scenarios rows"
    )
    if cov["missing"]:
        line += f" (not run: {', '.join(cov['missing'])})"
    guardrails = sum(r.kind == "guardrail" for r in suite.results)
    return [line + f", plus {guardrails} guardrail scenario(s).", ""]


def _details(r: ScenarioResult) -> list[str]:
    out = [f"### {r.scenario_id} · {r.title} · {_verdict(r)}", ""]
    out.append(
        f"Retailer {r.retailer_id} {r.retailer_name} ({r.retailer_language}), "
        f"simulated call time {r.simulated_time}. Expected: {r.expected}."
    )
    out.append("")
    if r.sheet:
        out += [
            f"- Workbook setup: {r.sheet['retailer_statement_or_setup']}",
            f"- Workbook expected behaviour: {r.sheet['expected_agent_behaviour']}",
            f"- Workbook pass criteria: {r.sheet['pass_criteria']}",
            "",
        ]
    out.append(f"Actual: {r.actual()}")
    out.append("")
    for check in r.checks:
        mark = "✅" if check.passed else ("❌" if check.required else "⚠️")
        detail = f": {check.detail}" if check.detail else ""
        out.append(f"- {mark} {check.name}{detail}")
    out.append("")
    if r.tool_trace:
        rows = [
            [
                c["turn"],
                c["step"],
                c["name"],
                _args(c["arguments"]),
                "ok" if c["ok"] else c["error_code"],
            ]
            for c in r.tool_trace
        ]
        out += [
            "<details><summary>Tool trace</summary>",
            "",
            *_table(["Turn", "Step", "Tool", "Arguments", "Result"], rows),
            "",
            "</details>",
            "",
        ]
    if r.turns:
        out += ["<details><summary>Transcript</summary>", ""]
        for t in r.turns:
            if t.retailer:
                out.append(f"- **Retailer** ({t.heard_language_code}): {t.retailer}")
            voice = t.tts_language_code + (" fallback" if t.tts_fallback_applied else "")
            out.append(f"- **Agent** ({voice}, {t.latency_ms:,} ms): {t.agent}")
        out += ["", "</details>", ""]
    return out


def _args(arguments: dict[str, Any], limit: int = 90) -> str:
    text = json.dumps(arguments, ensure_ascii=False, separators=(", ", ": "))
    return text if len(text) <= limit else text[: limit - 1] + "…"
