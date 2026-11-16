"""Reorder-point / order-up-to planning from a demand forecast.

Standard (R, S)-style logic with normal-approximation safety stock:

    daily demand d     = weekly forecast / 7
    sigma_d            = forecast RMSE (weekly) / sqrt(7)
    safety stock       = z * sigma_d * sqrt(lead time)
    reorder point      = d * lead time + safety stock
    order-up-to level  = d * (lead time + cover days) + safety stock
    inventory position = on hand + on order - committed
    order quantity     = order-up-to level - position   (when position <= reorder point)
"""
import math
from statistics import NormalDist


def z_for_service_level(service_level: float) -> float:
    service_level = min(max(service_level, 0.5), 0.999)
    return NormalDist().inv_cdf(service_level)


def plan_item(
    item_code: str,
    forecast: dict,
    *,
    on_hand: float,
    on_order: float,
    committed: float,
    lead_time_days: int,
    cover_days: int,
    service_level: float,
    minimal_stock: float = 0.0,
    item_name: str | None = None,
) -> dict:
    weekly = float(forecast.get("forecast") or 0)
    sigma_week = float(forecast.get("sigma") or 0)

    daily = weekly / 7
    sigma_daily = sigma_week / math.sqrt(7)
    z = z_for_service_level(service_level)

    safety = z * sigma_daily * math.sqrt(lead_time_days)
    lt_demand = daily * lead_time_days
    reorder_point = lt_demand + safety
    order_up_to = daily * (lead_time_days + cover_days) + safety

    position = on_hand + on_order - committed
    days_cover = round(position / daily, 1) if daily > 0 else None

    if daily <= 0:
        status = "no_demand"
    elif on_hand - committed <= 0 and on_order <= 0:
        status = "stockout"
    elif days_cover is not None and days_cover < lead_time_days:
        status = "critical"           # will run out before a new order can arrive
    elif position <= reorder_point or position < minimal_stock:
        status = "reorder"
    elif position > 2 * order_up_to:
        status = "excess"
    else:
        status = "ok"

    needs_order = status in {"stockout", "critical", "reorder"}
    target = max(order_up_to, minimal_stock)
    qty = math.ceil(max(0.0, target - position)) if needs_order else 0

    return {
        "item_code": item_code,
        "item_name": item_name,
        "status": status,
        "recommended_order_qty": qty,
        "inventory": {
            "on_hand": on_hand,
            "on_order": on_order,
            "committed": committed,
            "position": round(position, 2),
            "minimal_stock": minimal_stock,
        },
        "demand": {
            "weekly_forecast": round(weekly, 3),
            "daily_forecast": round(daily, 4),
            "method": forecast.get("method"),
            "pattern": (forecast.get("classification") or {}).get("pattern"),
            "reliable": forecast.get("reliable"),
            "history_periods": forecast.get("history_periods"),
        },
        "planning": {
            "lead_time_days": lead_time_days,
            "service_level": service_level,
            "safety_stock": round(safety, 2),
            "reorder_point": round(reorder_point, 2),
            "order_up_to_level": round(order_up_to, 2),
            "days_of_cover": days_cover,
        },
        "explanation": _explain(status, qty, position, days_cover, reorder_point, lead_time_days),
    }


def _explain(status, qty, position, days_cover, rop, lead_time):
    if status == "no_demand":
        return "No demand in the history window, so no replenishment is suggested."
    if status == "stockout":
        return f"Nothing available and nothing on order. Order about {qty} units."
    if status == "critical":
        return (f"Only {days_cover} days of cover against a {lead_time}-day lead time: "
                f"stock will run out before a new order arrives. Order about {qty}.")
    if status == "reorder":
        return (f"Inventory position {round(position, 1)} is at or below the reorder point "
                f"{round(rop, 1)}. Order about {qty}.")
    if status == "excess":
        return "Inventory position is more than twice the order-up-to level (possible excess stock)."
    return "Inventory position is above the reorder point."
