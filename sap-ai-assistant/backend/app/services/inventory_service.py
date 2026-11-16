"""Per-warehouse stock alerts."""


def build_alerts(items: list[dict], mode: str, warehouse_code: str | None = None) -> list[dict]:
    """mode: 'zero' (nothing on hand) or 'below_minimum' (on hand < minimal stock)."""
    out = []

    for it in items:
        for w in it.get("ItemWarehouseInfoCollection") or []:
            code = w.get("WarehouseCode")
            if warehouse_code and code != warehouse_code:
                continue

            in_stock = float(w.get("InStock") or 0)
            committed = float(w.get("Committed") or 0)
            ordered = float(w.get("Ordered") or 0)
            minimal = float(w.get("MinimalStock") or 0)

            hit = (in_stock <= 0) if mode == "zero" else (minimal > 0 and in_stock < minimal)
            if not hit:
                continue

            out.append({
                "item_code": it.get("ItemCode"),
                "item_name": it.get("ItemName"),
                "warehouse": code,
                "in_stock": in_stock,
                "committed": committed,
                "ordered": ordered,
                "available": in_stock + ordered - committed,
                "minimal_stock": minimal,
                "shortfall": round(max(0.0, minimal - in_stock), 4),
            })

    return sorted(out, key=lambda r: (-r["shortfall"], r["item_code"] or ""))


async def stock_alerts(sap, mode: str = "below_minimum", warehouse_code: str | None = None, limit: int = 50) -> dict:
    items = await sap.get_all("Items", params={
        "$select": "ItemCode,ItemName,ItemWarehouseInfoCollection",
        "$filter": "InventoryItem eq 'tYES' and Valid eq 'tYES'",
    })
    alerts = build_alerts(items, mode, warehouse_code)

    return {
        "mode": mode,
        "warehouse": warehouse_code,
        "items_scanned": len(items),
        "alert_count": len(alerts),
        "alerts": alerts[:limit],
    }
