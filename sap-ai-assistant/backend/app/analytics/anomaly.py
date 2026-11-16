"""Anomaly detection for procurement and finance data.

Robust statistics (median / MAD), not mean / standard deviation, because ERP
data is full of outliers that would otherwise hide each other.
"""
from collections import defaultdict
from datetime import date
from statistics import median

MAD_SCALE = 1.4826   # makes MAD comparable to a standard deviation for normal data


def _to_date(text):
    try:
        return date.fromisoformat(str(text)[:10])
    except (ValueError, TypeError):
        return None


def robust_z(value: float, values: list[float]) -> float | None:
    """Robust z-score of value against values; None if there is no spread."""
    if len(values) < 2:
        return None

    med = median(values)
    mad = median(abs(v - med) for v in values)

    if mad == 0:
        return None

    return (value - med) / (MAD_SCALE * mad)


def price_outliers(
    lines: list[dict],
    *,
    z_threshold: float = 3.5,
    min_history: int = 5,
    flat_pct: float = 25.0,
) -> list[dict]:
    """Unusual unit prices per item (and currency).

    lines: {"item_code","price","date","doc","card_code","currency"}
    If an item's prices are (nearly) identical so MAD is 0, a price that
    deviates more than flat_pct from the median is still flagged.
    """
    groups: dict[tuple, list[dict]] = defaultdict(list)

    for ln in lines:
        try:
            price = float(ln.get("price"))
        except (TypeError, ValueError):
            continue
        if price > 0 and ln.get("item_code"):
            groups[(ln["item_code"], ln.get("currency"))].append({**ln, "price": price})

    flagged = []

    for (item, currency), rows in groups.items():
        if len(rows) < min_history:
            continue

        prices = [r["price"] for r in rows]
        med = median(prices)

        for r in rows:
            z = robust_z(r["price"], prices)
            deviation = 100 * (r["price"] - med) / med if med else 0.0

            by_z = z is not None and abs(z) >= z_threshold
            by_flat = z is None and abs(deviation) >= flat_pct

            if by_z or by_flat:
                flagged.append({
                    "type": "price_outlier",
                    "item_code": item,
                    "currency": currency,
                    "doc": r.get("doc"),
                    "card_code": r.get("card_code"),
                    "date": r.get("date"),
                    "price": r["price"],
                    "typical_price": round(med, 4),
                    "deviation_pct": round(deviation, 1),
                    "robust_z": round(z, 2) if z is not None else None,
                    "history_size": len(rows),
                })

    return sorted(flagged, key=lambda a: abs(a["deviation_pct"]), reverse=True)


def duplicate_invoices(docs: list[dict], *, day_window: int = 14) -> list[dict]:
    """Possible duplicate supplier invoices.

    docs: {"doc","card_code","total","date","ref"} (ref = supplier's invoice number)
    Flags (a) same supplier + same reference number, and
          (b) same supplier + same total within day_window days.
    """
    found, seen_pairs = [], set()

    def add(a, b, reason):
        key = tuple(sorted((str(a["doc"]), str(b["doc"]))))
        if key in seen_pairs:
            return
        seen_pairs.add(key)
        found.append({
            "type": "possible_duplicate_invoice",
            "reason": reason,
            "card_code": a["card_code"],
            "docs": [a["doc"], b["doc"]],
            "totals": [a["total"], b["total"]],
            "dates": [a.get("date"), b.get("date")],
            "reference": a.get("ref") if "reference" in reason else None,
        })

    by_ref, by_total = defaultdict(list), defaultdict(list)

    for d in docs:
        if not d.get("card_code"):
            continue
        if d.get("ref"):
            by_ref[(d["card_code"], str(d["ref"]).strip().lower())].append(d)
        try:
            by_total[(d["card_code"], round(float(d["total"]), 2))].append(d)
        except (TypeError, ValueError):
            continue

    for group in by_ref.values():
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                add(group[i], group[j], "same supplier and same reference number")

    for group in by_total.values():
        group = sorted(group, key=lambda d: str(d.get("date")))
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                d1, d2 = _to_date(group[i].get("date")), _to_date(group[j].get("date"))
                if d1 and d2 and abs((d2 - d1).days) <= day_window:
                    add(group[i], group[j], f"same supplier and same total within {day_window} days")

    return found


def unusual_journal_lines(
    lines: list[dict],
    *,
    z_threshold: float = 4.0,
    min_history: int = 8,
) -> list[dict]:
    """Journal lines whose amount is extreme for their account.

    lines: {"entry","account","amount","date","memo"}  (amount = abs(debit-credit))
    """
    by_account: dict[str, list[dict]] = defaultdict(list)

    for ln in lines:
        try:
            amt = abs(float(ln["amount"]))
        except (TypeError, ValueError, KeyError):
            continue
        if amt > 0 and ln.get("account"):
            by_account[ln["account"]].append({**ln, "amount": amt})

    flagged = []

    for account, rows in by_account.items():
        if len(rows) < min_history:
            continue

        amounts = [r["amount"] for r in rows]

        for r in rows:
            z = robust_z(r["amount"], amounts)
            if z is not None and z >= z_threshold:
                flagged.append({
                    "type": "unusual_journal_amount",
                    "entry": r.get("entry"),
                    "account": account,
                    "amount": r["amount"],
                    "typical_amount": round(median(amounts), 2),
                    "robust_z": round(z, 2),
                    "date": r.get("date"),
                    "memo": r.get("memo"),
                })

    return sorted(flagged, key=lambda a: a["robust_z"], reverse=True)


def precision_recall_f1(flagged: set, truth: set) -> dict:
    tp = len(flagged & truth)
    precision = tp / len(flagged) if flagged else 0.0
    recall = tp / len(truth) if truth else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0

    return {
        "tp": tp,
        "fp": len(flagged - truth),
        "fn": len(truth - flagged),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }
