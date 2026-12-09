"""Build (or reset) data/marico.db from the workbook and print the data audit.

Idempotent: every run rebuilds from the Excel snapshot, so stock decrements, orders and
call logs from earlier demo calls are wiped.

    python scripts/build_db.py [--xlsx PATH] [--db PATH] [--json]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from marico_agent.config import load_settings
from marico_agent.db.ingest import build_database, format_audit
from marico_agent.domain.errors import IngestError


def main(argv: list[str] | None = None) -> int:
    settings = load_settings()
    parser = argparse.ArgumentParser(description="Build marico.db from the synthetic workbook.")
    parser.add_argument("--xlsx", type=Path, default=settings.xlsx_path)
    parser.add_argument("--db", type=Path, default=settings.db_path)
    parser.add_argument("--json", action="store_true", help="print the audit report as JSON")
    args = parser.parse_args(argv)

    try:
        report = build_database(args.xlsx, args.db, as_of_date=settings.as_of_date)
    except IngestError as exc:
        print(f"BUILD FAILED: {exc}", file=sys.stderr)
        return 1
    print(report.model_dump_json(indent=2) if args.json else format_audit(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
