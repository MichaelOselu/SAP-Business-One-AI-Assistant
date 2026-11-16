"""Purchasing reports: spend by supplier/item/group/buyer, price variance, backlog, supplier delivery performance, GRNI."""
from collections import defaultdict
from datetime import timedelta

from app.reports.engine import (
    Out, Param, bucket_key, bucket_range, change_pct, div, group, num, parse_date, pareto, pct, previous_period,
    r2, report, top_chart, year_ago,
)
from app.reports.sales import GRAINS, NO_ITEM, P_TOP, _backlog, auto_grain, sort_desc


async def load_purchases(ctx, start, end, lines=False):
    inv = await ctx.docs("PurchaseInvoices", start=start, end=end, lines=lines, tag="A/P invoices")
    crd = await ctx.docs("PurchaseCreditNotes", start=start, end=end, lines=lines, tag="A/P credit memos")
    amount = await ctx.line_amount_fn()
    facts = []
    for kind, sign, docs in (("invoice", 1, inv), ("credit", -1, crd)):
        for d in docs:
            base = {"date": parse_date(d.get("DocDate")), "doc": d.get("DocNum"), "entry": d.get("DocEntry"), "kind": kind, "sign": sign,
                    "supplier": d.get("CardCode"), "supplier_name": d.get("CardName"), "buyer": d.get("SalesPersonCode"),
                    "currency": d.get("DocCurrency")}
            if not lines:
                facts.append({**base, "net": sign * (num(d.get("DocTotal")) - num(d.get("VatSum"))), "total": sign * num(d.get("DocTotal"))})
                continue
            for ln in d.get("DocumentLines") or []:
                qty = num(ln.get("Quantity"))
                net = amount(d, ln)
                facts.append({**base, "item": ln.get("ItemCode") or NO_ITEM, "item_name": ln.get("ItemDescription"), "qty": sign * qty,
                              "net": sign * net, "unit": (net / qty) if qty else None, "warehouse": ln.get("WarehouseCode") or "(none)"})
    return facts


def _inv(facts):
    return [f for f in facts if f["kind"] == "invoice"]


@report("purchasing.overview", "Purchasing overview", "purchasing",
        "Spend, supplier invoices, credit memos and suppliers for the period, with trend and top suppliers/items.",
        period="this_year", tags=("kpi", "summary", "spend", "dashboard"))
async def purchasing_overview(ctx, out: Out):
    s, e = ctx.start, ctx.end
    ps, pe = previous_period(s, e)
    ys, ye = year_ago(s, e)
    cur = await load_purchases(ctx, s, e, lines=True)
    prev = await load_purchases(ctx, ps, pe)
    last = await load_purchases(ctx, ys, ye)
    net = sum(f["net"] for f in cur)
    inv = _inv(cur)
    invoiced = sum(f["net"] for f in inv)
    credits = -sum(f["net"] for f in cur if f["kind"] == "credit")
    n_inv = len({f["entry"] for f in inv})
    out.kpi("Net spend", r2(net), "money", change=change_pct(net, sum(f["net"] for f in prev)), hint="vs previous period")
    out.kpi("Same period last year", r2(sum(f["net"] for f in last)), "money", change=change_pct(net, sum(f["net"] for f in last)))
    out.kpi("Supplier invoices", n_inv, "int")
    out.kpi("Average invoice", r2(div(invoiced, n_inv)), "money")
    out.kpi("Credit memos", r2(credits), "money")
    out.kpi("Active suppliers", len({f["supplier"] for f in inv}), "int")
    grain = auto_grain(s, e)
    labels = bucket_range(s, e, grain)
    series = defaultdict(float)
    for f in cur:
        series[bucket_key(f["date"], grain)] += f["net"]
    out.chart("line", f"Net spend by {grain}", labels, {"Net spend": [series.get(k, 0) for k in labels]})
    for title, key, name in (("Top 10 suppliers", "supplier", "supplier_name"), ("Top 10 items", "item", "item_name")):
        g, names = defaultdict(float), {}
        for f in cur:
            g[f[key]] += f["net"]
            names[f[key]] = f.get(name) or f[key]
        top = sorted(g.items(), key=lambda kv: -kv[1])[:10]
        out.chart("hbar", title, [names[k] for k, _ in top], {"Net spend": [v for _, v in top]})
    out.note("Net spend = supplier invoices minus credit memos, excluding VAT, local currency.")


