import random

import pytest

from app.analytics import anomaly, forecasting as fc
from app.analytics.inventory_planning import plan_item, z_for_service_level

INTERMITTENT = [0, 0, 12, 0, 0, 0, 9, 0, 0, 15, 0, 0, 0, 0, 11, 0, 0, 0, 8, 0, 0, 14, 0, 0, 0, 10, 0, 0, 0, 0, 13, 0]


def test_classification_quadrants():
    random.seed(3)
    assert fc.classify_demand([50 + random.randint(-3, 3) for _ in range(30)])["pattern"] == "smooth"
    assert fc.classify_demand(INTERMITTENT)["pattern"] == "intermittent"
    assert fc.classify_demand([0, 0, 1, 0, 0, 0, 40, 0, 0, 0, 2, 0, 0, 0, 90])["pattern"] == "lumpy"
    assert fc.classify_demand([0] * 10)["pattern"] == "no_demand"


def test_point_methods():
    assert fc.naive([1, 2, 9]) == 9
    assert fc.moving_average([1, 2, 3, 4], 2) == 3.5
    assert fc.ses([10, 10, 10], 0.3) == 10
    assert fc.croston([0, 0, 0], 0.1) == 0.0
    assert fc.croston([5, 0, 5, 0, 5, 0], 0.1) == pytest.approx(2.5, rel=0.05)
    assert fc.croston([5, 0, 5, 0, 5, 0], 0.1, sba=True) < fc.croston([5, 0, 5, 0, 5, 0], 0.1)


def test_accuracy_metrics_handle_zeros():
    m = fc.accuracy_metrics([0, 10, 0, 20], [1, 8, 0, 25])
    assert m["mae"] == pytest.approx((1 + 2 + 0 + 5) / 4)
    assert m["mape"] == pytest.approx(100 * (0.2 + 0.25) / 2)      # zero-actual periods excluded
    assert m["wape"] == pytest.approx(100 * 8 / 30, abs=0.01)
    assert fc.accuracy_metrics([], [])["mae"] is None


def test_forecast_series_prefers_intermittent_methods_on_lumpy_parts_demand():
    res = fc.forecast_series(INTERMITTENT * 2)
    assert res["reliable"] and res["method"] in {"croston", "sba", "ma8", "ses_0.2"}
    assert 1.5 < res["forecast"] < 6
    assert set(res["backtest"]) == set(fc.METHODS)


def test_short_history_falls_back_and_says_so():
    res = fc.forecast_series([3, 4, 5])
    assert res["method"] == "mean_fallback" and res["reliable"] is False and res["note"]


def test_service_level_z():
    assert z_for_service_level(0.95) == pytest.approx(1.645, abs=0.01)


def _plan(**kw):
    base = dict(on_hand=100, on_order=0, committed=0, lead_time_days=14, cover_days=30, service_level=0.95)
    base.update(kw)
    return plan_item("A", {"forecast": 14.0, "sigma": 3.0, "method": "ses", "reliable": True}, **base)   # 2/day


def test_planning_statuses():
    assert _plan(on_hand=0)["status"] == "stockout"
    assert _plan(on_hand=10)["status"] == "critical"                  # 5 days cover < 14 day lead time
    assert _plan(on_hand=34)["status"] == "reorder"                   # 17 days cover (> lead time) but at/below ROP ~35
    assert _plan(on_hand=90)["status"] == "ok"
    assert _plan(on_hand=500)["status"] == "excess"
    assert plan_item("A", {"forecast": 0, "sigma": 0}, on_hand=5, on_order=0, committed=0,
                     lead_time_days=14, cover_days=30, service_level=0.95)["status"] == "no_demand"


def test_planning_quantity_and_open_orders():
    p = _plan(on_hand=10)
    assert p["recommended_order_qty"] > 0
    covered = _plan(on_hand=10, on_order=200)
    assert covered["status"] in {"ok", "excess"} and covered["recommended_order_qty"] == 0
    assert _plan(on_hand=10, committed=15)["status"] in {"stockout", "critical"}


def _price_lines(prices, item="A1"):
    return [{"item_code": item, "price": p, "date": "2026-01-01", "doc": i, "card_code": "S1", "currency": "USD"}
            for i, p in enumerate(prices)]


def test_price_outliers_flags_injected_spikes_with_good_precision_recall():
    random.seed(7)
    lines, truth = [], set()
    for item in range(20):
        prices = [round(random.uniform(95, 105), 2) for _ in range(12)]
        for i, p in enumerate(prices):
            lines.append({"item_code": f"I{item}", "price": p, "date": "2026-01-01", "doc": f"{item}-{i}",
                          "card_code": "S", "currency": "USD"})
    for k in range(0, 20, 4):                       # inject 5 spikes
        lines[k * 12]["price"] *= 3
        truth.add(lines[k * 12]["doc"])

    found = anomaly.price_outliers(lines)
    metrics = anomaly.precision_recall_f1({a["doc"] for a in found}, truth)
    assert metrics["recall"] == 1.0 and metrics["precision"] >= 0.8


def test_price_outliers_flat_history_and_small_history():
    flagged = anomaly.price_outliers(_price_lines([10, 10, 10, 10, 10, 14]))
    assert len(flagged) == 1 and flagged[0]["deviation_pct"] == 40.0
    assert anomaly.price_outliers(_price_lines([10, 10, 99])) == []       # below min_history


def test_currencies_are_not_mixed():
    lines = _price_lines([10] * 6) + [{**l, "currency": "EUR", "price": 1000.0} for l in _price_lines([1000] * 6)]
    assert anomaly.price_outliers(lines) == []


def test_duplicate_invoices():
    docs = [
        {"doc": 1, "card_code": "S1", "total": 500.0, "date": "2026-03-01", "ref": "INV-77"},
        {"doc": 2, "card_code": "S1", "total": 500.0, "date": "2026-03-05", "ref": "INV-78"},
        {"doc": 3, "card_code": "S1", "total": 900.0, "date": "2026-03-06", "ref": "inv-77"},
        {"doc": 4, "card_code": "S2", "total": 500.0, "date": "2026-03-02", "ref": "INV-77"},
        {"doc": 5, "card_code": "S1", "total": 500.0, "date": "2026-09-01", "ref": "Z"},
    ]
    pairs = {tuple(sorted(f["docs"])) for f in anomaly.duplicate_invoices(docs)}
    assert pairs == {(1, 2), (1, 3)}          # same total <14d, and same ref ignoring case; other supplier/late ones excluded


def test_unusual_journal_lines():
    lines = [{"entry": i, "account": "6000", "amount": 100 + i} for i in range(20)]
    lines.append({"entry": 99, "account": "6000", "amount": 50000})
    flagged = anomaly.unusual_journal_lines(lines)
    assert [f["entry"] for f in flagged] == [99]


def test_precision_recall_f1_edge_cases():
    assert anomaly.precision_recall_f1(set(), {1})["recall"] == 0.0
    assert anomaly.precision_recall_f1({1}, {1})["f1"] == 1.0
