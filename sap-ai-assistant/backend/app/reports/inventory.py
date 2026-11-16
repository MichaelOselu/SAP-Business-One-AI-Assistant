"""Inventory reports: stock on hand and value, alerts, slow movers, ABC, turnover, cover, movements, reorder plan."""
from collections import defaultdict
from datetime import timedelta

from app.reports.engine import (
    Out, Param, auto_table, bucket_key, div, group, num, pareto, pct, r2, report, top_chart, yes,
)
from app.reports.sales import P_TOP, load_sales

ITEM_SELECT = ("ItemCode,ItemName,ItemsGroupCode,InventoryItem,Valid,Frozen,MovingAveragePrice,AvgStdPrice,LastPurchasePrice,"
               "QuantityOnStock,QuantityOrderedFromVendors,QuantityOrderedByCustomers,ItemWarehouseInfoCollection")
NO = "(no item)"
P_WH = Param("warehouse", "Warehouse code", "text", lookup="warehouse")


async def stock_rows(ctx, warehouse=None, include_zero=True):
    """One row per item x warehouse with quantities and value (valued at SAP's average cost)."""
    items = await ctx.rows("Items", select=ITEM_SELECT, filter="InventoryItem eq 'tYES' and Valid eq 'tYES'", tag="items")
    groups = await ctx.lookup("ItemGroups", "Number", "Number,GroupName")
    out = []
    for it in items:
        if str(it.get("InventoryItem")).lower() in {"tno", "no"}:
            continue
        gname = groups.get(str(it.get("ItemsGroupCode")), {}).get("GroupName") or "(no group)"
        fallback = num(it.get("MovingAveragePrice")) or num(it.get("AvgStdPrice")) or num(it.get("LastPurchasePrice"))
        whs = it.get("ItemWarehouseInfoCollection") or []
        if not whs and num(it.get("QuantityOnStock")):
            whs = [{"WarehouseCode": "(all)", "InStock": it.get("QuantityOnStock"), "Committed": it.get("QuantityOrderedByCustomers"),
                    "Ordered": it.get("QuantityOrderedFromVendors")}]
        for w in whs:
            code = w.get("WarehouseCode")
            if warehouse and code != warehouse:
                continue
            stock, committed, ordered = num(w.get("InStock")), num(w.get("Committed")), num(w.get("Ordered"))
            if not include_zero and not (stock or committed or ordered):
                continue
            cost = num(w.get("StandardAveragePrice")) or fallback
            out.append({"item": it.get("ItemCode"), "name": it.get("ItemName"), "group": gname, "warehouse": code, "stock": stock,
                        "committed": committed, "ordered": ordered, "available": stock - committed, "projected": stock + ordered - committed,
                        "min": num(w.get("MinimalStock")), "max": num(w.get("MaximalStock")), "cost": r2(cost), "value": r2(stock * cost),
                        "frozen": yes(it.get("Frozen"))})
    return out


@report("inventory.stock_on_hand", "Stock on hand", "inventory",
        "Quantity, committed, on order, available and value for every item in every warehouse.",
        params=[P_WH, Param("hide_zero", "Hide items with no stock or orders", "bool", True), P_TOP],
        tags=("stock", "inventory", "on hand", "quantity", "availability", "warehouse"))
