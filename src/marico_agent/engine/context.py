"""Everything the engine needs about one retailer, loaded once."""

from __future__ import annotations

from dataclasses import dataclass

from marico_agent.db.repository import Repository
from marico_agent.domain.models import (
    InventoryRow,
    PreferenceRow,
    ProductRow,
    PurchaseRow,
    RetailerRow,
)


@dataclass(frozen=True)
class RetailerContext:
    retailer: RetailerRow
    preferences: PreferenceRow
    history: list[PurchaseRow]
    stock: dict[str, InventoryRow]  # the retailer's mapped distributor only
    products: dict[str, ProductRow]

    @property
    def history_by_sku(self) -> dict[str, PurchaseRow]:
        return {row.sku_id: row for row in self.history}

    @property
    def history_skus(self) -> set[str]:
        return {row.sku_id for row in self.history}

    def available_units(self, sku_id: str) -> int:
        row = self.stock.get(sku_id)
        return row.available_stock_units if row else 0


def load_context(
    repo: Repository,
    retailer_id: str,
    *,
    products: dict[str, ProductRow] | None = None,
) -> RetailerContext:
    retailer = repo.get_retailer(retailer_id)
    return RetailerContext(
        retailer=retailer,
        preferences=repo.get_preferences(retailer_id),
        history=repo.get_history(retailer_id),
        stock=repo.stock_for_distributor(retailer.distributor_id),
        products=products if products is not None else repo.products_by_sku(),
    )
