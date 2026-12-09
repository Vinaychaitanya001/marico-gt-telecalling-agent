"""Pre-call brief. Built server-side before dialling and held in the call session.

Before identity is verified the LLM may only see `pre_verification_view()`: store name,
city and language. The full brief is released by the `get_retailer_brief` tool once VERIFIED.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

from pydantic import BaseModel

from marico_agent.config import (
    AS_OF_DATE,
    LANGUAGE_CODES,
    TTS_FALLBACK_LANGUAGE,
    TTS_SUPPORTED_LANGUAGES,
)
from marico_agent.db.repository import Repository
from marico_agent.engine.context import load_context
from marico_agent.engine.cross_sell import CrossSellDecision, recommend_cross_sell
from marico_agent.engine.eligibility import CallDecision, decide
from marico_agent.engine.replenishment import ReplenishmentItem, rank_replenishment

FOCUS_SKU_LIMIT = 3


class LanguagePlan(BaseModel):
    preferred_language: str
    stt_language_code: str
    tts_language: str
    tts_language_code: str
    tts_fallback_applied: bool


def plan_language(preferred_language: str) -> LanguagePlan:
    """STT listens in the preferred language; TTS falls back to Hindi where unsupported."""
    supported = preferred_language in TTS_SUPPORTED_LANGUAGES
    tts_language = preferred_language if supported else TTS_FALLBACK_LANGUAGE
    return LanguagePlan(
        preferred_language=preferred_language,
        stt_language_code=LANGUAGE_CODES.get(preferred_language, "unknown"),
        tts_language=tts_language,
        tts_language_code=LANGUAGE_CODES[tts_language],
        tts_fallback_applied=not supported,
    )


class RetailerSnapshot(BaseModel):
    retailer_id: str
    retailer_name: str
    city: str
    state: str
    outlet_type: str
    retailer_segment: str
    distributor_id: str
    estimated_monthly_sales_inr: int


class PreferenceSnapshot(BaseModel):
    calling_window: str
    preferred_brands: list[str]
    purchase_frequency_days: int
    typical_order_value_inr: int
    cross_sell_label: str
    do_not_call: bool


class SuggestedBasket(BaseModel):
    """Every due, orderable SKU at its suggested quantity: a sizing guide, not an order."""

    sku_ids: list[str]
    total_units: int
    value_inr: int
    typical_order_value_inr: int


class RetailerBrief(BaseModel):
    brief_version: str = "1.0"
    as_of_date: date
    simulated_time: str | None
    retailer: RetailerSnapshot
    language: LanguagePlan
    call_decision: CallDecision | None
    preferences: PreferenceSnapshot
    focus_sku_ids: list[str]
    replenishment: list[ReplenishmentItem]
    cross_sell: CrossSellDecision
    suggested_basket: SuggestedBasket

    def pre_verification_view(self) -> dict[str, Any]:
        """The only part of the brief the LLM may see before the caller confirms identity."""
        name, city = self.retailer.retailer_name, self.retailer.city
        return {
            "store_name": name,
            "city": city,
            "language": self.language.model_dump(),
            "opening_line_hint": (
                f"Namaste! This is the Marico order assistant calling {name} in {city}. "
                f"Am I speaking with {name}?"
            ),
        }


def generate_brief(
    repo: Repository,
    retailer_id: str,
    *,
    simulated_time: time | datetime | str | None = None,
    as_of_date: date = AS_OF_DATE,
) -> RetailerBrief:
    ctx = load_context(repo, retailer_id)
    retailer, prefs = ctx.retailer, ctx.preferences
    replenishment = rank_replenishment(ctx)
    due_orderable = [i for i in replenishment if i.is_due and i.orderable]
    decision = decide(ctx, simulated_time) if simulated_time is not None else None

    return RetailerBrief(
        as_of_date=as_of_date,
        simulated_time=decision.simulated_time if decision else None,
        retailer=RetailerSnapshot(
            retailer_id=retailer.retailer_id,
            retailer_name=retailer.retailer_name,
            city=retailer.city,
            state=retailer.state,
            outlet_type=retailer.outlet_type,
            retailer_segment=retailer.retailer_segment,
            distributor_id=retailer.distributor_id,
            estimated_monthly_sales_inr=retailer.estimated_monthly_sales_inr,
        ),
        language=plan_language(retailer.preferred_language),
        call_decision=decision,
        preferences=PreferenceSnapshot(
            calling_window=prefs.preferred_calling_window,
            preferred_brands=prefs.brands,
            purchase_frequency_days=prefs.purchase_frequency_days,
            typical_order_value_inr=prefs.typical_order_value_inr,
            cross_sell_label=prefs.cross_sell_opportunity,
            do_not_call=prefs.is_do_not_call,
        ),
        focus_sku_ids=[i.sku_id for i in due_orderable[:FOCUS_SKU_LIMIT]],
        replenishment=replenishment,
        cross_sell=recommend_cross_sell(ctx, replenishment),
        suggested_basket=SuggestedBasket(
            sku_ids=[i.sku_id for i in due_orderable],
            total_units=sum(i.suggested_quantity_units or 0 for i in due_orderable),
            value_inr=sum(i.suggested_value_inr or 0 for i in due_orderable),
            typical_order_value_inr=prefs.typical_order_value_inr,
        ),
    )