@report("purchasing.trend", "Purchasing trend", "purchasing", "Net spend over time with the same period last year alongside.",
        params=[Param("grain", "Group by", "choice", "month", GRAINS), Param("compare", "Compare with last year", "bool", True)],
        period="last_12_months", tags=("trend", "monthly", "spend", "year over year"))
async def purchasing_trend(ctx, out: Out):
    s, e, grain = ctx.start, ctx.end, ctx.p["grain"] or "month"
    ys, ye = year_ago(s, e)
    cur = await load_purchases(ctx, s, e)
    prev = await load_purchases(ctx, ys, ye) if ctx.p["compare"] else []
    labels = bucket_range(s, e, grain)
    now, then, cnt = defaultdict(float), defaultdict(float), defaultdict(set)
    for f in cur:
        now[bucket_key(f["date"], grain)] += f["net"]
        if f["kind"] == "invoice":
            cnt[bucket_key(f["date"], grain)].add(f["entry"])
    for f in prev:
        d = f["date"]
        try:
            sh = d.replace(year=d.year + 1)
        except ValueError:
            sh = d.replace(year=d.year + 1, day=28)
        then[bucket_key(sh, grain)] += f["net"]
    rows = [{"period": k, "net": r2(now.get(k, 0)), "invoices": len(cnt.get(k, ())), "last_year": r2(then.get(k, 0)) if ctx.p["compare"] else None,
             "change": change_pct(now.get(k, 0), then.get(k, 0)) if ctx.p["compare"] else None} for k in labels]
    series = {"Net spend": [now.get(k, 0) for k in labels]}
    if ctx.p["compare"]:
        series["Last year"] = [then.get(k, 0) for k in labels]
    out.chart("line", f"Net spend by {grain}", labels, series)
    out.kpi("Net spend", r2(sum(now.values())), "money", change=change_pct(sum(now.values()), sum(then.values())) if ctx.p["compare"] else None)
    out.table("Spend by period", [("period", "Period", "text"), ("net", "Net spend", "money"), ("invoices", "Invoices", "int"),
                                  ("last_year", "Same period last year", "money"), ("change", "Change", "pct")], rows,
              total={"period": "Total", "net": r2(sum(now.values()))})


async def _pmasters(ctx, need):
    m = {}
    if "items" in need:
        m["items"] = await ctx.lookup("Items", "ItemCode", "ItemCode,ItemName,ItemsGroupCode")
        m["item_groups"] = await ctx.lookup("ItemGroups", "Number", "Number,GroupName")
    if "people" in need:
        m["people"] = await ctx.lookup("SalesPersons", "SalesEmployeeCode", "SalesEmployeeCode,SalesEmployeeName")
    return m


def _d_supplier(f, m):
    return f["supplier"] or "(none)", f["supplier_name"] or f["supplier"]


def _d_item(f, m):
    return f["item"], f.get("item_name")


def _d_item_group(f, m):
    it = m["items"].get(f["item"])
    code = it.get("ItemsGroupCode") if it else None
    name = m["item_groups"].get(str(code), {}).get("GroupName") if code is not None else None
    return str(code if code is not None else "(none)"), name or ("(no item group)" if code is None else f"Group {code}")


def _d_buyer(f, m):
    c = f["buyer"]
    if c in (None, -1, "-1"):
        return "(none)", "(no buyer)"
    return str(c), m["people"].get(str(c), {}).get("SalesEmployeeName") or f"Buyer {c}"


def _d_currency(f, m):
    c = f.get("currency") or "(local)"
    return c, c


PDIMS = [
    ("supplier", "Spend by supplier", "Net spend, invoices, credits and share for every supplier.", "Supplier", False, set(), _d_supplier),
    ("item", "Spend by item", "Quantity, spend and average purchase price per item.", "Item", True, set(), _d_item),
    ("item_group", "Spend by item group", "Spend and quantity per item group.", "Item group", True, {"items"}, _d_item_group),
    ("buyer", "Spend by buyer", "Spend per purchasing employee (sales employee on the purchase document).", "Buyer", False, {"people"}, _d_buyer),
    ("currency", "Spend by currency", "Net spend (local currency) by document currency.", "Currency", False, set(), _d_currency),
]