async def stock_on_hand(ctx, out: Out):
    rows = await stock_rows(ctx, ctx.p["warehouse"], ctx.p["hide_zero"])
    total = sum(r["value"] for r in rows)
    out.kpi("Stock value", r2(total), "money")
    out.kpi("Items", len({r["item"] for r in rows}), "int")
    out.kpi("Units on hand", round(sum(r["stock"] for r in rows), 4), "num")
    out.kpi("Committed to customers", round(sum(r["committed"] for r in rows), 4), "num")
    out.kpi("On order from suppliers", round(sum(r["ordered"] for r in rows), 4), "num")
    gw = group(rows, lambda r: r["warehouse"])
    out.chart("bar", "Stock value by warehouse", list(gw), {"Value": [sum(r["value"] for r in v) for v in gw.values()]})
    by_item = defaultdict(float)
    names = {}
    for r in rows:
        by_item[r["item"]] += r["value"]
        names[r["item"]] = r["name"]
    top = sorted(by_item.items(), key=lambda kv: -kv[1])[:10]
    out.chart("hbar", "Top 10 items by stock value", [names[k] for k, _ in top], {"Value": [v for _, v in top]})
    rows.sort(key=lambda r: -r["value"])
    out.table("Stock by item and warehouse", [("item", "Item", "text"), ("name", "Name", "text"), ("warehouse", "Warehouse", "text"), ("stock", "In stock", "num"),
                                              ("committed", "Committed", "num"), ("ordered", "On order", "num"), ("available", "Available", "num"),
                                              ("cost", "Unit cost", "money"), ("value", "Value", "money")], rows,
              total={"item": "Total", "stock": round(sum(r["stock"] for r in rows), 4), "value": r2(total)})
    out.note("Valued at SAP's average cost per warehouse (falls back to the item's moving average / last purchase price).")


@report("inventory.valuation", "Inventory valuation", "inventory", "Stock value by item group and warehouse, with the biggest items.",
        tags=("valuation", "stock value", "balance sheet", "inventory value", "item group"))
async def inventory_valuation(ctx, out: Out):
    rows = await stock_rows(ctx, None, False)
    total = sum(r["value"] for r in rows)
    out.kpi("Total stock value", r2(total), "money")
    out.kpi("Items in stock", len({r["item"] for r in rows if r["stock"] > 0}), "int")
    for label, key in (("item group", "group"), ("warehouse", "warehouse")):
        g = group(rows, lambda r: r[key])
        data = sorted(({"name": k, "items": len({r["item"] for r in v}), "qty": round(sum(r["stock"] for r in v), 4), "value": r2(sum(r["value"] for r in v)),
                        "share": pct(sum(r["value"] for r in v), total)} for k, v in g.items()), key=lambda r: -r["value"])
        top_chart(out, f"Stock value by {label}", data, "name", "value", n=10, kind="bar" if key == "warehouse" else "hbar")
        out.table(f"By {label}", [("name", label.capitalize(), "text"), ("items", "Items", "int"), ("qty", "Quantity", "num"), ("value", "Value", "money"),
                                  ("share", "Share", "pct")], data, total={"name": "Total", "value": r2(total)})
    bi = group(rows, lambda r: r["item"])
    items = sorted(({"name": v[0]["name"], "code": k, "qty": round(sum(r["stock"] for r in v), 4), "value": r2(sum(r["value"] for r in v))} for k, v in bi.items()), key=lambda r: -r["value"])
    out.table("Top 25 items by value", [("name", "Item", "text"), ("code", "Code", "text"), ("qty", "Quantity", "num"), ("value", "Value", "money")], items[:25])


@report("inventory.below_minimum", "Items below minimum stock", "inventory",
        "Items whose stock is under the minimum level set in SAP, with the shortfall and what is already on order.",
        params=[P_WH], tags=("minimum", "alerts", "shortage", "replenishment", "reorder level"))
async def inventory_below_min(ctx, out: Out):
    rows = [r for r in await stock_rows(ctx, ctx.p["warehouse"]) if r["min"] > 0 and r["stock"] < r["min"]]
    for r in rows:
        r["shortfall"] = round(r["min"] - r["stock"], 4)
        r["covered"] = "Yes" if r["stock"] + r["ordered"] >= r["min"] else "No"
        r["short_value"] = r2(r["shortfall"] * r["cost"])
    rows.sort(key=lambda r: (r["covered"] == "Yes", -r["short_value"]))
    out.kpi("Below minimum", len(rows), "int")
    out.kpi("Not covered by open orders", sum(1 for r in rows if r["covered"] == "No"), "int")
    out.kpi("Value to restore minimum", r2(sum(r["short_value"] for r in rows)), "money")
    top_chart(out, "Largest shortfall (value)", rows, "name", "short_value", n=10)
    out.table("Below minimum", [("item", "Item", "text"), ("name", "Name", "text"), ("warehouse", "Warehouse", "text"), ("stock", "In stock", "num"),
                                ("min", "Minimum", "num"), ("shortfall", "Shortfall", "num"), ("ordered", "On order", "num"),
                                ("covered", "Covered by orders", "text"), ("short_value", "Shortfall value", "money")], rows)


