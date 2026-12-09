"""In-stock alternatives for an unavailable SKU (CS03), at the same distributor."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from marico_agent.config import MAX_ALTERNATIVES
from marico_agent.domain.models import InventoryRow, ProductRow

Relation = Literal["SAME_PRODUCT_OTHER_PACK", "SAME_BRAND_AND_CATEGORY", "SAME_CATEGORY"]


class Alternative(BaseModel):
    sku_id: str
    product_name: str
    pack_size: str
    relation: Relation
    unit_billing_price_inr: int
    available_stock_units: int
    stock_status: str
    previously_purchased: bool


def _relation(original: ProductRow, candidate: ProductRow) -> Relation | None:
    if candidate.product_name == original.product_name:
        return "SAME_PRODUCT_OTHER_PACK"
    if candidate.brand == original.brand and candidate.category == original.category:
        return "SAME_BRAND_AND_CATEGORY"
    if candidate.category == original.category:
        return "SAME_CATEGORY"
    return None


_RANK: dict[Relation, int] = {
    "SAME_PRODUCT_OTHER_PACK": 0,
    "SAME_BRAND_AND_CATEGORY": 1,
    "SAME_CATEGORY": 2,
}


def find_alternatives(
    sku_id: str,
    products: dict[str, ProductRow],
    stock: dict[str, InventoryRow],
    history_skus: set[str],
    limit: int = MAX_ALTERNATIVES,
) -> list[Alternative]:
    """Closest relation first, then SKUs the retailer already buys, then SKU id."""
    original = products[sku_id]
    ranked: list[tuple[int, bool, str, Alternative]] = []
    for candidate in products.values():
        if candidate.sku_id == sku_id:
            continue
        relation = _relation(original, candidate)
        inventory = stock.get(candidate.sku_id)
        if relation is None or inventory is None or inventory.available_stock_units <= 0:
            continue
        bought = candidate.sku_id in history_skus
        ranked.append(
            (
                _RANK[relation],
                not bought,
                candidate.sku_id,
                Alternative(
                    sku_id=candidate.sku_id,
                    product_name=candidate.product_name,
                    pack_size=candidate.pack_size,
                    relation=relation,
                    unit_billing_price_inr=candidate.distributor_billing_price_inr,
                    available_stock_units=inventory.available_stock_units,
                    stock_status=inventory.stock_status,
                    previously_purchased=bought,
                ),
            )
        )
    ranked.sort(key=lambda item: item[:3])
    return [item[3] for item in ranked[:limit]]