def _make_pdim(dim_id, title, what, label, lines, needs, fn):
    @report(f"purchasing.by_{dim_id}", title, "purchasing", what, params=[P_TOP], period="this_year", tags=("spend", "ranking", dim_id.replace("_", " ")))
    async def run(ctx, out: Out):
        facts = await load_purchases(ctx, ctx.start, ctx.end, lines=lines)
        m = await _pmasters(ctx, needs)
        g = defaultdict(lambda: {"name": None, "net": 0.0, "inv": set(), "credits": 0.0, "qty": 0.0, "last": None, "sup": set()})
        for f in facts:
            k, n = fn(f, m)
            x = g[k]
            x["name"] = x["name"] or n
            x["net"] += f["net"]
            x["qty"] += f.get("qty", 0)
            if f["kind"] == "invoice":
                x["inv"].add(f["entry"])
                x["sup"].add(f["supplier"])
                if f["date"] and (x["last"] is None or f["date"] > x["last"]):
                    x["last"] = f["date"]
            else:
                x["credits"] += -f["net"]
        total = sum(v["net"] for v in g.values())
        rows = sort_desc([{"code": k, "name": v["name"] or k, "net": r2(v["net"]), "share": pct(v["net"], total), "invoices": len(v["inv"]),
                           "credits": r2(v["credits"]), "qty": round(v["qty"], 4), "suppliers": len(v["sup"]),
                           "avg": r2(div(v["net"], v["qty"])) if lines else r2(div(v["net"], len(v["inv"]))),
                           "last": v["last"].isoformat() if v["last"] else None} for k, v in g.items()], "net")
        out.kpi("Net spend", r2(total), "money")
        out.kpi(f"{label}s", len(rows), "int")
        if rows:
            out.kpi(f"Top {label.lower()}", rows[0]["name"], "text", hint=f"{rows[0]['share'] or 0}% of spend")
        top_chart(out, f"Top {label.lower()}s by spend", rows, "name", "net", n=10)
        if 1 < len(rows) <= 8:
            out.chart("doughnut", "Share of spend", [r["name"] for r in rows], {"Net spend": [r["net"] for r in rows]})
        cols = [("name", label, "text"), ("net", "Net spend", "money"), ("share", "Share", "pct"), ("invoices", "Invoices", "int"), ("credits", "Credit memos", "money")]
        cols += [("qty", "Quantity", "num"), ("avg", "Avg price", "money")] if lines else [("avg", "Avg invoice", "money")]
        if dim_id != "supplier":
            cols.append(("suppliers", "Suppliers", "int"))
        cols.append(("last", "Last invoice", "date"))
        out.table(title, cols, rows[: ctx.p["top"]], total={"name": "Total", "net": r2(total)})
        if dim_id in ("supplier", "item"):
            out.drill("purchase_invoice", param="partner" if dim_id == "supplier" else "item", label="Show supplier invoices")
    return run


for _d in PDIMS:
    _make_pdim(*_d)


@report("purchasing.supplier_pareto", "Supplier concentration (Pareto)", "purchasing",
        "How dependent are you on a few suppliers? Cumulative share of spend by supplier.", period="last_12_months",
        tags=("abc", "pareto", "concentration", "risk", "supplier dependency"))
async def purchasing_supplier_pareto(ctx, out: Out):
    facts = await load_purchases(ctx, ctx.start, ctx.end)
    g = defaultdict(lambda: {"name": None, "net": 0.0})
    for f in facts:
        g[f["supplier"]]["name"] = f["supplier_name"]
        g[f["supplier"]]["net"] += f["net"]
    rows = pareto([{"code": k, "name": v["name"] or k, "net": r2(v["net"])} for k, v in g.items() if v["net"] > 0], "net")
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    total = sum(r["net"] for r in rows)
    top3 = sum(r["net"] for r in rows[:3])
    out.kpi("Suppliers", len(rows), "int")
    out.kpi("Top 3 suppliers", pct(top3, total), "pct", hint="share of spend")
    out.kpi("Class A suppliers", sum(1 for r in rows if r["abc"] == "A"), "int", hint="make up 80% of spend")
    out.chart("line", "Cumulative share of spend", [r["rank"] for r in rows[:100]], {"Cumulative %": [r["cumulative_pct"] for r in rows[:100]]}, unit="%")
    top_chart(out, "Top suppliers", rows, "name", "net", n=10)
    out.table("Suppliers by spend", [("rank", "#", "int"), ("name", "Supplier", "text"), ("net", "Net spend", "money"), ("share_pct", "Share", "pct"),
                                     ("cumulative_pct", "Cumulative", "pct"), ("abc", "Class", "text")], rows)
    out.drill("purchase_invoice", label="Show supplier invoices")