@report("inventory.stockouts", "Out-of-stock and negative stock", "inventory",
        "Items with no stock left (or negative stock), and how much customers have committed.",
        params=[P_WH], tags=("zero stock", "stockout", "negative stock", "out of stock"))
async def inventory_stockouts(ctx, out: Out):
    rows = [r for r in await stock_rows(ctx, ctx.p["warehouse"]) if r["stock"] <= 0 and (r["committed"] or r["ordered"] or r["stock"] < 0 or r["min"])]
    neg = [r for r in rows if r["stock"] < 0]
    out.kpi("Out of stock", len(rows) - len(neg), "int")
    out.kpi("Negative stock", len(neg), "int", hint="needs correcting in SAP")
    out.kpi("Customer demand waiting", round(sum(r["committed"] for r in rows), 4), "num")
    out.table("Out-of-stock items", [("item", "Item", "text"), ("name", "Name", "text"), ("warehouse", "Warehouse", "text"), ("stock", "In stock", "num"),
                                     ("committed", "Committed", "num"), ("ordered", "On order", "num"), ("projected", "Projected", "num")],
              sorted(rows, key=lambda r: (r["stock"] >= 0, -r["committed"])))
    out.note("Only items that matter are listed: committed to customers, on order, with a minimum level, or negative.")


@report("inventory.shortages", "Shortages against customer orders", "inventory",
        "Items where customer orders (committed) exceed what is in stock, with supply that is on order.",
        tags=("shortage", "committed", "backorder", "availability", "atp"))
async def inventory_shortages(ctx, out: Out):
    rows = [r for r in await stock_rows(ctx, None, True) if r["committed"] > r["stock"]]
    for r in rows:
        r["short"] = round(r["committed"] - r["stock"], 4)
        r["unresolved"] = round(max(0.0, r["short"] - r["ordered"]), 4)
        r["unresolved_value"] = r2(r["unresolved"] * r["cost"])
    rows.sort(key=lambda r: (-r["unresolved"], -r["short"]))
    out.kpi("Items short", len(rows), "int")
    out.kpi("Not covered by incoming supply", sum(1 for r in rows if r["unresolved"] > 0), "int")
    top_chart(out, "Units short (not covered by purchase orders)", [r for r in rows if r["unresolved"] > 0], "name", "unresolved", n=10)
    out.table("Shortages", [("item", "Item", "text"), ("name", "Name", "text"), ("warehouse", "Warehouse", "text"), ("stock", "In stock", "num"),
                            ("committed", "Committed", "num"), ("short", "Short by", "num"), ("ordered", "On order", "num"),
                            ("unresolved", "Still uncovered", "num"), ("unresolved_value", "Value", "money")], rows)


@report("inventory.overstock", "Overstock", "inventory", "Items holding more than the maximum stock level set in SAP, and the value of the excess.",
        params=[P_WH], tags=("excess", "maximum", "overstock", "too much stock"))
async def inventory_overstock(ctx, out: Out):
    rows = [r for r in await stock_rows(ctx, ctx.p["warehouse"]) if r["max"] > 0 and r["stock"] > r["max"]]
    for r in rows:
        r["excess"] = round(r["stock"] - r["max"], 4)
        r["excess_value"] = r2(r["excess"] * r["cost"])
    rows.sort(key=lambda r: -r["excess_value"])
    out.kpi("Items over maximum", len(rows), "int")
    out.kpi("Value of excess", r2(sum(r["excess_value"] for r in rows)), "money")
    top_chart(out, "Excess stock value", rows, "name", "excess_value", n=10)
    out.table("Overstock", [("item", "Item", "text"), ("name", "Name", "text"), ("warehouse", "Warehouse", "text"), ("stock", "In stock", "num"),
                            ("max", "Maximum", "num"), ("excess", "Excess", "num"), ("excess_value", "Excess value", "money")], rows)


