"""Statistical experiments (thesis Experiments B and D): forecasting and anomaly detection."""
import random
from collections import defaultdict
from statistics import median

from app.analytics import anomaly, forecasting as fc


def _evaluate_on_holdout(series, method, start):
    actual, predicted = [], []
    for t in range(start, len(series)):
        predicted.append(method(series[:t]))
        actual.append(series[t])
    return actual, predicted


def evaluate_forecasting(series_by_item: dict[str, list[float]], *, min_len: int = 26, holdout: float = 0.3) -> dict:
    """Compare every fixed method with the data-driven selection, on a time-ordered holdout.

    Per item: the method is *selected* using only the first (1-holdout) of the series
    (backtest on that part), then every method is scored on the final `holdout` part.
    """
    pooled = defaultdict(lambda: {"abs": 0.0, "sq": 0.0, "actual": 0.0, "n": 0, "bias": 0.0})
    by_pattern = defaultdict(lambda: defaultdict(lambda: {"abs": 0.0, "actual": 0.0, "n": 0}))
    selected_counts = defaultdict(int)
    items_used = 0

    for item, series in series_by_item.items():
        if len(series) < min_len or not any(series):
            continue

        split = int(len(series) * (1 - holdout))
        train = series[:split]
        scores = {m: fc.backtest(train, fn, min_train=8) for m, fn in fc.METHODS.items()}
        scores = {m: s for m, s in scores.items() if s["rmse"] is not None}
        if not scores:
            continue

        chosen = min(scores, key=lambda m: (scores[m]["rmse"], scores[m]["mae"]))
        selected_counts[chosen] += 1
        pattern = fc.classify_demand(series)["pattern"]
        items_used += 1

        for name in [*fc.METHODS, "selected"]:
            fn = fc.METHODS[chosen if name == "selected" else name]
            actual, pred = _evaluate_on_holdout(series, fn, split)
            for a, p in zip(actual, pred):
                for bucket in (pooled[name], by_pattern[pattern][name]):
                    bucket["abs"] += abs(p - a)
                    bucket["actual"] += a
                    bucket["n"] += 1
                pooled[name]["sq"] += (p - a) ** 2
                pooled[name]["bias"] += p - a

    def table(buckets, full=False):
        rows = {}
        for name, b in buckets.items():
            if not b["n"]:
                continue
            row = {"mae": round(b["abs"] / b["n"], 4),
                   "wape_pct": round(100 * b["abs"] / b["actual"], 2) if b["actual"] else None,
                   "n_points": b["n"]}
            if full:
                row["rmse"] = round((b["sq"] / b["n"]) ** 0.5, 4)
                row["bias"] = round(b["bias"] / b["n"], 4)
            rows[name] = row
        return rows

    return {
        "items_evaluated": items_used,
        "holdout_fraction": holdout,
        "overall": table(pooled, full=True),
        "by_demand_pattern": {p: table(b) for p, b in by_pattern.items()},
        "selected_method_counts": dict(selected_counts),
        "note": "Lower is better. 'selected' = method chosen per item from the training part only. "
                "WAPE is used instead of MAPE because intermittent demand contains many zero periods.",
    }


def inject_and_evaluate(
    lines: list[dict],
    *,
    n_inject: int = 40,
    factors: tuple[float, ...] = (1.3, 1.5, 2.0, 3.0, 5.0),
    seed: int = 42,
    min_history: int = 5,
    z_threshold: float = 3.5,
) -> dict:
    """Inject known price spikes into real purchase lines and measure detection.

    Precision is a lower bound: pre-existing real anomalies that the detector
    correctly flags count as false positives, because only injected lines are 'true'.
    """
    rng = random.Random(seed)
    groups = defaultdict(list)
    for i, ln in enumerate(lines):
        if ln.get("item_code") and ln.get("price") and float(ln["price"]) > 0:
            groups[(ln["item_code"], ln.get("currency"))].append(i)

    eligible = [i for idxs in groups.values() if len(idxs) >= min_history for i in idxs]
    if not eligible:
        return {"error": "No item has enough price history for this experiment."}

    chosen = rng.sample(eligible, min(n_inject, len(eligible)))
    mutated, truth, factor_of = [dict(l) for l in lines], set(), {}

    for k, idx in enumerate(chosen):
        f = factors[k % len(factors)]
        mutated[idx]["price"] = float(mutated[idx]["price"]) * f
        mutated[idx]["doc"] = f"INJ-{idx}"
        truth.add(f"INJ-{idx}")
        factor_of[f"INJ-{idx}"] = f

    flagged = {str(a["doc"]) for a in anomaly.price_outliers(mutated, z_threshold=z_threshold, min_history=min_history)}
    overall = anomaly.precision_recall_f1(flagged, truth)
    recall_by_factor = {}
    for f in sorted(set(factors)):
        ids = {d for d, ff in factor_of.items() if ff == f}
        if ids:
            recall_by_factor[f"x{f:g}"] = round(len(flagged & ids) / len(ids), 3)

    return {"injected": len(truth), "flagged_total": len(flagged), "metrics": overall,
            "recall_by_spike_factor": recall_by_factor, "z_threshold": z_threshold,
            "median_group_size": median(len(v) for v in groups.values())}
