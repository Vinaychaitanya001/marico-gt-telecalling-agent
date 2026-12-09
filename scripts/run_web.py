#!/usr/bin/env python
"""Serve the Phase 3 interviewer dashboard (FastAPI + Sarvam voice) on localhost.

Examples:
    python scripts/run_web.py                      # http://127.0.0.1:8000
    python scripts/run_web.py --port 8010
    python scripts/run_web.py --reset-db           # template rebuilt from the Excel workbook

Every call runs on its own temporary copy of the database, removed when the call ends or
the server stops, so data/marico.db is never written. Keys come from .env: GEMINI_API_KEY
(required for the agent) and SARVAM_API_KEY (optional: without it the dashboard is text-only).
"""

from __future__ import annotations

import argparse
import ipaddress
import sys
from pathlib import Path

import uvicorn

from marico_agent.config import load_settings
from marico_agent.web.app import create_app

LOOPBACK_NAMES = {"localhost"}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="port (default 8000)")
    parser.add_argument("--db", type=Path, help="source database (default: MARICO_DB_PATH)")
    parser.add_argument(
        "--reset-db", action="store_true", help="build the template from the Excel workbook"
    )
    parser.add_argument(
        "--log-level",
        default="info",
        choices=["critical", "error", "warning", "info", "debug"],
        help="uvicorn log level",
    )
    return parser.parse_args(argv)


def is_loopback(host: str) -> bool:
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = load_settings()
    if not is_loopback(args.host):
        print(
            f"WARNING: binding to {args.host}. The dashboard has no login and spends your "
            "Gemini / Sarvam quota; browsers also allow the microphone only on https or "
            "localhost.",
            file=sys.stderr,
        )
    if not settings.gemini_api_key:
        print("Note: GEMINI_API_KEY is not set; calls will return LLM_NOT_CONFIGURED.", flush=True)
    if not settings.sarvam_api_key:
        print(
            "Note: SARVAM_API_KEY is not set; voice is off and the dashboard is text-only.",
            flush=True,
        )

    app = create_app(settings, source_db=args.db, rebuild=args.reset_db)
    shown = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
    print(f"Marico dashboard: http://{shown}:{args.port}  (Ctrl+C to stop)", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