@report("inventory.slow_moving", "Slow-moving and dead stock", "inventory",
        "Stock that has not been sold for a long time: value tied up, last sale date and how long ago.",
        params=[Param("days", "Slow if not sold for (days)", "int", 90, minimum=7, maximum=1095),
                Param("history", "Look back (days)", "int", 730, minimum=30, maximum=1825), P_TOP],
        tags=("slow moving", "dead stock", "obsolete", "aging inventory", "stagnant", "write-off"))
async def inventory_slow_moving(ctx, out: Out):
    days, hist = ctx.p["days"], max(ctx.p["history"], ctx.p["days"])
    stock = [r for r in await stock_rows(ctx, None, False) if r["stock"] > 0]
    start = ctx.today - timedelta(days=hist)
    sales = await load_sales(ctx, start, ctx.today, lines=True)
    last = {}
    for f in sales:
        if f["kind"] == "invoice" and f["date"] and (f["item"] not in last or f["date"] > last[f["item"]]):
            last[f["item"]] = f["date"]
    by_item = group(stock, lambda r: r["item"])
    rows = []
    for code, v in by_item.items():
        d = last.get(code)
        age = (ctx.today - d).days if d else None
        if age is not None and age <= days:
            continue
        rows.append({"item": code, "name": v[0]["name"], "group": v[0]["group"], "stock": round(sum(r["stock"] for r in v), 4),
                     "value": r2(sum(r["value"] for r in v)), "last": d.isoformat() if d else None, "days": age,
                     "status": "Dead (no sale in look-back)" if d is None else "Slow"})
    rows.sort(key=lambda r: -r["value"])
    total = sum(r["value"] for r in stock)
    slow = sum(r["value"] for r in rows)
    dead = sum(r["value"] for r in rows if r["last"] is None)
    out.kpi("Slow + dead stock value", r2(slow), "money", hint=f"{pct(slow, total) or 0}% of stock value")
    out.kpi("Dead stock (no sale in look-back)", r2(dead), "money")
    out.kpi("Items affected", len(rows), "int", hint=f"of {len(by_item)} in stock")
    top_chart(out, "Value tied up in slow/dead stock", rows, "name", "value", n=10)
    g = group(rows, lambda r: r["group"])
    out.chart("doughnut", "By item group", list(g), {"Value": [sum(r["value"] for r in v) for v in g.values()]}) if 1 < len(g) <= 8 else None
    out.table("Slow-moving items", [("item", "Item", "text"), ("name", "Name", "text"), ("group", "Group", "text"), ("stock", "In stock", "num"), ("value", "Value", "money"),
                                    ("last", "Last sold", "date"), ("days", "Days since", "days"), ("status", "Status", "text")], rows[: ctx.p["top"]],
              note=f"Showing {min(len(rows), ctx.p['top'])} of {len(rows)}." if len(rows) > ctx.p["top"] else None)
    out.note("'Last sold' comes from invoice lines. Items only moved by transfers or issues show their last sale only.")


@report("inventory.abc", "Inventory ABC classification", "inventory",
        "Classify items A/B/C by stock value or by sales value, to focus counting and purchasing effort.",
        params=[Param("basis", "Classify by", "choice", "stock_value", (("stock_value", "Stock value"), ("sales_value", "Sales value in period")))],
        period="last_12_months", tags=("abc", "classification", "pareto", "cycle count"))
