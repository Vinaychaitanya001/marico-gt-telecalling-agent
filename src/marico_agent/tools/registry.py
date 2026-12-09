"""Tool registry and dispatcher.

Privacy gate, layer 2: the tool list offered to the LLM is derived from the session's
identity status, and `dispatch` refuses any tool outside that list (hallucinated or
replayed calls included). Every call is validated, executed and written to the audit log.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from marico_agent.db.repository import Repository
from marico_agent.domain.errors import (
    CallEndedError,
    DomainError,
    IdentityNotVerifiedError,
    InvalidToolInputError,
    ToolNotAvailableError,
    UnknownToolError,
)
from marico_agent.domain.session import CallSession, ConfirmationState, IdentityStatus
from marico_agent.tools import catalog, identity, order, outcomes
from marico_agent.tools.schemas import (
    CallerStatementInput,
    EndCallInput,
    EscalateInput,
    MarketInsightInput,
    NoInput,
    PlaceOrderInput,
    RecordComplaintInput,
    ResolveSkuInput,
    ScheduleCallbackInput,
    SetLineQuantityInput,
    SkuInput,
    ToolContext,
)

log = logging.getLogger(__name__)

UNVERIFIED, VERIFIED, WRONG_PARTY = (
    IdentityStatus.UNVERIFIED,
    IdentityStatus.VERIFIED,
    IdentityStatus.WRONG_PARTY,
)
ANY_IDENTITY = frozenset(IdentityStatus)
VERIFIED_ONLY = frozenset({VERIFIED})


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    handler: Callable[[ToolContext, Any], dict[str, Any]]
    identity_states: frozenset[IdentityStatus]
    order_tool: bool = False  # withdrawn once the order is placed


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "confirm_identity",
        "Record that the person on the line confirmed they are the named store. Call only "
        "after they clearly confirm the store name you said in the opening line.",
        CallerStatementInput, identity.confirm_identity, frozenset({UNVERIFIED}),
    ),
    ToolSpec(
        "report_wrong_party",
        "Record that the person on the line is not the named retailer. Afterwards share "
        "nothing about the retailer, apologise and end the call.",
        CallerStatementInput, identity.report_wrong_party, frozenset({UNVERIFIED, VERIFIED}),
    ),
    ToolSpec(
        "schedule_callback",
        "Record a callback request (e.g. retailer is busy and asks to be called after 5 PM).",
        ScheduleCallbackInput, outcomes.schedule_callback, ANY_IDENTITY,
    ),
    ToolSpec(
        "record_dnc",
        "Record that the caller asked never to be called again. Sets the Do-Not-Call flag.",
        CallerStatementInput, outcomes.record_dnc, ANY_IDENTITY,
    ),
    ToolSpec(
        "escalate_to_human",
        "Ask a human sales representative to call back: explicit request for a person, a "
        "discount request (never promise one), a complaint or a query you cannot answer.",
        EscalateInput, outcomes.escalate_to_human, frozenset({UNVERIFIED, VERIFIED}),
    ),
    ToolSpec(
        "end_call",
        "End the call with its outcome. No tool works after this.",
        EndCallInput, outcomes.end_call, ANY_IDENTITY,
    ),
    ToolSpec(
        "get_retailer_brief",
        "The retailer's purchase history, replenishment suggestions with last-order "
        "quantities, stock at their distributor and at most one cross-sell suggestion.",
        NoInput, identity.get_retailer_brief, VERIFIED_ONLY,
    ),
    ToolSpec(
        "resolve_sku",
        "Turn the retailer's words for a product into SKU candidates. If the status is "
        "AMBIGUOUS, ask the retailer to choose; never pick for them.",
        ResolveSkuInput, catalog.resolve_sku, VERIFIED_ONLY,
    ),
    ToolSpec(
        "check_stock",
        "Available units of a SKU at the retailer's distributor, with in-stock alternatives "
        "when it is out of stock.",
        SkuInput, catalog.check_stock, VERIFIED_ONLY,
    ),
    ToolSpec(
        "get_product_info",
        "Pack size, selling unit, MOQ and billing price of a SKU (MRP is reference only).",
        SkuInput, catalog.get_product_info, VERIFIED_ONLY,
    ),
    ToolSpec(
        "set_line_quantity",
        "Set (not add) the quantity of one SKU in sellable units. Pass the retailer's exact "
        "words in spoken_quantity. 0 removes the line. Never convert boxes, cases or vague "
        "amounts; ask the retailer for the exact number of units instead.",
        SetLineQuantityInput, order.set_line_quantity, VERIFIED_ONLY, order_tool=True,
    ),
    ToolSpec(
        "remove_line",
        "Remove one SKU from the cart.",
        SkuInput, order.remove_line, VERIFIED_ONLY, order_tool=True,
    ),
    ToolSpec(
        "get_cart",
        "The current cart with server-computed totals.",
        NoInput, order.get_cart, VERIFIED_ONLY,
    ),
    ToolSpec(
        "get_order_summary",
        "Start the read-back: returns every line, the total and a summary_id. Read it all to "
        "the retailer and wait for their explicit confirmation.",
        NoInput, order.get_order_summary, VERIFIED_ONLY, order_tool=True,
    ),
    ToolSpec(
        "place_order",
        "Place the order after the retailer explicitly confirmed the latest read-back. Pass "
        "the summary_id and the retailer's exact confirming words.",
        PlaceOrderInput, order.place_order, VERIFIED_ONLY, order_tool=True,
    ),
    ToolSpec(
        "record_complaint",
        "Record a complaint about a previous order (e.g. wrong quantity delivered).",
        RecordComplaintInput, outcomes.record_complaint, VERIFIED_ONLY,
    ),
    ToolSpec(
        "record_market_insight",
        "Record useful market information, e.g. a competitor promotion or that the store is "
        "stocked up.",
        MarketInsightInput, outcomes.record_market_insight, VERIFIED_ONLY,
    ),
)  # fmt: skip

REGISTRY: dict[str, ToolSpec] = {spec.name: spec for spec in TOOLS}


def available_tools(session: CallSession) -> list[ToolSpec]:
    if session.ended:
        return []
    placed = session.confirmation_state is ConfirmationState.PLACED
    return [
        spec
        for spec in TOOLS
        if session.identity_status in spec.identity_states and not (placed and spec.order_tool)
    ]


class ToolDispatcher:
    def __init__(
        self,
        repo: Repository,
        session: CallSession,
        listeners: Iterable[Callable[[dict[str, Any]], None]] = (),
    ) -> None:
        self.ctx = ToolContext(repo=repo, session=session)
        self.listeners = list(listeners)

    @property
    def session(self) -> CallSession:
        return self.ctx.session

    def available_tool_names(self) -> list[str]:
        return [spec.name for spec in available_tools(self.session)]

    def tool_definitions(self) -> list[dict[str, Any]]:
        """Provider-neutral JSON-schema declarations of the tools available right now."""
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.input_model.model_json_schema(),
            }
            for spec in available_tools(self.session)
        ]

    def dispatch(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        event_type = "TOOL_CALL"
        try:
            result = self._run(name, arguments)
            response: dict[str, Any] = {"ok": True, "tool": name, "result": result}
        except IdentityNotVerifiedError as exc:
            event_type = "ACCESS_DENIED"
            response = {"ok": False, "tool": name, "error": exc.to_dict()}
        except DomainError as exc:
            response = {"ok": False, "tool": name, "error": exc.to_dict()}

        error_code = None if response["ok"] else response["error"]["code"]
        self.ctx.repo.audit(
            event_type,
            session=self.session,
            tool_name=name,
            ok=response["ok"],
            error_code=error_code,
            payload={"arguments": arguments, "error": response.get("error")},
        )
        self._emit({"type": "tool_call", "tool": name, "arguments": arguments,
                    "response": response, "session": self.session.metadata()})  # fmt: skip
        return response

    def _run(self, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
        if self.session.ended:
            raise CallEndedError("The call has ended.")
        spec = REGISTRY.get(name)
        if spec is None:
            raise UnknownToolError(f"No tool named {name!r}.", tool=name)
        if spec not in available_tools(self.session):
            if not self.session.is_verified and VERIFIED in spec.identity_states:
                raise IdentityNotVerifiedError(
                    "The caller has not confirmed they are this retailer. Do not share any "
                    "retailer information.",
                    tool=name,
                    identity_status=str(self.session.identity_status),
                )
            raise ToolNotAvailableError(
                f"{name} is not available now.",
                tool=name,
                identity_status=str(self.session.identity_status),
                confirmation_state=str(self.session.confirmation_state),
            )
        if arguments is not None and not isinstance(arguments, dict):
            raise InvalidToolInputError("Tool arguments must be a JSON object.", tool=name)
        try:
            args = spec.input_model.model_validate(arguments or {})
        except ValidationError as exc:
            raise InvalidToolInputError(
                "Invalid tool arguments.",
                tool=name,
                errors=[
                    {"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
                    for e in exc.errors(include_url=False)
                ],
            ) from exc
        return spec.handler(self.ctx, args)

    def _emit(self, event: dict[str, Any]) -> None:
        for listener in self.listeners:
            try:
                listener(event)
            except Exception:  # a broken UI listener must not break the call
                log.exception("tool event listener failed")