@report("purchasing.price_variance", "Purchase price variance by item", "purchasing",
        "Items bought at different prices: lowest, highest, average and latest price, and how far the latest is from the average.",
        params=[Param("min_spread", "Show items with spread of at least (%)", "int", 5, minimum=0, maximum=1000), P_TOP],
        period="last_12_months", tags=("price", "variance", "savings", "negotiation", "ppv"))
async def purchasing_price_variance(ctx, out: Out):
    facts = [f for f in _inv(await load_purchases(ctx, ctx.start, ctx.end, lines=True)) if f.get("unit") and f["qty"] > 0]
    g = group(facts, lambda f: f["item"])
    rows = []
    for k, fs in g.items():
        prices = [f["unit"] for f in fs]
        qty = sum(f["qty"] for f in fs)
        avg = sum(f["unit"] * f["qty"] for f in fs) / qty
        last = max(fs, key=lambda f: (f["date"] or parse_date("1900-01-01"), f["doc"] or 0))
        spread = pct(max(prices) - min(prices), min(prices))
        rows.append({"name": fs[0].get("item_name") or k, "code": k, "lines": len(fs), "suppliers": len({f["supplier"] for f in fs}),
                     "min": r2(min(prices)), "max": r2(max(prices)), "avg": r2(avg), "last": r2(last["unit"]),
                     "last_vs_avg": change_pct(last["unit"], avg), "spread": spread, "qty": round(qty, 4),
                     "saving": r2((avg - min(prices)) * qty)})
    shown = sorted((r for r in rows if (r["spread"] or 0) >= ctx.p["min_spread"] and r["lines"] > 1), key=lambda r: -(r["saving"] or 0))
    out.kpi("Items with price spread", len(shown), "int", hint=f">= {ctx.p['min_spread']}%")
    out.kpi("Potential saving", r2(sum(r["saving"] for r in shown)), "money", hint="if everything had been bought at the lowest price")
    top_chart(out, "Potential saving by item", shown, "name", "saving", n=10)
    out.table("Price variance", [("name", "Item", "text"), ("code", "Code", "text"), ("lines", "Purchases", "int"), ("suppliers", "Suppliers", "int"),
                                 ("min", "Lowest", "money"), ("avg", "Average", "money"), ("max", "Highest", "money"), ("last", "Latest", "money"),
                                 ("last_vs_avg", "Latest vs avg", "pct"), ("spread", "Spread", "pct"), ("saving", "Potential saving", "money")],
              shown[: ctx.p["top"]])
    out.note("Potential saving = (average price - lowest price) x quantity: an upper bound, not a promise.")


@report("purchasing.price_trend", "Item purchase price trend", "purchasing",
        "Average price paid for one item per month, and the price each supplier charged.",
        params=[Param("item", "Item code", "text", lookup="item", required=True)], period="last_12_months", tags=("price", "price history", "supplier price"))
