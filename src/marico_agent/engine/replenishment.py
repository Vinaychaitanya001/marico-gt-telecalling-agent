"""Per-SKU replenishment urgency and suggested quantity.

urgency            = Days_Since_Last_Order / Purchase_Frequency_Days
due                = urgency >= DUE_THRESHOLD_RATIO (0.8)
formula quantity   = round_half_up(Average_Monthly_Quantity_Units * Purchase_Frequency_Days / 30)
suggested quantity = max(formula, MOQ_Units), capped at Available_Stock_Units
                     (None when the SKU is out of stock)

Rounding is half-up (2.5 -> 3), not Python's banker's rounding (round(2.5) == 2).
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel

from marico_agent.config import DAYS_PER_MONTH, DUE_THRESHOLD_RATIO
from marico_agent.engine.alternatives import Alternative, find_alternatives
from marico_agent.engine.context import RetailerContext


class ReplenishmentItem(BaseModel):
    sku_id: str
    brand: str
    product_name: str
    pack_size: str
    selling_unit: str
    days_since_last_order: int
    purchase_frequency_days: int
    urgency_score: float
    is_due: bool
    last_order_quantity_units: int
    previous_order_quantity_units: int
    average_monthly_quantity_units: int
    formula_quantity_units: int
    suggested_quantity_units: int | None
    capped_by_stock: bool
    available_stock_units: int
    stock_status: str
    orderable: bool
    unit_billing_price_inr: int
    suggested_value_inr: int | None
    alternatives: list[Alternative]


def urgency_score(days_since_last_order: int, purchase_frequency_days: int) -> float:
    return days_since_last_order / purchase_frequency_days


def is_due(days_since_last_order: int, purchase_frequency_days: int) -> bool:
    # Compare without floating-point division: days >= 0.8 * freq.
    threshold = Decimal(str(DUE_THRESHOLD_RATIO)) * purchase_frequency_days
    return Decimal(days_since_last_order) >= threshold


def formula_quantity(average_monthly_units: int, purchase_frequency_days: int) -> int:
    raw = Decimal(average_monthly_units) * purchase_frequency_days / DAYS_PER_MONTH
    return int(raw.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def suggested_quantity(
    average_monthly_units: int,
    purchase_frequency_days: int,
    moq_units: int,
    available_units: int,
) -> tuple[int, int | None, bool]:
    """Returns (formula quantity, suggested quantity or None, whether stock capped it)."""
    formula = formula_quantity(average_monthly_units, purchase_frequency_days)
    if available_units <= 0:
        return formula, None, False
    floored = max(formula, moq_units)
    return formula, min(floored, available_units), floored > available_units


def rank_replenishment(ctx: RetailerContext) -> list[ReplenishmentItem]:
    """All of the retailer's historical SKUs: orderable first, then most urgent, then value."""
    frequency = ctx.preferences.purchase_frequency_days
    history_skus = ctx.history_skus
    items: list[ReplenishmentItem] = []
    for row in ctx.history:
        product = ctx.products[row.sku_id]
        inventory = ctx.stock[row.sku_id]
        available = inventory.available_stock_units
        formula, suggested, capped = suggested_quantity(
            row.average_monthly_quantity_units, frequency, product.moq_units, available
        )
        orderable = available > 0
        items.append(
            ReplenishmentItem(
                sku_id=row.sku_id,
                brand=product.brand,
                product_name=product.product_name,
                pack_size=product.pack_size,
                selling_unit=product.selling_unit,
                days_since_last_order=row.days_since_last_order,
                purchase_frequency_days=frequency,
                urgency_score=round(urgency_score(row.days_since_last_order, frequency), 3),
                is_due=is_due(row.days_since_last_order, frequency),
                last_order_quantity_units=row.last_order_quantity_units,
                previous_order_quantity_units=row.previous_order_quantity_units,
                average_monthly_quantity_units=row.average_monthly_quantity_units,
                formula_quantity_units=formula,
                suggested_quantity_units=suggested,
                capped_by_stock=capped,
                available_stock_units=available,
                stock_status=inventory.stock_status,
                orderable=orderable,
                unit_billing_price_inr=product.distributor_billing_price_inr,
                suggested_value_inr=(
                    suggested * product.distributor_billing_price_inr if suggested else None
                ),
                alternatives=(
                    []
                    if orderable
                    else find_alternatives(row.sku_id, ctx.products, ctx.stock, history_skus)
                ),
            )
        )
    items.sort(
        key=lambda i: (not i.orderable, -i.urgency_score, -(i.suggested_value_inr or 0), i.sku_id)
    )
    return items
