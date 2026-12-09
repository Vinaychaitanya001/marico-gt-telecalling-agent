"""Eligibility: hard gates (DNC, calling window), due rule, ranking, call refusal."""

from __future__ import annotations

from datetime import datetime, time

import pytest

from helpers import DNC_IDS
from marico_agent.calls import start_call
from marico_agent.db.repository import Repository
from marico_agent.domain.errors import DoNotCallError, OutsideCallingWindowError
from marico_agent.engine.eligibility import build_call_queue, evaluate_all, evaluate_retailer
from marico_agent.engine.replenishment import is_due

WINDOW_TIMES = ["10:30", "12:30", "15:30", "17:30"]  # one inside each of the 4 windows


@pytest.mark.parametrize("retailer_id", DNC_IDS)
def test_do_not_call_is_never_eligible(repo: Repository, retailer_id: str) -> None:
    for moment in WINDOW_TIMES:
        decision = evaluate_retailer(repo, retailer_id, moment)
        assert not decision.eligible and not decision.hard_gates_passed
        assert "DO_NOT_CALL" in decision.reasons


@pytest.mark.parametrize(
    ("moment", "inside"),
    [("14:59", False), ("15:00", True), ("16:59", True), ("17:00", False)],
)
def test_calling_window_is_start_inclusive_end_exclusive(
    repo: Repository, moment: str, inside: bool
) -> None:
    decision = evaluate_retailer(repo, "R003", moment)  # window 15:00-17:00
    assert decision.within_calling_window is inside
    assert ("OUTSIDE_CALLING_WINDOW" in decision.reasons) is not inside


def test_simulated_time_accepts_str_time_and_datetime(repo: Repository) -> None:
    for moment in ("16:00", time(16, 0), datetime(2026, 11, 20, 16, 0)):
        assert evaluate_retailer(repo, "R003", moment).simulated_time == "16:00"


def test_due_threshold_is_80_percent_of_frequency() -> None:
    assert is_due(8, 10) and not is_due(7, 10)
    assert is_due(4, 5)  # exactly 0.8 * 5


def test_due_needs_an_in_stock_sku(repo: Repository) -> None:
    decision = evaluate_retailer(repo, "R003", "16:00")
    assert decision.eligible and decision.top_urgency_sku_id == "P009"
    for sku in decision.due_sku_ids:  # make every due SKU unavailable
        repo.conn.execute(
            "UPDATE distributor_inventory SET available_stock_units = 0, "
            "stock_status = 'Out of stock' WHERE distributor_id = 'D001' AND sku_id = ?",
            (sku,),
        )
    decision = evaluate_retailer(repo, "R003", "16:00")
    assert not decision.due and not decision.eligible
    assert decision.reasons == ["NOT_DUE"]
    assert decision.top_urgency_sku_id == "P004"  # the only in-stock SKU left (urgency 0.583)


def test_ranking_ignores_out_of_stock_skus(repo: Repository) -> None:
    for decision in evaluate_all(repo, "16:00"):
        sku = decision.top_urgency_sku_id
        distributor = repo.get_retailer(decision.retailer_id).distributor_id
        assert sku is not None
        assert repo.get_stock(distributor, sku).available_stock_units > 0


def test_every_non_dnc_retailer_is_due_under_the_agreed_rule(repo: Repository) -> None:
    decisions = evaluate_all(repo, "16:00")
    non_dnc = [d for d in decisions if not d.do_not_call]
    assert len(non_dnc) == 97 and all(d.due for d in non_dnc)


def test_queues_partition_retailers_by_window(repo: Repository) -> None:
    queues = {moment: build_call_queue(repo, moment) for moment in WINDOW_TIMES}
    ids = [d.retailer_id for q in queues.values() for d in q]
    assert len(ids) == len(set(ids)) == 97
    assert not set(ids) & set(DNC_IDS)
    assert {m: len(q) for m, q in queues.items()} == {
        "10:30": 12, "12:30": 28, "15:30": 18, "17:30": 39,
    }  # fmt: skip


def test_queue_is_ranked_by_highest_urgency(repo: Repository) -> None:
    queue = build_call_queue(repo, "17:30")
    scores = [d.top_urgency_score for d in queue]
    assert scores == sorted(scores, reverse=True)
    assert queue[0].retailer_id == "R011" and queue[0].top_urgency_score == 8.0


def test_start_call_refuses_do_not_call(repo: Repository) -> None:
    with pytest.raises(DoNotCallError):
        start_call(repo, "R001", simulated_time="16:00")
    refused = repo.conn.execute(
        "SELECT error_code FROM audit_log WHERE event_type = 'CALL_REFUSED'"
    ).fetchall()
    assert [r[0] for r in refused] == ["DO_NOT_CALL"]
    assert repo.count("call_sessions") == 0


def test_start_call_refuses_outside_window(repo: Repository) -> None:
    with pytest.raises(OutsideCallingWindowError):
        start_call(repo, "R003", simulated_time="11:00")
    session = start_call(repo, "R003", simulated_time="16:00")
    assert session.retailer_id == "R003" and session.distributor_id == "D001"
