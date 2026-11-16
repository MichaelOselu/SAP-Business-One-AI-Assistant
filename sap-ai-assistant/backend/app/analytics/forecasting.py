"""Demand forecasting for spare-parts style (often intermittent) demand.

Pure Python, no dependencies. Candidate methods are compared by
rolling-origin backtesting and the best one (lowest RMSE) is used.

Methods
  naive          last observation
  ma4 / ma8      moving average
  ses            simple exponential smoothing (alpha 0.2 / 0.4)
  croston        Croston's method for intermittent demand
  sba            Syntetos-Boylan Approximation (bias-corrected Croston)

Demand pattern classification follows Syntetos & Boylan (2005):
ADI (average inter-demand interval) and CV^2 of non-zero demand sizes.
"""
import math
from statistics import mean, pstdev
from typing import Callable

ADI_CUTOFF = 1.32
CV2_CUTOFF = 0.49


# ----------------------------------------------------------------------
# Point-forecast methods: train series -> forecast for the next period
# ----------------------------------------------------------------------
def naive(train: list[float]) -> float:
    return float(train[-1]) if train else 0.0


def moving_average(train: list[float], k: int) -> float:
    window = train[-k:]
    return mean(window) if window else 0.0


def ses(train: list[float], alpha: float) -> float:
    if not train:
        return 0.0
    level = float(train[0])
    for y in train[1:]:
        level = alpha * y + (1 - alpha) * level
    return level


def croston(train: list[float], alpha: float = 0.1, sba: bool = False) -> float:
    """Croston's method. The inter-demand interval is initialised with the
    average interval of the training data (a common, stable initialisation),
    the demand size with the first non-zero demand."""
    nonzero = sum(1 for y in train if y > 0)

    if nonzero == 0:
        return 0.0

    size = None
    interval = len(train) / nonzero
    since_last = 1

    for y in train:
        if y > 0:
            if size is None:
                size = float(y)
            else:
                size = alpha * y + (1 - alpha) * size
                interval = alpha * since_last + (1 - alpha) * interval
            since_last = 1
        else:
            since_last += 1

    forecast = size / interval
    return forecast * (1 - alpha / 2) if sba else forecast


METHODS: dict[str, Callable[[list[float]], float]] = {
    "naive": naive,
    "ma4": lambda t: moving_average(t, 4),
    "ma8": lambda t: moving_average(t, 8),
    "ses_0.2": lambda t: ses(t, 0.2),
    "ses_0.4": lambda t: ses(t, 0.4),
    "croston": lambda t: croston(t, 0.1),
    "sba": lambda t: croston(t, 0.1, sba=True),
}


# ----------------------------------------------------------------------
# Classification
# ----------------------------------------------------------------------
def classify_demand(series: list[float]) -> dict:
    nonzero = [y for y in series if y > 0]

    if not nonzero:
        return {"pattern": "no_demand", "adi": None, "cv2": None}

    adi = len(series) / len(nonzero)
    avg = mean(nonzero)
    cv2 = (pstdev(nonzero) / avg) ** 2 if avg else 0.0

    if adi < ADI_CUTOFF:
        pattern = "smooth" if cv2 < CV2_CUTOFF else "erratic"
    else:
        pattern = "intermittent" if cv2 < CV2_CUTOFF else "lumpy"

    return {"pattern": pattern, "adi": round(adi, 3), "cv2": round(cv2, 3)}


# ----------------------------------------------------------------------
# Accuracy metrics
# ----------------------------------------------------------------------
def accuracy_metrics(actual: list[float], predicted: list[float]) -> dict:
    n = len(actual)

    if n == 0:
        return {"n": 0, "mae": None, "rmse": None, "mape": None, "wape": None, "bias": None}

    errors = [p - a for a, p in zip(actual, predicted)]
    mae = sum(abs(e) for e in errors) / n
    rmse = math.sqrt(sum(e * e for e in errors) / n)

    pct = [abs(e) / a for e, a in zip(errors, actual) if a > 0]
    total_actual = sum(actual)

    return {
        "n": n,
        "mae": round(mae, 4),
        "rmse": round(rmse, 4),
        # MAPE is undefined where actual == 0, so it is computed on non-zero periods only
        "mape": round(100 * sum(pct) / len(pct), 2) if pct else None,
        "wape": round(100 * sum(abs(e) for e in errors) / total_actual, 2) if total_actual else None,
        "bias": round(sum(errors) / n, 4),
    }


def backtest(series: list[float], method: Callable[[list[float]], float], min_train: int = 8) -> dict:
    """Rolling-origin, one-step-ahead evaluation."""
    actual, predicted = [], []

    for t in range(min_train, len(series)):
        predicted.append(method(series[:t]))
        actual.append(series[t])

    return accuracy_metrics(actual, predicted)


# ----------------------------------------------------------------------
# Selection and forecast
# ----------------------------------------------------------------------
def forecast_series(series: list[float], min_train: int = 8) -> dict:
    """Pick the best method by backtest RMSE and forecast the next period.

    Returns per-period (e.g. weekly) forecast, the error scale (sigma) used for
    safety stock, the chosen method and every method's backtest metrics.
    """
    series = [max(0.0, float(y)) for y in series]
    info = classify_demand(series)

    if len(series) < min_train + 4 or not any(series):
        # Too little history to backtest: fall back to a simple average and say so.
        avg = mean(series) if series else 0.0
        sigma = pstdev(series) if len(series) > 1 else 0.0
        return {
            "method": "mean_fallback",
            "forecast": round(avg, 4),
            "sigma": round(sigma, 4),
            "history_periods": len(series),
            "reliable": False,
            "classification": info,
            "backtest": {},
            "note": "Not enough history for a backtest; using the historical mean.",
        }

    results = {name: backtest(series, fn, min_train) for name, fn in METHODS.items()}
    best = min(results, key=lambda m: (results[m]["rmse"], results[m]["mae"]))

    return {
        "method": best,
        "forecast": round(METHODS[best](series), 4),
        "sigma": results[best]["rmse"],
        "history_periods": len(series),
        "reliable": True,
        "classification": info,
        "backtest": results,
        "note": None,
    }
