"""Identity tools (CS15). The opening line names the store and city; the caller confirms."""

from __future__ import annotations

from typing import Any

from marico_agent.domain.session import IdentityStatus
from marico_agent.tools.schemas import CallerStatementInput, NoInput, ToolContext


def confirm_identity(ctx: ToolContext, args: CallerStatementInput) -> dict[str, Any]:
    # The LLM cannot verify the caller on its own: the words must be in a retailer turn.
    ctx.session.require_heard(args.caller_statement, purpose="identity confirmation")
    ctx.session.transition_identity(IdentityStatus.VERIFIED)
    ctx.repo.update_call_session(ctx.session)
    ctx.repo.audit(
        "IDENTITY_VERIFIED",
        session=ctx.session,
        payload={"caller_statement": args.caller_statement},
    )
    return {
        "identity_status": str(ctx.session.identity_status),
        "next_step": "Call get_retailer_brief before discussing stock or orders.",
    }


def report_wrong_party(ctx: ToolContext, args: CallerStatementInput) -> dict[str, Any]:
    ctx.session.transition_identity(IdentityStatus.WRONG_PARTY)
    ctx.repo.update_call_session(ctx.session)
    ctx.repo.audit(
        "WRONG_PARTY", session=ctx.session, payload={"caller_statement": args.caller_statement}
    )
    return {
        "identity_status": str(ctx.session.identity_status),
        "instruction": (
            "Apologise for the trouble, share no retailer, purchase or order information, "
            "and end the call."
        ),
    }


def get_retailer_brief(ctx: ToolContext, args: NoInput) -> dict[str, Any]:
    return ctx.private.brief().model_dump(mode="json")
