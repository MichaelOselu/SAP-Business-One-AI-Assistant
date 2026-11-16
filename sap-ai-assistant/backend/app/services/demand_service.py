"""Demand history, stock positions and reorder recommendations from SAP data."""
import time
from collections import defaultdict
from datetime import date, timedelta

from app.analytics.forecasting import forecast_series
from app.analytics.inventory_planning import plan_item
from app.core.config import settings
from app.integrations import odata

_CACHE: dict[tuple, tuple[float, dict]] = {}
_CACHE_TTL = 300   # seconds


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _parse(text) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except (ValueError, TypeError):
        return None


def aggregate_weekly(
    invoices: list[dict],
    credit_memos: list[dict],
    start: date,
    end: date,
) -> dict[str, list[float]]:
    """{item_code: [weekly quantity sold, oldest first]} with zero-filled weeks.

    Credit memos are netted off so returns do not look like demand.
    """
    first = week_start(start)
    n_weeks = (week_start(end) - first).days // 7 + 1
    out: dict[str, list[float]] = defaultdict(lambda: [0.0] * n_weeks)

    for sign, docs in ((1.0, invoices), (-1.0, credit_memos)):
        for doc in docs:
            if str(doc.get("Cancelled", "")).lower() in {"tyes", "yes"}:
                continue

            d = _parse(doc.get("DocDate"))
            if d is None or d < start or d > end:
                continue

            idx = (week_start(d) - first).days // 7

            for line in doc.get("DocumentLines") or []:
                code = line.get("ItemCode")
                if not code:
                    continue
                qty = float(line.get("Quantity") or 0)
                out[code][idx] += sign * qty

    # A net-negative week (returns > sales) is not negative demand
    return {k: [max(0.0, v) for v in vals] for k, vals in out.items()}


async def weekly_demand(sap, days: int | None = None, end: date | None = None) -> dict[str, list[float]]:
    end = end or date.today()
    start = end - timedelta(days=days or settings.DEMAND_HISTORY_DAYS)
    key = ("demand", start, end)

    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        return hit[1]

    base = [*odata.date_range("DocDate", start, end)]
    params = {
        "$select": "DocEntry,DocDate,Cancelled,DocumentLines",
        "$filter": " and ".join([*base, "Cancelled eq 'tNO'"]),
    }

    invoices = await sap.get_all("Invoices", params=params)
    credits = await sap.get_all("CreditNotes", params=params)
    result = aggregate_weekly(invoices, credits, start, end)

    _CACHE[key] = (time.time(), result)
    return result


def clear_cache():
    _CACHE.clear()


async def stock_positions(sap, item_codes: set[str] | None = None) -> dict[str, dict]:
    params = {
        "$select": (
            "ItemCode,ItemName,QuantityOnStock,QuantityOrderedFromVendors,"
            "QuantityOrderedByCustomers,ItemWarehouseInfoCollection"
        ),
        "$filter": "InventoryItem eq 'tYES' and Valid eq 'tYES'",
    }
    items = await sap.get_all("Items", params=params)
    out = {}

    for it in items:
        code = it.get("ItemCode")
        if not code or (item_codes is not None and code not in item_codes):
            continue

        minimal = sum(
            float(w.get("MinimalStock") or 0)
            for w in it.get("ItemWarehouseInfoCollection") or []
        )

        out[code] = {
            "item_name": it.get("ItemName"),
            "on_hand": float(it.get("QuantityOnStock") or 0),
            "on_order": float(it.get("QuantityOrderedFromVendors") or 0),
            "committed": float(it.get("QuantityOrderedByCustomers") or 0),
            "minimal_stock": minimal,
        }

    return out


def rank_key(plan: dict):
    order = {"stockout": 0, "critical": 1, "reorder": 2, "excess": 3, "ok": 4, "no_demand": 5}
    cover = plan["planning"]["days_of_cover"]
    return (order.get(plan["status"], 9), cover if cover is not None else 1e9)


async def forecast_item(sap, item_code: str, days: int | None = None) -> dict:
    demand = await weekly_demand(sap, days)
    series = demand.get(item_code)

    if series is None:
        return {
            "item_code": item_code,
            "found_demand": False,
            "note": "No sales of this item in the history window.",
        }

    result = forecast_series(series)
    result.update({
        "item_code": item_code,
        "found_demand": True,
        "unit": "units per week",
        "weekly_history": series,
    })
    return result


async def reorder_recommendations(
    sap,
    *,
    lead_time_days: int | None = None,
    cover_days: int | None = None,
    service_level: float | None = None,
    only_actionable: bool = True,
    limit: int = 25,
    days: int | None = None,
) -> dict:
    lead_time_days = lead_time_days or settings.DEFAULT_LEAD_TIME_DAYS
    cover_days = cover_days or settings.DEFAULT_COVER_DAYS
    service_level = service_level or settings.DEFAULT_SERVICE_LEVEL

    demand = await weekly_demand(sap, days)
    stock = await stock_positions(sap, set(demand))

    plans = []
    for code, series in demand.items():
        pos = stock.get(code)
        if pos is None:
            continue      # sold but not a stocked inventory item (services, etc.)

        plans.append(plan_item(
            code,
            forecast_series(series),
            on_hand=pos["on_hand"],
            on_order=pos["on_order"],
            committed=pos["committed"],
            lead_time_days=lead_time_days,
            cover_days=cover_days,
            service_level=service_level,
            minimal_stock=pos["minimal_stock"],
            item_name=pos["item_name"],
        ))

    actionable = [p for p in plans if p["recommended_order_qty"] > 0]
    chosen = sorted(actionable if only_actionable else plans, key=rank_key)

    return {
        "parameters": {
            "lead_time_days": lead_time_days,
            "cover_days": cover_days,
            "service_level": service_level,
            "history_days": days or settings.DEMAND_HISTORY_DAYS,
        },
        "items_analysed": len(plans),
        "items_needing_order": len(actionable),
        "returned": min(limit, len(chosen)),
        "recommendations": chosen[:limit],
        "caveats": [
            "Forecasts are based on invoiced quantities only (no quotes or open orders).",
            "Items with fewer than ~12 weeks of history use a mean fallback (reliable=false).",
        ],
    }