async def purchasing_price_trend(ctx, out: Out):
    item = ctx.p["item"]
    facts = [f for f in _inv(await load_purchases(ctx, ctx.start, ctx.end, lines=True)) if f["item"] == item and f.get("unit")]
    gm = group(facts, lambda f: bucket_key(f["date"], "month"))
    labels = sorted(gm)
    rows = [{"month": k, "qty": round(sum(f["qty"] for f in gm[k]), 4),
             "avg": r2(sum(f["unit"] * f["qty"] for f in gm[k]) / sum(f["qty"] for f in gm[k])) if sum(f["qty"] for f in gm[k]) else None,
             "min": r2(min(f["unit"] for f in gm[k])), "max": r2(max(f["unit"] for f in gm[k]))} for k in labels]
    out.chart("line", f"Price paid for {item}", labels, {"Average": [r["avg"] for r in rows], "Lowest": [r["min"] for r in rows], "Highest": [r["max"] for r in rows]})
    if not facts:
        out.note(f"No supplier invoices for item {item} in this period.")
    gs = group(facts, lambda f: f["supplier_name"] or f["supplier"])
    out.table("Price by month", [("month", "Month", "text"), ("qty", "Quantity", "num"), ("avg", "Avg price", "money"), ("min", "Lowest", "money"), ("max", "Highest", "money")], rows)
    out.table("Price by supplier", [("name", "Supplier", "text"), ("qty", "Quantity", "num"), ("avg", "Avg price", "money"), ("last", "Latest price", "money")],
              sorted(({"name": k, "qty": round(sum(f["qty"] for f in v), 4), "avg": r2(sum(f["unit"] * f["qty"] for f in v) / sum(f["qty"] for f in v)),
                       "last": r2(max(v, key=lambda f: (f["date"] or parse_date("1900-01-01")))["unit"])} for k, v in gs.items()), key=lambda r: r["avg"]))


@report("purchasing.open_po_backlog", "Open purchase orders", "purchasing",
        "Everything ordered from suppliers and not yet received, by supplier and due month, with what is overdue.",
        tags=("backlog", "open orders", "overdue", "on order", "not received"))
async def purchasing_open_po(ctx, out: Out):
    orders = await ctx.docs("PurchaseOrders", status="open", lines=True, tag="open purchase orders")
    _backlog(ctx, out, orders, partner_label="Supplier", entity_label="purchase orders")


@report("purchasing.supplier_delivery", "Supplier delivery performance", "purchasing",
        "Were goods received on or before the purchase order due date? On-time rate and days late by supplier.",
        period="last_12_months", tags=("supplier performance", "on time", "lead time", "late", "otif"))
async def purchasing_supplier_delivery(ctx, out: Out):
    grpos = await ctx.docs("PurchaseDeliveryNotes", start=ctx.start, end=ctx.end, lines=True, tag="goods receipts")
    pos = await ctx.docs("PurchaseOrders", start=ctx.start - timedelta(days=365), end=ctx.end, select="DocEntry,DocNum,DocDate,DocDueDate,Cancelled", tag="purchase orders")
    po = {num(o.get("DocEntry")): o for o in pos}
    rows = []
    for d in grpos:
        base = next((ln for ln in d.get("DocumentLines") or [] if str(ln.get("BaseType")) == "22" and ln.get("BaseEntry") is not None), None)
        if not base or num(base.get("BaseEntry")) not in po:
            continue
        o = po[num(base.get("BaseEntry"))]
        rd, due, od = parse_date(d.get("DocDate")), parse_date(o.get("DocDueDate")), parse_date(o.get("DocDate"))
        if not rd or not due:
            continue
        rows.append({"grpo": d.get("DocNum"), "po": o.get("DocNum"), "supplier": d.get("CardName") or d.get("CardCode"), "due": due.isoformat(),
                     "received": rd.isoformat(), "late": max(0, (rd - due).days), "on_time": rd <= due,
                     "lead": (rd - od).days if od else None})
    n = len(rows)
    late = [r for r in rows if not r["on_time"]]
    leads = [r["lead"] for r in rows if r["lead"] is not None]
    out.kpi("Receipts linked to orders", n, "int")
    out.kpi("On-time rate", pct(n - len(late), n), "pct")
    out.kpi("Average days late", r2(div(sum(r["late"] for r in late), len(late))), "days")
    out.kpi("Average lead time", r2(div(sum(leads), len(leads))), "days", hint="order date to receipt")
    g = group(rows, lambda r: r["supplier"])
    srows = sorted(({"name": k, "n": len(v), "rate": pct(sum(1 for r in v if r["on_time"]), len(v)),
                     "late": r2(div(sum(r["late"] for r in v if not r["on_time"]), sum(1 for r in v if not r["on_time"]))),
                     "lead": r2(div(sum(r["lead"] for r in v if r["lead"] is not None), sum(1 for r in v if r["lead"] is not None)))}
                    for k, v in g.items()), key=lambda r: (r["rate"] if r["rate"] is not None else 101))
    top_chart(out, "On-time rate by supplier (lowest first)", [{**r, "rate": r["rate"] or 0} for r in srows], "name", "rate", n=10)
    out.table("By supplier", [("name", "Supplier", "text"), ("n", "Receipts", "int"), ("rate", "On-time %", "pct"), ("late", "Avg days late", "days"), ("lead", "Avg lead time", "days")], srows)
    out.table("Late receipts", [("grpo", "Receipt", "int"), ("po", "PO", "int"), ("supplier", "Supplier", "text"), ("due", "Due", "date"),
                                ("received", "Received", "date"), ("late", "Days late", "days")], sorted(late, key=lambda r: -r["late"])[:200])


