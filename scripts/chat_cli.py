#!/usr/bin/env python
"""Talk to the Phase 2 agent in a terminal: you play the retailer, Gemini plays the agent.

Examples:
    python scripts/chat_cli.py --retailer R003              # order flow (window 15:00-17:00)
    python scripts/chat_cli.py --retailer R001              # Do-Not-Call: refused, no LLM call
    python scripts/chat_cli.py --retailer R020 --time 10:30 # Assamese -> Hindi TTS fallback

By default the call runs on a temporary copy of data/marico.db that is thrown away at exit,
so orders and stock changes never touch the real database. --reset-db starts from a fresh
build of the Excel workbook; --live-db writes to the real database (opt-in).

Commands while chatting: /cart /state /brief /prompt /events [n] /order /help /quit
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from marico_agent.agent.events import AgentEvent
from marico_agent.agent.llm import GeminiClient, LLMClient, LLMConfigError
from marico_agent.agent.runner import CallAgent
from marico_agent.calls import start_call
from marico_agent.config import Settings, load_settings
from marico_agent.db.ingest import build_database
from marico_agent.db.repository import Repository, copy_database
from marico_agent.domain.errors import DomainError, IdentityNotVerifiedError

EXIT_OK, EXIT_REFUSED, EXIT_CONFIG = 0, 2, 3
LLMFactory = Callable[[Settings, argparse.Namespace], LLMClient]


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--retailer", default="R003", help="Retailer_ID, e.g. R003")
    parser.add_argument(
        "--time", help="simulated call time HH:MM (default: start of the calling window)"
    )
    parser.add_argument("--model", help="Gemini model (default: GEMINI_MODEL or settings)")
    parser.add_argument("--thinking-level", help="minimal | low | medium | high")
    parser.add_argument("--max-steps", type=int, help="model calls per turn (AGENT_MAX_TOOL_STEPS)")
    db = parser.add_mutually_exclusive_group()
    db.add_argument("--db", type=Path, help="source database to copy (default: MARICO_DB_PATH)")
    db.add_argument(
        "--live-db", action="store_true", help="write to the real database instead of a copy"
    )
    parser.add_argument(
        "--reset-db", action="store_true", help="rebuild from the Excel workbook before the call"
    )
    parser.add_argument("--verbose", action="store_true", help="print full tool results")
    parser.add_argument("--json-events", action="store_true", help="print every event as JSON")
    return parser.parse_args(argv)


# --------------------------------------------------------------------------- database


def prepare_database(args: argparse.Namespace, settings: Settings, workdir: Path) -> Path:
    if args.live_db:
        target = settings.db_path
        if args.reset_db or not target.exists():
            build_database(settings.xlsx_path, target, as_of_date=settings.as_of_date)
        return target
    target = workdir / "marico.db"
    source = args.db or settings.db_path
    if args.reset_db or not source.exists():
        build_database(settings.xlsx_path, target, as_of_date=settings.as_of_date)
    else:
        copy_database(source, target)
    return target


def _db_label(args: argparse.Namespace, settings: Settings) -> str:
    if args.live_db:
        return f"LIVE {settings.db_path} (writes persist)"
    origin = "fresh build of the Excel workbook" if args.reset_db else "copy of the database"
    return f"temporary {origin} (discarded at exit)"


# --------------------------------------------------------------------------- output


class Printer:
    def __init__(self, out: TextIO, *, verbose: bool, json_events: bool) -> None:
        self.out = out
        self.verbose = verbose
        self.json_events = json_events

    def line(self, text: str = "") -> None:
        print(text, file=self.out, flush=True)

    def json(self, value: Any) -> None:
        self.line(json.dumps(value, indent=2, ensure_ascii=False))

    def event(self, event: AgentEvent) -> None:
        if self.json_events:
            self.line(json.dumps(event.to_dict(), ensure_ascii=False))
            return
        p = event.payload
        if event.type == "tool_call":
            args = ", ".join(f"{k}={v!r}" for k, v in p["arguments"].items())
            self.line(f"    -> {p['name']}({args})")
        elif event.type == "tool_result":
            if p["ok"]:
                detail = json.dumps(p["result"], ensure_ascii=False) if self.verbose else "ok"
                self.line(f"    <- {detail}")
            else:
                error = p["error"]
                self.line(f"    <- {error['code']}: {error['message']}")
                if self.verbose and error.get("details"):
                    self.line(f"       {json.dumps(error['details'], ensure_ascii=False)}")
        elif event.type == "cart_update":
            self.line("    " + _cart_text(p["cart"], p["confirmation_state"]))
        elif event.type == "state_change":
            changes = "; ".join(f"{k}: {a} -> {b}" for k, (a, b) in p["changes"].items())
            self.line(f"    [state] {changes}")
            self.line(f"    [tools] {', '.join(p['available_tools']) or '(none)'}")
        elif event.type == "order_placed":
            order = p["order"]
            self.line(
                f"    [order] {order['order_id']} placed: {order['total_units']} units, "
                f"Rs {order['order_value_inr']}"
            )


def _cart_text(cart: dict[str, Any], state: str) -> str:
    lines = ", ".join(
        f"{line['sku_id']} {line['product_name']} {line['pack_size']} x {line['quantity_units']}"
        for line in cart["lines"]
    )
    return (
        f"[cart v{cart['version']} {state}] {lines or 'empty'} | "
        f"{cart['total_units']} units, Rs {cart['total_value_inr']}"
    )


# --------------------------------------------------------------------------- commands


def _command(command: str, agent: CallAgent, printer: Printer) -> bool:
    """Handle a /command. Returns False to quit."""
    name, _, arg = command.partition(" ")
    session = agent.session
    if name in {"/quit", "/exit"}:
        return False
    if name == "/cart":
        printer.line(_cart_text(session.cart.snapshot(), str(session.confirmation_state)))
    elif name == "/state":
        printer.json(
            {**session.metadata(), "available_tools": agent.dispatcher.available_tool_names()}
        )
    elif name == "/brief":
        try:  # goes through the privacy gate like the tools do
            printer.json(agent.dispatcher.ctx.private.brief().model_dump(mode="json"))
        except IdentityNotVerifiedError as exc:
            printer.line(f"[refused] {exc.code}: {exc.message}")
    elif name == "/prompt":
        printer.line(agent.system_prompt())
    elif name == "/events":
        count = int(arg) if arg.strip().isdigit() else 10
        for event in agent.events.history[-count:]:
            printer.line(json.dumps(event.to_dict(), ensure_ascii=False))
    elif name == "/order":
        if session.placed_order_id:
            printer.json(agent.repo.get_order(session.placed_order_id))
        else:
            printer.line("No order placed yet.")
    else:
        printer.line("Commands: /cart /state /brief /prompt /events [n] /order /help /quit")
    return True


# --------------------------------------------------------------------------- main


def default_llm_factory(settings: Settings, args: argparse.Namespace) -> LLMClient:
    return GeminiClient(
        api_key=settings.gemini_api_key,
        model=args.model or settings.gemini_model,
        thinking_level=args.thinking_level or settings.gemini_thinking_level,
        max_retries=settings.gemini_max_retries,
        max_delay_s=settings.gemini_max_retry_delay_s,
    )


def main(
    argv: list[str] | None = None,
    *,
    llm_factory: LLMFactory = default_llm_factory,
    input_fn: Callable[[str], str] = input,
    out: TextIO | None = None,
    settings: Settings | None = None,
) -> int:
    args = parse_args(argv)
    settings = settings or load_settings()
    printer = Printer(out or sys.stdout, verbose=args.verbose, json_events=args.json_events)
    echo_input = not (sys.stdin.isatty() and input_fn is input)

    with tempfile.TemporaryDirectory(prefix="marico-chat-") as workdir:
        db_path = prepare_database(args, settings, Path(workdir))
        repo = Repository.open(db_path)
        try:
            return _run(args, settings, repo, printer, llm_factory, input_fn, echo_input)
        finally:
            repo.close()


def _run(
    args: argparse.Namespace,
    settings: Settings,
    repo: Repository,
    printer: Printer,
    llm_factory: LLMFactory,
    input_fn: Callable[[str], str],
    echo_input: bool,
) -> int:
    retailer_id = args.retailer.strip().upper()
    try:
        window = repo.get_preferences(retailer_id).preferred_calling_window
        simulated_time = args.time or window.split("-")[0]
        session = start_call(repo, retailer_id, simulated_time=simulated_time)
    except DomainError as exc:
        printer.line(f"[call refused] {exc.code}: {exc.message}")
        return EXIT_REFUSED

    printer.line(f"Call {session.call_id}: {session.store_name}, {session.city} ({retailer_id})")
    printer.line(f"Simulated time {simulated_time}, calling window {window}")
    fallback = " (TTS fallback applied)" if session.tts_fallback_applied else ""
    printer.line(
        f"Language: preferred {session.preferred_language} -> TTS {session.tts_language} "
        f"[{session.tts_language_code}]{fallback}"
    )
    printer.line(f"Database: {_db_label(args, settings)}")

    try:
        llm = llm_factory(settings, args)
    except LLMConfigError as exc:
        printer.line(f"[config] {exc}")
        return EXIT_CONFIG
    model = getattr(llm, "model", "custom client")
    printer.line(f"Model: {model}. Type the retailer's words; /help lists commands.\n")

    agent = CallAgent(
        repo, session, llm, max_tool_steps=args.max_steps or settings.agent_max_tool_steps
    )
    agent.subscribe(printer.event)
    try:
        _chat(agent, printer, input_fn, echo_input)
    except KeyboardInterrupt:
        printer.line("\n[interrupted]")

    printer.line(
        f"\nCall {'ended: ' + str(session.outcome) if session.ended else 'left open (no end_call)'}"
    )
    if session.placed_order_id:
        placed = [e for e in agent.events.history if e.type == "order_placed"]
        printer.line("OMS order JSON:")
        printer.json(placed[-1].payload["order"])
    return EXIT_OK


def _chat(
    agent: CallAgent, printer: Printer, input_fn: Callable[[str], str], echo_input: bool
) -> None:
    _say(printer, agent.start())
    while not agent.session.ended:
        try:
            text = input_fn("retailer> ").strip()
        except EOFError:
            printer.line()
            return
        if not text:
            continue
        if echo_input:
            printer.line(f"retailer> {text}")
        if text.startswith("/"):
            if not _command(text, agent, printer):
                return
            continue
        _say(printer, agent.respond(text))


def _say(printer: Printer, turn: Any) -> None:
    note = f"   (fallback: {turn.fallback_reason})" if turn.fallback_reason else ""
    printer.line(f"agent> {turn.text}{note}")


if __name__ == "__main__":
    sys.exit(main())
