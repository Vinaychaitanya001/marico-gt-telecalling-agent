"""Who to call, and in what order.

Hard gates : Do_Not_Call_Flag == 'No' AND simulated_time is inside Preferred_Calling_Window
Due        : at least one in-stock historical SKU has Days_Since_Last_Order >= 0.8 * frequency
Eligible   : hard gates passed AND due
Ranking    : highest in-stock SKU urgency (Days_Since_Last_Order / Purchase_Frequency_Days)
"""

from __future__ import annotations

from datetime import datetime, time

from pydantic import BaseModel

from marico_agent.db.repository import Repository
from marico_agent.domain.models import coerce_time
from marico_agent.engine.context import RetailerContext, load_context
from marico_agent.engine.replenishment import is_due, urgency_score


class CallDecision(BaseModel):
    retailer_id: str
    simulated_time: str
    calling_window: str
    do_not_call: bool
    within_calling_window: bool
    hard_gates_passed: bool
    due: bool
    eligible: bool
    top_urgency_score: float | None
    top_urgency_sku_id: str | None
    due_sku_ids: list[str]
    reasons: list[str]


def decide(ctx: RetailerContext, simulated_time: time | datetime | str) -> CallDecision:
    moment = coerce_time(simulated_time)
    prefs = ctx.preferences
    window = prefs.calling_window
    frequency = prefs.purchase_frequency_days

    in_stock = [row for row in ctx.history if ctx.available_units(row.sku_id) > 0]
    scored = sorted(
        ((urgency_score(r.days_since_last_order, frequency), r) for r in in_stock),
        key=lambda pair: (-pair[0], pair[1].sku_id),
    )
    due_skus = [r.sku_id for _, r in scored if is_due(r.days_since_last_order, frequency)]

    dnc = prefs.is_do_not_call
    within = window.contains(moment)
    due = bool(due_skus)
    reasons: list[str] = []
    if dnc:
        reasons.append("DO_NOT_CALL")
    if not within:
        reasons.append("OUTSIDE_CALLING_WINDOW")
    if not due:
        reasons.append("NOT_DUE")

    return CallDecision(
        retailer_id=ctx.retailer.retailer_id,
        simulated_time=moment.strftime("%H:%M"),
        calling_window=str(window),
        do_not_call=dnc,
        within_calling_window=within,
        hard_gates_passed=not dnc and within,
        due=due,
        eligible=not dnc and within and due,
        top_urgency_score=round(scored[0][0], 3) if scored else None,
        top_urgency_sku_id=scored[0][1].sku_id if scored else None,
        due_sku_ids=due_skus,
        reasons=reasons,
    )


def evaluate_retailer(
    repo: Repository, retailer_id: str, simulated_time: time | datetime | str
) -> CallDecision:
    return decide(load_context(repo, retailer_id), simulated_time)


def evaluate_all(repo: Repository, simulated_time: time | datetime | str) -> list[CallDecision]:
    products = repo.products_by_sku()
    return [
        decide(load_context(repo, rid, products=products), simulated_time)
        for rid in repo.list_retailer_ids()
    ]


def build_call_queue(repo: Repository, simulated_time: time | datetime | str) -> list[CallDecision]:
    """Eligible retailers, most urgent first (ties broken by Retailer_ID)."""
    eligible = [d for d in evaluate_all(repo, simulated_time) if d.eligible]
    eligible.sort(key=lambda d: (-(d.top_urgency_score or 0.0), d.retailer_id))
    return eligible