@report("purchasing.grni", "Goods received not invoiced (GRNI)", "purchasing",
        "Goods receipt POs that have not been fully invoiced by the supplier yet: your accrual and the age of each receipt.",
        tags=("grni", "accrual", "uninvoiced", "goods receipt", "grpo", "open receipts"))
async def purchasing_grni(ctx, out: Out):
    docs = await ctx.docs("PurchaseDeliveryNotes", status="open", tag="open goods receipts")
    rows = []
    for d in docs:
        dd = parse_date(d.get("DocDate"))
        rows.append({"doc": d.get("DocNum"), "supplier": d.get("CardName") or d.get("CardCode"), "date": d.get("DocDate"),
                     "age": (ctx.today - dd).days if dd else None, "value": r2(num(d.get("DocTotal")) - num(d.get("VatSum")))})
    total = sum(r["value"] for r in rows)
    old = [r for r in rows if (r["age"] or 0) > 30]
    out.kpi("Open goods receipts", len(rows), "int")
    out.kpi("Accrual (net of VAT)", r2(total), "money")
    out.kpi("Older than 30 days", len(old), "int", hint=f"{sum(r['value'] for r in old):,.0f}")
    g = group(rows, lambda r: r["supplier"])
    srows = sorted(({"name": k, "n": len(v), "value": r2(sum(r["value"] for r in v)), "oldest": max((r["age"] or 0) for r in v)} for k, v in g.items()), key=lambda r: -r["value"])
    top_chart(out, "GRNI by supplier", srows, "name", "value", n=10)
    buckets = [("0-30", 0, 30), ("31-60", 31, 60), ("61-90", 61, 90), ("90+", 91, 99999)]
    out.chart("bar", "GRNI by age (days)", [b[0] for b in buckets], {"Value": [sum(r["value"] for r in rows if b[1] <= (r["age"] or 0) <= b[2]) for b in buckets]})
    out.table("By supplier", [("name", "Supplier", "text"), ("n", "Receipts", "int"), ("value", "Value", "money"), ("oldest", "Oldest (days)", "days")], srows)
    out.table("Open receipts", [("doc", "Receipt", "int"), ("supplier", "Supplier", "text"), ("date", "Date", "date"), ("age", "Age (days)", "days"), ("value", "Value", "money")],
              sorted(rows, key=lambda r: -(r["age"] or 0)))


@report("purchasing.open_requests", "Open purchase requests", "purchasing",
        "Purchase requests that have not been turned into orders yet, with their age.",
        tags=("requisition", "pending", "purchase request", "approval"))
async def purchasing_open_requests(ctx, out: Out):
    docs = await ctx.docs("PurchaseRequests", status="open", lines=True, tag="open purchase requests")
    rows = []
    for d in docs:
        dd = parse_date(d.get("DocDate"))
        lines = d.get("DocumentLines") or []
        rows.append({"doc": d.get("DocNum"), "date": d.get("DocDate"), "age": (ctx.today - dd).days if dd else None, "lines": len(lines),
                     "items": ", ".join(str(ln.get("ItemCode")) for ln in lines[:4] if ln.get("ItemCode")) + ("…" if len(lines) > 4 else ""),
                     "qty": round(sum(num(ln.get("Quantity")) for ln in lines), 4), "comments": d.get("Comments")})
    out.kpi("Open requests", len(rows), "int")
    out.kpi("Oldest (days)", max((r["age"] or 0 for r in rows), default=0), "days")
    out.kpi("Older than 14 days", sum(1 for r in rows if (r["age"] or 0) > 14), "int")
    out.table("Open purchase requests", [("doc", "Request", "int"), ("date", "Date", "date"), ("age", "Age (days)", "days"), ("lines", "Lines", "int"),
                                         ("items", "Items", "text"), ("qty", "Total qty", "num"), ("comments", "Comments", "text")], sorted(rows, key=lambda r: -(r["age"] or 0)))