async def inventory_abc(ctx, out: Out):
    if ctx.p["basis"] == "sales_value":
        facts = await load_sales(ctx, ctx.start, ctx.end, lines=True)
        g = defaultdict(lambda: {"name": None, "v": 0.0})
        for f in facts:
            g[f["item"]]["name"] = f.get("item_name")
            g[f["item"]]["v"] += f["net"]
        items = [{"item": k, "name": v["name"] or k, "value": r2(v["v"])} for k, v in g.items() if v["v"] > 0]
    else:
        rows = await stock_rows(ctx, None, False)
        g = group(rows, lambda r: r["item"])
        items = [{"item": k, "name": v[0]["name"], "value": r2(sum(r["value"] for r in v))} for k, v in g.items() if sum(r["value"] for r in v) > 0]
    items = pareto(items, "value")
    cls = {c: [r for r in items if r["abc"] == c] for c in "ABC"}
    total = sum(r["value"] for r in items)
    for c in "ABC":
        out.kpi(f"Class {c}", len(cls[c]), "int", hint=f"{pct(sum(r['value'] for r in cls[c]), total) or 0}% of value")
    out.chart("doughnut", "Value by class", list("ABC"), {"Value": [sum(r["value"] for r in cls[c]) for c in "ABC"]})
    out.chart("bar", "Items per class", list("ABC"), {"Items": [len(cls[c]) for c in "ABC"]})
    out.table("Items by class", [("item", "Item", "text"), ("name", "Name", "text"), ("value", "Value", "money"), ("share_pct", "Share", "pct"),
                                 ("cumulative_pct", "Cumulative", "pct"), ("abc", "Class", "text")], items)


@report("inventory.turnover", "Inventory turnover and days of stock", "inventory",
        "How fast stock sells: cost of sales vs stock value (turnover) and days of stock, per item.",
        params=[P_TOP], period="last_12_months", tags=("turnover", "rotation", "days inventory", "dio", "efficiency"))
async def inventory_turnover(ctx, out: Out):
    s, e = ctx.start, ctx.end
    days = (e - s).days + 1
    stock = group(await stock_rows(ctx, None, False), lambda r: r["item"])
    sales = [f for f in await load_sales(ctx, s, e, lines=True)]
    sold = defaultdict(float)
    for f in sales:
        sold[f["item"]] += f["qty"]
    rows, cogs_total, stock_total = [], 0.0, 0.0
    for code, v in stock.items():
        value = sum(r["value"] for r in v)
        qty = sum(r["stock"] for r in v)
        cost = div(value, qty, 0)
        cogs = max(0.0, sold.get(code, 0)) * cost
        cogs_total += cogs
        stock_total += value
        daily = max(0.0, sold.get(code, 0)) / days
        rows.append({"item": code, "name": v[0]["name"], "stock": round(qty, 4), "value": r2(value), "sold": round(sold.get(code, 0), 4),
                     "cogs": r2(cogs), "turns": r2(div(cogs * 365 / days, value)), "cover": r2(div(qty, daily)) if daily else None})
    out.kpi("Stock value", r2(stock_total), "money")
    out.kpi("Cost of items sold", r2(cogs_total), "money", hint=f"{days} days, at current average cost")
    out.kpi("Turnover (annualised)", r2(div(cogs_total * 365 / days, stock_total)), "num", hint="times per year")
    out.kpi("Days of stock", r2(div(stock_total, cogs_total / days)) if cogs_total else None, "days")
    rows.sort(key=lambda r: -r["value"])
    top_chart(out, "Days of stock cover (highest value items)", [r for r in rows if r["cover"] is not None], "name", "cover", n=10)
    out.table("By item", [("item", "Item", "text"), ("name", "Name", "text"), ("stock", "In stock", "num"), ("value", "Stock value", "money"),
                          ("sold", "Qty sold", "num"), ("cogs", "Cost of sales", "money"), ("turns", "Turns / year", "num"), ("cover", "Days of stock", "days")],
              rows[: ctx.p["top"]])
    out.note("Approximation: cost of sales uses today's average cost and stock value uses today's stock, not the period average.")


@report("inventory.stock_cover", "Days of stock cover", "inventory",
        "How many days current stock will last at recent sales speed, flagging items that will run out before a new order can arrive.",
        params=[Param("history", "Sales history (days)", "int", 90, minimum=14, maximum=730),
                Param("lead_time", "Supplier lead time (days)", "int", 14, minimum=1, maximum=365), P_TOP],
        tags=("cover", "runout", "stock days", "demand", "will run out"))
