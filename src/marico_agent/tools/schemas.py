"""Tool input models (unknown fields rejected), the OMS order model, and the tool context.

No input model has a price, discount, MRP or distributor field: the LLM cannot supply them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import cached_property
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from marico_agent.db.repository import PrivateDataAccess, Repository
from marico_agent.domain.models import ProductRow
from marico_agent.domain.session import CallSession


def _upper(value: Any) -> Any:
    return value.strip().upper() if isinstance(value, str) else value


SkuIdInput = Annotated[
    str,
    BeforeValidator(_upper),
    StringConstraints(pattern=r"^P\d{3}$"),
    Field(description="SKU_ID from Product_Master, e.g. 'P001'."),
]
Utterance = Annotated[str, StringConstraints(min_length=1, max_length=500)]
ClockTime = Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NoInput(ToolInput):
    pass


class CallerStatementInput(ToolInput):
    caller_statement: Utterance = Field(description="The caller's own words, verbatim.")


class ResolveSkuInput(ToolInput):
    query: Annotated[str, StringConstraints(min_length=1, max_length=200)] = Field(
        description="The retailer's words naming the product, e.g. 'Parachute small bottle'."
    )


class SkuInput(ToolInput):
    sku_id: SkuIdInput


class SetLineQuantityInput(ToolInput):
    sku_id: SkuIdInput
    quantity_units: int = Field(
        ge=0,
        le=10_000,
        description="Absolute quantity in sellable units (Selling_Unit). 0 removes the line.",
    )
    spoken_quantity: Utterance = Field(
        description="The retailer's exact words for the quantity, e.g. '15 pieces' or '2 boxes'."
    )


class PlaceOrderInput(ToolInput):
    summary_id: Annotated[str, StringConstraints(pattern=r"^SUM-[0-9A-F]{12}$")] = Field(
        description="summary_id returned by the latest get_order_summary call."
    )
    confirmation_utterance: Utterance = Field(
        description="The retailer's exact words confirming the order after the read-back."
    )


class ScheduleCallbackInput(ToolInput):
    reason: Literal["BUSY", "RETAILER_REQUESTED", "DECISION_MAKER_UNAVAILABLE", "OTHER"]
    requested_text: Utterance = Field(description="The caller's words about when to call back.")
    requested_after: ClockTime | None = Field(
        default=None, description="Earliest callback time as HH:MM (24h), if one was given."
    )


class RecordComplaintInput(ToolInput):
    complaint_type: Literal[
        "WRONG_QUANTITY", "WRONG_SKU", "DAMAGED", "LATE_DELIVERY", "PRICING", "OTHER"
    ]
    description: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    related_sku_id: SkuIdInput | None = None


class EscalateInput(ToolInput):
    reason: Literal[
        "HUMAN_REQUESTED", "DISCOUNT_REQUEST", "COMPLAINT", "UNSUPPORTED_QUERY", "OTHER"
    ]
    notes: Utterance


class MarketInsightInput(ToolInput):
    insight_type: Literal[
        "COMPETITOR_PROMOTION", "STOCKED_UP", "PRICE_FEEDBACK", "DEMAND_SIGNAL", "OTHER"
    ]
    description: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    competitor_brand: Annotated[str, StringConstraints(max_length=80)] | None = None


class EndCallInput(ToolInput):
    outcome: Literal[
        "ORDER_PLACED",
        "NO_ORDER",
        "NOT_INTERESTED",
        "CALLBACK_SCHEDULED",
        "WRONG_PARTY",
        "DO_NOT_CALL",
        "ESCALATED",
    ]
    notes: Annotated[str, StringConstraints(max_length=500)] = ""


# ----------------------------------------------------------------------------- OMS order


class OmsRetailer(BaseModel):
    retailer_id: str
    retailer_name: str
    city: str
    state: str


class OmsLine(BaseModel):
    line_no: int = Field(ge=1)
    sku_id: str
    product_name: str
    pack_size: str
    selling_unit: str
    quantity_units: int = Field(ge=1)
    unit_billing_price_inr: int = Field(gt=0)
    line_value_inr: int = Field(gt=0)

    @model_validator(mode="after")
    def _value_is_qty_times_billing_price(self) -> OmsLine:
        if self.line_value_inr != self.quantity_units * self.unit_billing_price_inr:
            raise ValueError("line_value_inr must equal quantity_units * unit_billing_price_inr")
        return self


class OmsConfirmation(BaseModel):
    status: Literal["CONFIRMED"] = "CONFIRMED"
    summary_id: str
    confirmation_utterance: str
    read_back_turn_index: int
    confirmation_turn_index: int
    confirmed_at: str


class OmsOrder(BaseModel):
    """Structured order for the distributor's order management system."""

    schema_version: Literal["1.0"] = "1.0"
    order_id: str
    source: Literal["AI_TELECALLING_AGENT"] = "AI_TELECALLING_AGENT"
    call_id: str
    business_date: date
    retailer: OmsRetailer
    distributor_id: str
    currency: Literal["INR"] = "INR"
    pricing_basis: Literal["DISTRIBUTOR_BILLING_PRICE"] = "DISTRIBUTOR_BILLING_PRICE"
    lines: list[OmsLine] = Field(min_length=1)
    total_units: int
    order_value_inr: int
    confirmation: OmsConfirmation
    call_metadata: dict[str, Any]

    @model_validator(mode="after")
    def _totals_match_lines(self) -> OmsOrder:
        if self.total_units != sum(line.quantity_units for line in self.lines):
            raise ValueError("total_units must equal the sum of line quantities")
        if self.order_value_inr != sum(line.line_value_inr for line in self.lines):
            raise ValueError("order_value_inr must equal the sum of line values")
        if len({line.sku_id for line in self.lines}) != len(self.lines):
            raise ValueError("each SKU may appear on only one line")
        return self


# ----------------------------------------------------------------------------- context


@dataclass
class ToolContext:
    repo: Repository
    session: CallSession

    @cached_property
    def private(self) -> PrivateDataAccess:
        return PrivateDataAccess(self.repo, self.session)

    @cached_property
    def products(self) -> dict[str, ProductRow]:
        return self.repo.products_by_sku()