@report("purchasing.returns", "Goods returns and supplier credits", "purchasing",
        "Goods returned to suppliers and A/P credit memos, by supplier and item.", params=[P_TOP], period="this_year",
        tags=("returns", "credit memos", "quality", "supplier quality"))
async def purchasing_returns(ctx, out: Out):
    facts = await load_purchases(ctx, ctx.start, ctx.end, lines=True)
    returns = await ctx.docs("PurchaseReturns", start=ctx.start, end=ctx.end, lines=True, tag="goods returns")
    amount = await ctx.line_amount_fn()
    credits = [f for f in facts if f["kind"] == "credit"]
    bought = sum(f["net"] for f in facts if f["kind"] == "invoice")
    cval = -sum(f["net"] for f in credits)
    rv = sum(amount(d, ln) for d in returns for ln in d.get("DocumentLines") or [])
    out.kpi("Supplier credit memos", r2(cval), "money", hint=f"{pct(cval, bought) or 0}% of purchases")
    out.kpi("Goods returns", r2(rv), "money")
    out.kpi("Return documents", len(returns), "int")
    gs = group(credits, lambda f: f["supplier_name"] or f["supplier"])
    srows = sorted(({"name": k, "value": r2(-sum(f["net"] for f in v)), "docs": len({f["entry"] for f in v})} for k, v in gs.items()), key=lambda r: -r["value"])
    top_chart(out, "Supplier credits by supplier", srows, "name", "value", n=10)
    out.table("Credit memos by supplier", [("name", "Supplier", "text"), ("value", "Credit value", "money"), ("docs", "Documents", "int")], srows[: ctx.p["top"]])
    gi = group(credits, lambda f: f["item"])
    irows = sorted(({"name": v[0].get("item_name") or k, "code": k, "qty": round(-sum(f["qty"] for f in v), 4), "value": r2(-sum(f["net"] for f in v))} for k, v in gi.items()), key=lambda r: -r["value"])
    out.table("Credit memos by item", [("name", "Item", "text"), ("code", "Code", "text"), ("qty", "Quantity", "num"), ("value", "Credit value", "money")], irows[: ctx.p["top"]])


@report("purchasing.price_anomalies", "Purchase price anomalies", "purchasing",
        "Purchase lines priced far above or below the usual price for the same item: a review list.",
        params=[Param("days", "Look back (days)", "int", 365, minimum=30, maximum=1095), Param("threshold", "Sensitivity (z-score)", "int", 4, minimum=2, maximum=10)],
        tags=("anomaly", "price", "audit", "exceptions", "outliers", "overpaid"))
async def price_anomalies(ctx, out: Out):
    from app.reports.engine import auto_table
    from app.services import anomaly_service
    r = await anomaly_service.purchase_price_anomalies(ctx.sap, days=ctx.p["days"], z_threshold=float(ctx.p["threshold"]), limit=200)
    ctx.sources.add("PurchaseInvoices")
    out.kpi("Lines analysed", r["lines_analysed"], "int")
    out.kpi("Anomalies", r["anomalies_found"], "int")
    auto_table(out, "Unusual purchase prices", r["anomalies"])
    out.note(r["method"])


@report("purchasing.duplicate_invoices", "Possible duplicate supplier invoices", "purchasing",
        "Supplier invoices that look like the same bill entered twice (same supplier, similar amount and reference, close dates).",
        params=[Param("days", "Look back (days)", "int", 180, minimum=30, maximum=730), Param("window", "Days apart", "int", 14, minimum=1, maximum=90)],
        tags=("duplicate", "audit", "payments", "fraud", "exceptions", "double"))
async def duplicate_invoices(ctx, out: Out):
    from app.reports.engine import auto_table
    from app.services import anomaly_service
    r = await anomaly_service.duplicate_supplier_invoices(ctx.sap, days=ctx.p["days"], day_window=ctx.p["window"], limit=200)
    ctx.sources.add("PurchaseInvoices")
    out.kpi("Invoices read", r["documents_read"], "int")
    out.kpi("Possible duplicates", r["possible_duplicates"], "int")
    auto_table(out, "Possible duplicates", r["results"])