async def inventory_stock_cover(ctx, out: Out):
    hist, lead = ctx.p["history"], ctx.p["lead_time"]
    sales = await load_sales(ctx, ctx.today - timedelta(days=hist - 1), ctx.today, lines=True)
    sold = defaultdict(float)
    for f in sales:
        sold[f["item"]] += f["qty"]
    stock = group(await stock_rows(ctx, None, False), lambda r: r["item"])
    rows = []
    for code, v in stock.items():
        daily = max(0.0, sold.get(code, 0)) / hist
        if daily <= 0:
            continue
        avail = sum(r["available"] for r in v)
        proj = sum(r["projected"] for r in v)
        cover = avail / daily
        rows.append({"item": code, "name": v[0]["name"], "available": round(avail, 4), "ordered": round(sum(r["ordered"] for r in v), 4), "daily": round(daily, 3),
                     "cover": r2(cover), "cover_incl": r2(proj / daily),
                     "status": "Stockout risk" if cover < lead and proj / daily < lead else "Reorder now" if cover < lead else "OK"})
    rows.sort(key=lambda r: r["cover"])
    risk = [r for r in rows if r["status"] != "OK"]
    out.kpi("Items with demand", len(rows), "int")
    out.kpi("Will run out before restock", len(risk), "int", hint=f"cover < {lead} days")
    out.kpi("Stockout risk (even with open orders)", sum(1 for r in rows if r["status"] == "Stockout risk"), "int")
    top_chart(out, "Lowest cover (days)", rows, "name", "cover", n=10)
    out.table("Days of cover", [("item", "Item", "text"), ("name", "Name", "text"), ("available", "Available", "num"), ("ordered", "On order", "num"),
                                ("daily", "Daily demand", "num"), ("cover", "Cover (days)", "days"), ("cover_incl", "Cover incl. orders", "days"), ("status", "Status", "text")],
              rows[: ctx.p["top"] * 4])


@report("inventory.movements", "Stock movements summary", "inventory",
        "What came in and went out: purchase receipts, deliveries, returns, goods receipts and issues, transfers: by type and top items.",
        period="last_30_days", tags=("movements", "receipts", "issues", "transactions", "in and out"))
async def inventory_movements(ctx, out: Out):
    s, e = ctx.start, ctx.end
    amount = await ctx.line_amount_fn()
    sources = [("Purchase receipts (GRPO)", "PurchaseDeliveryNotes", 1), ("Sales returns", "Returns", 1), ("Goods receipts", "InventoryGenEntries", 1),
               ("Deliveries", "DeliveryNotes", -1), ("Goods returns to suppliers", "PurchaseReturns", -1), ("Goods issues", "InventoryGenExits", -1)]
    rows, by_item, monthly = [], defaultdict(lambda: {"name": None, "in": 0.0, "out": 0.0}), defaultdict(lambda: [0.0, 0.0])
    for label, entity, sign in sources:
        docs = await ctx.docs(entity, start=s, end=e, lines=True, tag=label)
        qty = val = 0.0
        for d in docs:
            for ln in d.get("DocumentLines") or []:
                q = num(ln.get("Quantity"))
                qty += q
                val += amount(d, ln) if ln.get("LineTotal") is not None else q * num(ln.get("Price") or ln.get("UnitPrice"))
                x = by_item[ln.get("ItemCode") or NO]
                x["name"] = x["name"] or ln.get("ItemDescription")
                x["in" if sign > 0 else "out"] += q
                monthly[bucket_key(d.get("DocDate"), "month")][0 if sign > 0 else 1] += q
        rows.append({"type": label, "direction": "In" if sign > 0 else "Out", "docs": len(docs), "qty": round(qty, 4), "value": r2(val)})
    tin = sum(r["qty"] for r in rows if r["direction"] == "In")
    tout = sum(r["qty"] for r in rows if r["direction"] == "Out")
    out.kpi("Units in", round(tin, 4), "num")
    out.kpi("Units out", round(tout, 4), "num")
    out.kpi("Net change", round(tin - tout, 4), "num")
    months = sorted(monthly)
    out.chart("bar", "Units in vs out by month", months, {"In": [monthly[m][0] for m in months], "Out": [monthly[m][1] for m in months]})
    out.table("By movement type", [("type", "Movement", "text"), ("direction", "Direction", "text"), ("docs", "Documents", "int"), ("qty", "Quantity", "num"), ("value", "Value", "money")], rows)
    top = sorted(({"item": k, "name": v["name"] or k, "in": round(v["in"], 4), "out": round(v["out"], 4), "net": round(v["in"] - v["out"], 4)} for k, v in by_item.items()),
                 key=lambda r: -(r["in"] + r["out"]))[:25]
    out.table("Busiest items", [("item", "Item", "text"), ("name", "Name", "text"), ("in", "In", "num"), ("out", "Out", "num"), ("net", "Net", "num")], top)



