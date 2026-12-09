"""Starting a call: Do-Not-Call and calling-window gates, brief, session and audit row."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime, time
from typing import Any

from marico_agent.db.repository import Repository
from marico_agent.domain.errors import DoNotCallError, OutsideCallingWindowError
from marico_agent.domain.models import coerce_time
from marico_agent.domain.session import CallSession, utc_now
from marico_agent.engine.brief import generate_brief


def start_call(
    repo: Repository,
    retailer_id: str,
    *,
    simulated_time: time | datetime | str,
    clock: Callable[[], datetime] = utc_now,
    call_id: str | None = None,
) -> CallSession:
    """Open a call session. Refuses Do-Not-Call retailers and calls outside their window.

    "Due" is not a gate here: it decides the call queue's order (engine.eligibility).
    """
    moment = coerce_time(simulated_time)
    brief = generate_brief(repo, retailer_id, simulated_time=moment)
    decision = brief.call_decision
    assert decision is not None

    if decision.do_not_call or not decision.within_calling_window:
        error = (
            DoNotCallError(f"{retailer_id} is on the Do-Not-Call list.", retailer_id=retailer_id)
            if decision.do_not_call
            else OutsideCallingWindowError(
                f"{decision.simulated_time} is outside {retailer_id}'s calling window "
                f"{decision.calling_window}.",
                retailer_id=retailer_id,
                calling_window=decision.calling_window,
                simulated_time=decision.simulated_time,
            )
        )
        repo.audit(
            "CALL_REFUSED", ok=False, error_code=error.code,
            payload={"retailer_id": retailer_id, "simulated_time": decision.simulated_time},
        )  # fmt: skip
        raise error

    session = CallSession(
        call_id=call_id or f"CALL-{uuid.uuid4().hex[:10].upper()}",
        retailer_id=retailer_id,
        distributor_id=brief.retailer.distributor_id,
        store_name=brief.retailer.retailer_name,
        city=brief.retailer.city,
        preferred_language=brief.language.preferred_language,
        tts_language=brief.language.tts_language,
        tts_language_code=brief.language.tts_language_code,
        tts_fallback_applied=brief.language.tts_fallback_applied,
        simulated_time=moment,
        started_at=clock(),
        clock=clock,
    )
    session._brief = brief
    repo.insert_call_session(session)
    repo.audit("SESSION_STARTED", session=session, payload={"due": decision.due})
    return session


def opening_context(session: CallSession) -> dict[str, Any]:
    """What the LLM may know before identity is confirmed (privacy gate, layer 1)."""
    return session._brief.pre_verification_view()
