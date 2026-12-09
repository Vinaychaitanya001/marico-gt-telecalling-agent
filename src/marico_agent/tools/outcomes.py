"""Non-order outcomes: callback (CS02), complaint (CS06), escalation (CS08/CS10),
Do-Not-Call (CS16), market insight (CS19) and ending the call (CS09, CS15)."""

from __future__ import annotations

from typing import Any

from marico_agent.domain.errors import InvalidToolInputError
from marico_agent.tools.schemas import (
    CallerStatementInput,
    EndCallInput,
    EscalateInput,
    MarketInsightInput,
    RecordComplaintInput,
    ScheduleCallbackInput,
    ToolContext,
)


def schedule_callback(ctx: ToolContext, args: ScheduleCallbackInput) -> dict[str, Any]:
    callback_id = ctx.repo.insert_callback(
        call_id=ctx.session.call_id,
        retailer_id=ctx.session.retailer_id,
        reason=args.reason,
        requested_after=args.requested_after,
        requested_text=args.requested_text,
        identity_status=str(ctx.session.identity_status),
    )
    return {
        "callback_id": callback_id,
        "requested_after": args.requested_after,
        "instruction": "Confirm the callback time politely. Do not push for an order now.",
    }


def record_complaint(ctx: ToolContext, args: RecordComplaintInput) -> dict[str, Any]:
    ctx.private.require_verified("record_complaint")
    if args.related_sku_id:
        ctx.repo.get_product(args.related_sku_id)
    complaint_id = ctx.repo.insert_complaint(
        call_id=ctx.session.call_id,
        retailer_id=ctx.session.retailer_id,
        complaint_type=args.complaint_type,
        related_sku_id=args.related_sku_id,
        description=args.description,
    )
    return {
        "complaint_id": complaint_id,
        "instruction": "Acknowledge the problem and say the team will follow up.",
    }


def escalate_to_human(ctx: ToolContext, args: EscalateInput) -> dict[str, Any]:
    escalation_id = ctx.repo.insert_escalation(
        call_id=ctx.session.call_id,
        retailer_id=ctx.session.retailer_id,
        reason=args.reason,
        notes=args.notes,
        identity_status=str(ctx.session.identity_status),
    )
    instruction = "Tell the retailer a sales representative will call them back."
    if args.reason == "DISCOUNT_REQUEST":
        instruction += " Do not promise or apply any discount; prices are unchanged."
    return {"escalation_id": escalation_id, "instruction": instruction}


def record_dnc(ctx: ToolContext, args: CallerStatementInput) -> dict[str, Any]:
    # Do-Not-Call stops all future calls, so it needs the caller's own words.
    ctx.session.require_heard(args.caller_statement, purpose="a Do-Not-Call request")
    event_id = ctx.repo.record_do_not_call(
        call_id=ctx.session.call_id,
        retailer_id=ctx.session.retailer_id,
        caller_statement=args.caller_statement,
        identity_status=str(ctx.session.identity_status),
    )
    return {
        "dnc_event_id": event_id,
        "do_not_call_flag": "Yes",
        "instruction": "Confirm they will not be called again, thank them and end the call.",
    }


def record_market_insight(ctx: ToolContext, args: MarketInsightInput) -> dict[str, Any]:
    ctx.private.require_verified("record_market_insight")
    insight_id = ctx.repo.insert_market_insight(
        call_id=ctx.session.call_id,
        retailer_id=ctx.session.retailer_id,
        insight_type=args.insight_type,
        competitor_brand=args.competitor_brand,
        description=args.description,
    )
    return {"insight_id": insight_id}


def end_call(ctx: ToolContext, args: EndCallInput) -> dict[str, Any]:
    session = ctx.session
    if args.outcome == "ORDER_PLACED" and session.placed_order_id is None:
        raise InvalidToolInputError(
            "No order was placed on this call; choose another outcome.", outcome=args.outcome
        )
    session.ended = True
    session.outcome = args.outcome
    ctx.repo.update_call_session(session)
    ctx.repo.audit(
        "CALL_ENDED", session=session, payload={"outcome": args.outcome, "notes": args.notes}
    )
    return {"outcome": args.outcome, "order_id": session.placed_order_id}
