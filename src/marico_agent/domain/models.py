"""Validated, immutable row models for each workbook sheet.

Field names are the Excel column names lower-cased, which are also the SQLite column names.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from marico_agent.config import LOW_STOCK_MAX_UNITS

RetailerId = Annotated[str, StringConstraints(pattern=r"^R\d{3}$")]
SkuId = Annotated[str, StringConstraints(pattern=r"^P\d{3}$")]
DistributorId = Annotated[str, StringConstraints(pattern=r"^D\d{3}$")]
NonEmpty = Annotated[str, StringConstraints(min_length=1)]

YesNo = Literal["Yes", "No"]
StockStatus = Literal["Available", "Low stock", "Out of stock"]


def stock_status_for(units: int) -> StockStatus:
    """The status band implied by a unit count (mirrors the schema CHECK constraint)."""
    if units <= 0:
        return "Out of stock"
    if units <= LOW_STOCK_MAX_UNITS:
        return "Low stock"
    return "Available"


class _Row(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class RetailerRow(_Row):
    retailer_id: RetailerId
    retailer_name: NonEmpty
    city: NonEmpty
    state: NonEmpty
    preferred_language: NonEmpty
    outlet_type: NonEmpty
    retailer_segment: NonEmpty
    distributor_id: DistributorId
    synthetic_contact_id: NonEmpty
    estimated_monthly_sales_inr: int = Field(ge=0)


class ProductRow(_Row):
    sku_id: SkuId
    brand: NonEmpty
    product_name: NonEmpty
    pack_size: NonEmpty
    category: NonEmpty
    mrp_inr: int = Field(gt=0)
    distributor_billing_price_inr: int = Field(gt=0)
    selling_unit: NonEmpty
    moq_units: int = Field(ge=1)

    @model_validator(mode="after")
    def _billing_not_above_mrp(self) -> ProductRow:
        if self.distributor_billing_price_inr > self.mrp_inr:
            raise ValueError("Distributor_Billing_Price_INR exceeds MRP_INR")
        return self

    @property
    def display_name(self) -> str:
        return f"{self.product_name} {self.pack_size}"


class PurchaseRow(_Row):
    transaction_id: Annotated[str, StringConstraints(pattern=r"^T\d{5}$")]
    retailer_id: RetailerId
    sku_id: SkuId
    order_date: date
    last_order_quantity_units: int = Field(ge=0)
    previous_order_quantity_units: int = Field(ge=0)
    average_monthly_quantity_units: int = Field(ge=0)
    days_since_last_order: int = Field(ge=0)


class InventoryRow(_Row):
    distributor_id: DistributorId
    sku_id: SkuId
    available_stock_units: int = Field(ge=0)
    stock_status: StockStatus
    last_updated: date

    @model_validator(mode="after")
    def _status_matches_units(self) -> InventoryRow:
        expected = stock_status_for(self.available_stock_units)
        if self.stock_status != expected:
            raise ValueError(
                f"Stock_Status {self.stock_status!r} does not match "
                f"{self.available_stock_units} units (expected {expected!r})"
            )
        return self


class CallingWindow(BaseModel):
    model_config = ConfigDict(frozen=True)

    start: time
    end: time

    @classmethod
    def parse(cls, text: str) -> CallingWindow:
        start_text, sep, end_text = text.strip().partition("-")
        if not sep:
            raise ValueError(f"calling window must look like HH:MM-HH:MM, got {text!r}")
        return cls(
            start=time.fromisoformat(start_text.strip()), end=time.fromisoformat(end_text.strip())
        )

    def contains(self, moment: time) -> bool:
        """Start-inclusive, end-exclusive, so back-to-back windows never overlap."""
        if self.start < self.end:
            return self.start <= moment < self.end
        return moment >= self.start or moment < self.end  # window wraps past midnight

    def __str__(self) -> str:
        return f"{self.start:%H:%M}-{self.end:%H:%M}"


class PreferenceRow(_Row):
    retailer_id: RetailerId
    preferred_calling_window: Annotated[
        str, StringConstraints(pattern=r"^\d{2}:\d{2}-\d{2}:\d{2}$")
    ]
    preferred_language: NonEmpty
    preferred_brands: NonEmpty
    purchase_frequency_days: int = Field(gt=0)
    typical_order_value_inr: int = Field(ge=0)
    cross_sell_opportunity: NonEmpty
    do_not_call_flag: YesNo

    @model_validator(mode="after")
    def _window_parses(self) -> PreferenceRow:
        CallingWindow.parse(self.preferred_calling_window)
        return self

    @property
    def calling_window(self) -> CallingWindow:
        return CallingWindow.parse(self.preferred_calling_window)

    @property
    def brands(self) -> list[str]:
        return [b.strip() for b in self.preferred_brands.split(",") if b.strip()]

    @property
    def is_do_not_call(self) -> bool:
        return self.do_not_call_flag == "Yes"


class ScenarioRow(_Row):
    scenario_id: Annotated[str, StringConstraints(pattern=r"^CS\d{2}$")]
    scenario_name: NonEmpty
    retailer_statement_or_setup: NonEmpty
    expected_agent_behaviour: NonEmpty
    pass_criteria: NonEmpty


def coerce_time(value: time | datetime | str) -> time:
    """Accept a `time`, a `datetime` or an 'HH:MM' string for simulated call times."""
    if isinstance(value, datetime):
        return value.time().replace(second=0, microsecond=0)
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    if isinstance(value, str):
        return time.fromisoformat(value.strip()).replace(second=0, microsecond=0)
    raise TypeError(f"simulated_time must be time, datetime or 'HH:MM', got {type(value)!r}")
