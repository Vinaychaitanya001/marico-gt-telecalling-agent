"""Server-side cart. The only mutation is *set*, never *add*: 10 -> 15 gives 15, not 25.

Money is whole rupees (int); every price in the dataset is an integer.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field


class CartLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sku_id: str
    product_name: str
    pack_size: str
    selling_unit: str
    quantity_units: int = Field(ge=1)
    unit_billing_price_inr: int = Field(gt=0)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def line_value_inr(self) -> int:
        return self.quantity_units * self.unit_billing_price_inr


class Cart:
    def __init__(self) -> None:
        self._lines: dict[str, CartLine] = {}
        self.version = 0

    # --- mutation -------------------------------------------------------------------

    def set_line(self, line: CartLine) -> None:
        """Insert or overwrite the line for this SKU (keeps its original position)."""
        self._lines[line.sku_id] = line
        self.version += 1

    def remove_line(self, sku_id: str) -> bool:
        removed = self._lines.pop(sku_id, None) is not None
        if removed:
            self.version += 1
        return removed

    def clear(self) -> None:
        if self._lines:
            self._lines.clear()
            self.version += 1

    # --- queries ----------------------------------------------------------------------------

    @property
    def lines(self) -> list[CartLine]:
        return list(self._lines.values())

    def get(self, sku_id: str) -> CartLine | None:
        return self._lines.get(sku_id)

    @property
    def is_empty(self) -> bool:
        return not self._lines

    @property
    def total_units(self) -> int:
        return sum(line.quantity_units for line in self._lines.values())

    @property
    def total_value_inr(self) -> int:
        return sum(line.line_value_inr for line in self._lines.values())

    def content_id(self) -> str:
        """Deterministic ID of the cart's contents, used as the read-back `summary_id`.

        Any change to SKU, quantity or price changes the ID; line order does not.
        """
        canonical = sorted(
            (line.sku_id, line.quantity_units, line.unit_billing_price_inr)
            for line in self._lines.values()
        )
        digest = hashlib.sha256(json.dumps(canonical).encode("utf-8")).hexdigest()
        return f"SUM-{digest[:12].upper()}"

    def snapshot(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "currency": "INR",
            "pricing_basis": "DISTRIBUTOR_BILLING_PRICE",
            "lines": [line.model_dump() for line in self._lines.values()],
            "total_units": self.total_units,
            "total_value_inr": self.total_value_inr,
        }