@report("inventory.transfers", "Warehouse transfers", "inventory", "Stock transfers between warehouses: routes, quantities and the items moved.",
        period="last_90_days", tags=("transfer", "warehouse", "internal movement"))
async def inventory_transfers(ctx, out: Out):
    docs = await ctx.docs("StockTransfers", start=ctx.start, end=ctx.end, lines=True, select="DocEntry,DocNum,DocDate,FromWarehouse,ToWarehouse,Cancelled,StockTransferLines",
                          tag="stock transfers")
    routes, items = defaultdict(lambda: {"n": 0, "qty": 0.0}), defaultdict(lambda: {"name": None, "qty": 0.0})
    for d in docs:
        lines = d.get("StockTransferLines") or d.get("DocumentLines") or []
        for ln in lines:
            src = ln.get("FromWarehouseCode") or d.get("FromWarehouse") or "?"
            dst = ln.get("WarehouseCode") or d.get("ToWarehouse") or "?"
            routes[(src, dst)]["qty"] += num(ln.get("Quantity"))
            x = items[ln.get("ItemCode")]
            x["name"] = x["name"] or ln.get("ItemDescription")
            x["qty"] += num(ln.get("Quantity"))
        for k in {(ln.get("FromWarehouseCode") or d.get("FromWarehouse") or "?", ln.get("WarehouseCode") or d.get("ToWarehouse") or "?") for ln in lines}:
            routes[k]["n"] += 1
    out.kpi("Transfers", len(docs), "int")
    out.kpi("Units moved", round(sum(v["qty"] for v in routes.values()), 4), "num")
    rrows = sorted(({"route": f"{a} → {b}", "docs": v["n"], "qty": round(v["qty"], 4)} for (a, b), v in routes.items()), key=lambda r: -r["qty"])
    top_chart(out, "Units moved by route", rrows, "route", "qty", n=10)
    out.table("By route", [("route", "From → To", "text"), ("docs", "Transfers", "int"), ("qty", "Quantity", "num")], rrows)
    out.table("Items moved", [("item", "Item", "text"), ("name", "Name", "text"), ("qty", "Quantity", "num")],
              sorted(({"item": k, "name": v["name"] or k, "qty": round(v["qty"], 4)} for k, v in items.items()), key=lambda r: -r["qty"])[:50])


@report("inventory.price_lists", "Price list report", "inventory", "Item prices in every price list side by side.",
        params=[Param("search", "Item code or name contains", "text"), P_TOP], tags=("prices", "price list", "pricing", "catalogue"))
