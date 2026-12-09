"""Cross-sell: at most one, never out of stock, labels checked against history."""

from __future__ import annotations

from marico_agent.db.repository import Repository
from marico_agent.engine.brief import generate_brief
from marico_agent.engine.context import load_context
from marico_agent.engine.cross_sell import assess_label


def _decisions(repo: Repository):
    for retailer_id in repo.list_retailer_ids():
        yield retailer_id, generate_brief(repo, retailer_id).cross_sell


def test_recommendation_is_single_and_in_stock(repo: Repository) -> None:
    for retailer_id, decision in _decisions(repo):
        rec = decision.recommendation
        if rec is not None:
            distributor = repo.get_retailer(retailer_id).distributor_id
            assert repo.get_stock(distributor, rec.sku_id).available_stock_units > 0
            assert rec.available_stock_units > 0


def test_no_clear_opportunity_means_no_recommendation(repo: Repository) -> None:
    seen = 0
    for _, decision in _decisions(repo):
        if decision.label == "No clear opportunity":
            seen += 1
            assert decision.recommendation is None
            assert decision.label_assessment.status == "NO_OPPORTUNITY"
    assert seen == 23


def test_consistent_saffola_gold_label_recommends_a_sku_they_buy(repo: Repository) -> None:
    for retailer_id, decision in _decisions(repo):
        rec = decision.recommendation
        if decision.label == "Saffola Gold replenishment" and rec and rec.source == "LABEL":
            assert rec.sku_id in {"P006", "P007"} and rec.previously_purchased
            assert rec.kind == "REPLENISH" and rec.suggested_quantity_units is not None
            assert decision.label_assessment.status == "CONSISTENT", retailer_id


def test_inconsistent_label_falls_back_to_unbought_preferred_brand(repo: Repository) -> None:
    decision = generate_brief(repo, "R018").cross_sell  # Saffola Gold label, never bought it
    assert decision.label_assessment.status == "INCONSISTENT"
    rec = decision.recommendation
    assert rec is not None and rec.source == "FALLBACK_PREFERRED_BRAND"
    assert rec.sku_id == "P006" and not rec.previously_purchased
    assert rec.brand in repo.get_preferences("R018").brands


def test_new_sku_gets_no_inferred_quantity(repo: Repository) -> None:
    rec = generate_brief(repo, "R003").cross_sell.recommendation  # Livon / Set Wet label
    assert rec is not None and rec.sku_id == "P013" and rec.kind == "CROSS_SELL"
    assert rec.suggested_quantity_units is None and rec.last_order_quantity_units is None


def test_trade_up_recommends_500ml_only_when_200ml_is_bought(repo: Repository) -> None:
    products = repo.products_by_sku()
    for retailer_id in repo.list_retailer_ids():
        ctx = load_context(repo, retailer_id, products=products)
        if ctx.preferences.cross_sell_opportunity != "Parachute 200 ml to 500 ml trade-up":
            continue
        decision = generate_brief(repo, retailer_id).cross_sell
        rec = decision.recommendation
        if "P002" in ctx.history_skus and ctx.available_units("P001") > 0:
            assert rec is not None and rec.sku_id == "P001" and rec.kind == "TRADE_UP"
        elif rec is not None:
            assert rec.source == "FALLBACK_PREFERRED_BRAND"


def test_assess_label_unit_cases(repo: Repository) -> None:
    products = repo.products_by_sku()
    gold = "Saffola Gold replenishment"
    assert assess_label(gold, {"P007"}, products).status == "CONSISTENT"
    assert assess_label(gold, {"P001"}, products).status == "INCONSISTENT"
    oats = "Saffola Oats cross-sell"
    assert assess_label(oats, {"P009"}, products).status == "CONSISTENT"  # P010, P011 new
    assert assess_label(oats, {"P009", "P010", "P011"}, products).status == "INCONSISTENT"
    assert assess_label("Something else", set(), products).status == "UNKNOWN_LABEL"
