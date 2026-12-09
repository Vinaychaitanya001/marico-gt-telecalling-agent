"""Replenishment: suggested-quantity formula, MOQ floor, stock cap, ranking."""

from __future__ import annotations

from marico_agent.db.repository import Repository
from marico_agent.engine.brief import generate_brief
from marico_agent.engine.context import load_context
from marico_agent.engine.replenishment import (
    formula_quantity,
    rank_replenishment,
    suggested_quantity,
)


def test_formula_rounds_half_up() -> None:
    assert formula_quantity(15, 5) == 3  # 2.5 -> 3 (Python's round() would give 2)
    assert formula_quantity(16, 12) == 6  # 6.4 -> 6
    assert formula_quantity(17, 12) == 7  # 6.8 -> 7


def test_suggestion_is_floored_at_moq() -> None:
    assert suggested_quantity(1, 5, 1, 50) == (0, 1, False)  # 0.17 -> 0 -> MOQ 1


def test_suggestion_is_capped_at_stock() -> None:
    assert suggested_quantity(30, 30, 1, 7) == (30, 7, True)


def test_out_of_stock_has_no_suggestion() -> None:
    assert suggested_quantity(10, 30, 1, 0) == (10, None, False)


def test_r003_items(repo: Repository) -> None:
    items = {i.sku_id: i for i in generate_brief(repo, "R003").replenishment}
    assert len(items) == 10
    oats = items["P009"]  # avg 16/month, every 12 days, 38 days since last order, 13 in stock
    assert oats.urgency_score == 3.167 and oats.is_due
    assert oats.last_order_quantity_units == 15
    assert (oats.formula_quantity_units, oats.suggested_quantity_units) == (6, 6)
    assert oats.unit_billing_price_inr == 152 and oats.suggested_value_inr == 912
    assert not items["P004"].is_due  # urgency 0.583 < 0.8


def test_ranking_orderable_first_then_urgency(repo: Repository) -> None:
    items = generate_brief(repo, "R003").replenishment
    keys = [(not i.orderable, -i.urgency_score) for i in items]
    assert keys == sorted(keys)
    assert [i.sku_id for i in items[:3]] == ["P009", "P010", "P006"]


def test_every_suggestion_respects_formula_moq_and_stock(repo: Repository) -> None:
    products = repo.products_by_sku()
    for retailer_id in repo.list_retailer_ids():
        ctx = load_context(repo, retailer_id, products=products)
        for item in rank_replenishment(ctx):
            moq = products[item.sku_id].moq_units
            if item.orderable:
                expected = min(max(item.formula_quantity_units, moq), item.available_stock_units)
                assert item.suggested_quantity_units == expected
                assert 1 <= item.suggested_quantity_units <= item.available_stock_units
                assert item.alternatives == []
            else:
                assert item.suggested_quantity_units is None and item.suggested_value_inr is None
                assert all(a.available_stock_units > 0 for a in item.alternatives)


def test_brief_focus_and_basket_use_due_orderable_items(repo: Repository) -> None:
    brief = generate_brief(repo, "R003", simulated_time="16:00")
    due = [i for i in brief.replenishment if i.is_due and i.orderable]
    assert brief.focus_sku_ids == [i.sku_id for i in due[:3]]
    assert brief.suggested_basket.value_inr == sum(i.suggested_value_inr or 0 for i in due)
    assert brief.suggested_basket.typical_order_value_inr == 4813