async def inventory_price_lists(ctx, out: Out):
    lists = await ctx.lookup("PriceLists", "PriceListNo", "PriceListNo,PriceListName")
    items = await ctx.rows("Items", select="ItemCode,ItemName,ItemsGroupCode,SalesItem,Valid,ItemPrices", filter="Valid eq 'tYES'", tag="items")
    term = (ctx.p["search"] or "").lower()
    nos = sorted({str(p.get("PriceList")) for it in items for p in it.get("ItemPrices") or [] if num(p.get("Price")) > 0}, key=lambda x: int(x) if x.isdigit() else 0)[:8]
    rows = []
    for it in items:
        if term and term not in f"{it.get('ItemCode')} {it.get('ItemName')}".lower():
            continue
        prices = {str(p.get("PriceList")): p for p in it.get("ItemPrices") or []}
        row = {"item": it.get("ItemCode"), "name": it.get("ItemName")}
        for n in nos:
            row[f"pl{n}"] = r2(num(prices[n].get("Price"))) if n in prices and prices[n].get("Price") is not None else None
        rows.append(row)
    cols = [("item", "Item", "text"), ("name", "Name", "text")] + [(f"pl{n}", lists.get(n, {}).get("PriceListName") or f"List {n}", "money") for n in nos]
    out.kpi("Items", len(rows), "int")
    out.kpi("Price lists", len(nos), "int")
    out.table("Prices", cols, rows[: max(ctx.p["top"], 100)])


@report("inventory.reorder_plan", "Reorder plan (forecast-based)", "inventory",
        "What to order now: demand forecast, safety stock and lead time turned into recommended order quantities.",
        params=[Param("lead_time", "Lead time (days)", "int", 14, minimum=1, maximum=365), Param("cover", "Cover to order for (days)", "int", 30, minimum=1, maximum=365),
                Param("service", "Service level (%)", "int", 95, minimum=50, maximum=99), Param("all_items", "Include items that do not need ordering", "bool", False), P_TOP],
        tags=("reorder", "purchase planning", "forecast", "mrp", "replenishment", "what to buy"))
async def inventory_reorder_plan(ctx, out: Out):
    from app.services import demand_service
    r = await demand_service.reorder_recommendations(ctx.sap, lead_time_days=ctx.p["lead_time"], cover_days=ctx.p["cover"],
                                                    service_level=ctx.p["service"] / 100, only_actionable=not ctx.p["all_items"], limit=ctx.p["top"])
    ctx.sources.add("Items")
    ctx.sources.add("Invoices")
    out.kpi("Items analysed", r["items_analysed"], "int")
    out.kpi("Items needing an order", r["items_needing_order"], "int")
    recs = r["recommendations"]
    rows = [{"item": p["item_code"], "name": p.get("item_name"), "status": p["status"], "recommended_qty": p["recommended_order_qty"],
             "days_of_cover": p["planning"].get("days_of_cover"), "reorder_point": p["planning"].get("reorder_point"), "on_hand": p["planning"].get("on_hand"),
             "reason": p.get("explanation")} for p in recs]
    top_chart(out, "Recommended order quantities", [{**x, "recommended_qty": x["recommended_qty"] or 0} for x in rows], "name", "recommended_qty", n=10)
    auto_table(out, "Recommendations", rows)
    for c in r.get("caveats", []):
        out.note(c)


@report("inventory.demand_forecast", "Demand forecast", "inventory",
        "Expected weekly demand per item from sales history, with forecast method and reliability.",
        params=[P_TOP], tags=("forecast", "demand", "prediction", "planning"))
async def inventory_demand_forecast(ctx, out: Out):
    from app.analytics.forecasting import forecast_series
    from app.services import demand_service
    demand = await demand_service.weekly_demand(ctx.sap)
    ctx.sources.add("Invoices")
    rows = []
    for code, series in demand.items():
        f = forecast_series(series)
        rows.append({"item": code, "weeks_of_history": len(series), "recent_avg": round(sum(series[-8:]) / max(1, len(series[-8:])), 2),
                     "forecast_week": round(num(f.get("forecast")), 2), "method": f.get("method"), "reliable": "Yes" if f.get("reliable") else "No"})
    rows.sort(key=lambda r: -r["forecast_week"])
    out.kpi("Items with demand history", len(rows), "int")
    out.kpi("Total forecast units / week", round(sum(r["forecast_week"] for r in rows), 2), "num")
    top_chart(out, "Highest forecast demand (units / week)", rows, "item", "forecast_week", n=10)
    auto_table(out, "Forecast by item", rows, limit=ctx.p["top"] * 4)
