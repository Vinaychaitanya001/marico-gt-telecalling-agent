"""Print a sample pre-call brief and a scripted end-to-end call that places an OMS order.

Runs against a temporary copy of the database, so data/marico.db is never modified.

    python scripts/sample_outputs.py [--retailer R003] [--time 16:00]
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

from marico_agent.calls import opening_context, start_call
from marico_agent.config import load_settings
from marico_agent.db.repository import Repository
from marico_agent.engine.brief import generate_brief
from marico_agent.tools.registry import ToolDispatcher


def _show(dispatcher: ToolDispatcher, tool: str, args: dict | None = None) -> dict:
    response = dispatcher.dispatch(tool, args)
    status = "ok" if response["ok"] else f"ERROR {response['error']['code']}"
    print(f"  -> {tool}({json.dumps(args or {}, ensure_ascii=False)})  [{status}]")
    return response


def main(argv: list[str] | None = None) -> int:
    settings = load_settings()
    parser = argparse.ArgumentParser(description="Sample brief and OMS order.")
    parser.add_argument("--retailer", default="R003")
    parser.add_argument("--time", default="16:00", help="simulated call time, HH:MM")
    parser.add_argument("--db", type=Path, default=settings.db_path)
    parser.add_argument(
        "--out-dir", type=Path, help="also write brief_<id>.json and oms_order_<id>.json here"
    )
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory() as tmp:
        db_copy = Path(tmp) / "marico.db"
        shutil.copy(args.db, db_copy)
        repo = Repository.open(db_copy)

        print("=" * 30, f"generate_brief({args.retailer!r}, simulated_time={args.time!r})")
        brief = generate_brief(repo, args.retailer, simulated_time=args.time)
        print(brief.model_dump_json(indent=2))

        print("\n" + "=" * 30, "Scripted call")
        session = start_call(repo, args.retailer, simulated_time=args.time)
        d = ToolDispatcher(repo, session)
        print(
            "  pre-verification context:", json.dumps(opening_context(session), ensure_ascii=False)
        )
        print("  tools offered before verification:", d.available_tool_names())

        def agent(text: str) -> None:
            session.add_turn("agent", text)
            print(f"  AGENT   : {text}")

        def retailer(text: str) -> None:
            session.add_turn("retailer", text)
            print(f"  RETAILER: {text}")

        agent(opening_context(session)["opening_line_hint"])
        retailer("Haan ji, Friends Provisions hi hai. Boliye.")
        _show(d, "confirm_identity", {"caller_statement": "Haan ji, Friends Provisions hi hai."})
        _show(d, "get_retailer_brief")
        retailer("Saffola Oats 500 gram khatam ho gaya hai, 10 bhej do.")
        _show(d, "resolve_sku", {"query": "Saffola Oats 500 gram"})
        _show(
            d,
            "set_line_quantity",
            {"sku_id": "P009", "quantity_units": 10, "spoken_quantity": "10"},
        )
        retailer("Nahi, 15 kar do.")
        r = _show(
            d,
            "set_line_quantity",
            {"sku_id": "P009", "quantity_units": 15, "spoken_quantity": "15 kar do"},
        )
        agent(f"Sirf {r['error']['details']['available']} pieces available hain. Utne bhej doon?")
        retailer("Theek hai, 13 hi bhej do.")
        _show(
            d,
            "set_line_quantity",
            {"sku_id": "P009", "quantity_units": 13, "spoken_quantity": "13 hi bhej do"},
        )
        retailer("Parachute 500 ml ke 6 pieces bhi.")
        _show(d, "resolve_sku", {"query": "Parachute 500 ml"})
        _show(
            d,
            "set_line_quantity",
            {"sku_id": "P001", "quantity_units": 6, "spoken_quantity": "500 ml ke 6 pieces"},
        )
        agent("Ek suggestion: Livon Serum 50 ml aapke store mein abhi nahi hai. Try karenge?")
        retailer("Theek hai, Livon serum ke 5 de do.")
        _show(
            d,
            "set_line_quantity",
            {"sku_id": "P013", "quantity_units": 5, "spoken_quantity": "5 de do"},
        )
        summary = _show(d, "get_order_summary")["result"]
        agent(
            "Order confirm kar loon? "
            + ", ".join(
                f"{line['product_name']} {line['pack_size']} x {line['quantity_units']}"
                for line in summary["lines"]
            )
            + f". Total Rs {summary['total_value_inr']}."
        )
        retailer("Haan, confirm kar dijiye.")
        placed = _show(
            d,
            "place_order",
            {
                "summary_id": summary["summary_id"],
                "confirmation_utterance": "Haan, confirm kar dijiye.",
            },
        )
        _show(d, "end_call", {"outcome": "ORDER_PLACED"})

        print("\n" + "=" * 30, "OMS order JSON (from place_order)")
        print(json.dumps(placed["result"]["order"], indent=2, ensure_ascii=False))
        print("\n  inventory_after:", json.dumps(placed["result"]["inventory_after"]))
        repo.close()

    if args.out_dir:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        outputs = {
            f"brief_{args.retailer}.json": brief.model_dump(mode="json"),
            f"oms_order_{args.retailer}.json": placed["result"]["order"],
        }
        for name, content in outputs.items():
            path = args.out_dir / name
            path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n")
            print(f"  wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
