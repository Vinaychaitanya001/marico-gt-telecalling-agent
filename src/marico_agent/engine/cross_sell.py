"""At most one cross-sell per call. Cross_Sell_Opportunity is a hint, checked against data.

Label checks (the audit found these labels unreliable):
  REPLENISH  "Saffola Gold replenishment"          consistent if the retailer buys Saffola Gold
  TRADE_UP   "Parachute 200 ml to 500 ml trade-up" consistent if the retailer buys the 200 ml
  CROSS_SELL "Saffola Oats cross-sell",
             "Livon / Set Wet personal care ..."   consistent if a family SKU is not yet bought
  NONE       "No clear opportunity"                no recommendation

If the label is inconsistent or its candidate is out of stock, fall back to an in-stock SKU
of a Preferred_Brand the retailer has not bought yet. Never recommends an out-of-stock SKU.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from marico_agent.domain.models import ProductRow
from marico_agent.engine.context import RetailerContext
from marico_agent.engine.replenishment import ReplenishmentItem


class LabelKind(StrEnum):
    REPLENISH = "REPLENISH"
    TRADE_UP = "TRADE_UP"
    CROSS_SELL = "CROSS_SELL"
    NONE = "NONE"


@dataclass(frozen=True)
class LabelRule:
    kind: LabelKind
    family: Callable[[ProductRow], bool]
    trade_up_from: Callable[[ProductRow], bool] | None = None


def _is(name: str, pack: str | None = None) -> Callable[[ProductRow], bool]:
    return lambda p: p.product_name == name and (pack is None or p.pack_size == pack)


LABEL_RULES: dict[str, LabelRule] = {
    "Saffola Gold replenishment": LabelRule(LabelKind.REPLENISH, _is("Saffola Gold")),
    "Parachute 200 ml to 500 ml trade-up": LabelRule(
        LabelKind.TRADE_UP,
        family=_is("Parachute Coconut Oil", "500 ml"),
        trade_up_from=_is("Parachute Coconut Oil", "200 ml"),
    ),
    "Saffola Oats cross-sell": LabelRule(
        LabelKind.CROSS_SELL, lambda p: p.brand == "Saffola" and "Oats" in p.product_name
    ),
    "Livon / Set Wet personal care cross-sell": LabelRule(
        LabelKind.CROSS_SELL, lambda p: p.brand in {"Livon", "Set Wet"}
    ),
    "No clear opportunity": LabelRule(LabelKind.NONE, lambda _p: False),
}

LabelStatus = Literal["CONSISTENT", "INCONSISTENT", "NO_OPPORTUNITY", "UNKNOWN_LABEL"]


class LabelAssessment(BaseModel):
    label: str
    kind: str
    status: LabelStatus
    already_buys_family: bool
    reason: str


class CrossSellRecommendation(BaseModel):
    sku_id: str
    brand: str
    product_name: str
    pack_size: str
    kind: str
    source: Literal["LABEL", "FALLBACK_PREFERRED_BRAND"]
    rationale: str
    previously_purchased: bool
    last_order_quantity_units: int | None
    suggested_quantity_units: int | None  # None for a SKU new to the retailer: ask, never infer
    available_stock_units: int
    unit_billing_price_inr: int


class CrossSellDecision(BaseModel):
    label: str
    label_assessment: LabelAssessment
    recommendation: CrossSellRecommendation | None
    note: str


def assess_label(
    label: str, history_skus: set[str], products: dict[str, ProductRow]
) -> LabelAssessment:
    rule = LABEL_RULES.get(label)
    if rule is None:
        return LabelAssessment(
            label=label,
            kind="UNKNOWN",
            status="UNKNOWN_LABEL",
            already_buys_family=False,
            reason="Label not recognised.",
        )
    family = {sku for sku, p in products.items() if rule.family(p)}
    bought = family & history_skus
    if rule.kind is LabelKind.NONE:
        status: LabelStatus = "NO_OPPORTUNITY"
        reason = "Label says there is no clear opportunity."
    elif rule.kind is LabelKind.REPLENISH:
        status = "CONSISTENT" if bought else "INCONSISTENT"
        reason = (
            f"Buys {', '.join(sorted(bought))}."
            if bought
            else "Labelled replenishment, but no SKU of this product is in purchase history."
        )
    elif rule.kind is LabelKind.TRADE_UP:
        assert rule.trade_up_from is not None
        source = {sku for sku, p in products.items() if rule.trade_up_from(p)}
        status = "CONSISTENT" if source & history_skus else "INCONSISTENT"
        reason = (
            f"Buys {', '.join(sorted(source & history_skus))}; can trade up."
            if status == "CONSISTENT"
            else "Labelled trade-up, but the retailer does not buy the smaller pack."
        )
    else:
        new = family - history_skus
        status = "CONSISTENT" if new else "INCONSISTENT"
        reason = (
            f"Not yet bought: {', '.join(sorted(new))}."
            + (f" Already buys {', '.join(sorted(bought))}." if bought else "")
            if new
            else "Labelled cross-sell, but the retailer already buys every SKU in the family."
        )
    return LabelAssessment(
        label=label,
        kind=str(rule.kind),
        status=status,
        already_buys_family=bool(bought),
        reason=reason,
    )


def _recommend(
    ctx: RetailerContext,
    sku_id: str,
    kind: LabelKind,
    source: Literal["LABEL", "FALLBACK_PREFERRED_BRAND"],
    rationale: str,
    repl: dict[str, ReplenishmentItem],
) -> CrossSellRecommendation:
    product = ctx.products[sku_id]
    history = ctx.history_by_sku.get(sku_id)
    item = repl.get(sku_id)
    return CrossSellRecommendation(
        sku_id=sku_id,
        brand=product.brand,
        product_name=product.product_name,
        pack_size=product.pack_size,
        kind=str(kind),
        source=source,
        rationale=rationale,
        previously_purchased=history is not None,
        last_order_quantity_units=history.last_order_quantity_units if history else None,
        suggested_quantity_units=item.suggested_quantity_units if item else None,
        available_stock_units=ctx.available_units(sku_id),
        unit_billing_price_inr=product.distributor_billing_price_inr,
    )


def _from_label(
    ctx: RetailerContext, rule: LabelRule, repl: dict[str, ReplenishmentItem]
) -> CrossSellRecommendation | None:
    family = sorted(sku for sku, p in ctx.products.items() if rule.family(p))
    in_stock = [sku for sku in family if ctx.available_units(sku) > 0]
    history = ctx.history_by_sku
    brands = ctx.preferences.brands

    if rule.kind is LabelKind.REPLENISH:
        bought = [sku for sku in in_stock if sku in history]
        if not bought:
            return None
        sku = max(bought, key=lambda s: (repl[s].urgency_score, s))
        h = history[sku]
        rationale = (
            f"Buys {ctx.products[sku].display_name} regularly: last order "
            f"{h.last_order_quantity_units} units, {h.days_since_last_order} days ago."
        )
        return _recommend(ctx, sku, rule.kind, "LABEL", rationale, repl)

    if rule.kind is LabelKind.TRADE_UP:
        if not in_stock:
            return None
        sku = in_stock[0]
        return _recommend(
            ctx, sku, rule.kind, "LABEL",
            f"Buys the smaller pack; suggest {ctx.products[sku].display_name}.", repl,
        )  # fmt: skip

    new = [sku for sku in in_stock if sku not in history]
    if not new:
        return None

    def preference(sku: str) -> tuple[int, str]:
        brand = ctx.products[sku].brand
        return (brands.index(brand) if brand in brands else len(brands), sku)

    sku = min(new, key=preference)
    return _recommend(
        ctx, sku, rule.kind, "LABEL",
        f"Not yet stocked by this retailer: {ctx.products[sku].display_name}.", repl,
    )  # fmt: skip


def _fallback(
    ctx: RetailerContext, repl: dict[str, ReplenishmentItem]
) -> CrossSellRecommendation | None:
    history = ctx.history_skus
    for brand in ctx.preferences.brands:
        candidates = sorted(
            sku
            for sku, p in ctx.products.items()
            if p.brand == brand and sku not in history and ctx.available_units(sku) > 0
        )
        if candidates:
            sku = candidates[0]
            return _recommend(
                ctx, sku, LabelKind.CROSS_SELL, "FALLBACK_PREFERRED_BRAND",
                f"{brand} is a preferred brand; {ctx.products[sku].display_name} is not yet "
                "stocked by this retailer.",
                repl,
            )  # fmt: skip
    return None


def recommend_cross_sell(
    ctx: RetailerContext, replenishment: list[ReplenishmentItem]
) -> CrossSellDecision:
    label = ctx.preferences.cross_sell_opportunity
    assessment = assess_label(label, ctx.history_skus, ctx.products)
    repl = {item.sku_id: item for item in replenishment}

    if assessment.status == "NO_OPPORTUNITY":
        return CrossSellDecision(
            label=label,
            label_assessment=assessment,
            recommendation=None,
            note="No cross-sell: the retailer's label says there is no clear opportunity.",
        )

    recommendation = None
    if assessment.status == "CONSISTENT":
        recommendation = _from_label(ctx, LABEL_RULES[label], repl)
        if recommendation:
            note = "From the label, checked against purchase history and stock."
        else:
            note = "Label candidate is out of stock; "
    else:
        note = f"Label {assessment.status.lower().replace('_', ' ')}; "

    if recommendation is None:
        recommendation = _fallback(ctx, repl)
        note += (
            "fell back to a preferred brand the retailer does not stock yet."
            if recommendation
            else "no in-stock fallback found, so no cross-sell."
        )
    return CrossSellDecision(
        label=label, label_assessment=assessment, recommendation=recommendation, note=note
    )
