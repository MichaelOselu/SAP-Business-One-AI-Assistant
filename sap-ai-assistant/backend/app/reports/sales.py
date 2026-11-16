"""Sales reports: revenue by any dimension, trends, margin, discounts, customers, pipeline and fulfilment."""
from collections import defaultdict
from datetime import date, timedelta

from app.reports.engine import (
    Out, Param, bucket_key, bucket_range, change_pct, div, group, num, parse_date, pareto, pct, previous_period,
    r2, report, top_chart, year_ago,
)

NO_ITEM = "(service / no item)"
GRAINS = (("day", "Day"), ("week", "Week"), ("month", "Month"), ("quarter", "Quarter"), ("year", "Year"))
P_TOP = Param("top", "Rows to show", "int", 25, minimum=5, maximum=500)
P_CUSTOMER = Param("customer", "Customer code", "text", lookup="customer")
P_ITEM = Param("item", "Item code", "text", lookup="item")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


# ----------------------------------------------------------------------
# Facts: one row per invoice (or per invoice line); credit memos count negative
# ----------------------------------------------------------------------
async def load_sales(ctx, start, end, lines=False, customer=None):
    flt = [f"CardCode eq '{customer.replace(chr(39), chr(39) * 2)}'"] if customer else None
    inv = await ctx.docs("Invoices", start=start, end=end, lines=lines, filters=flt, tag="A/R invoices")
    crd = await ctx.docs("CreditNotes", start=start, end=end, lines=lines, filters=flt, tag="A/R credit memos")
    amount = await ctx.line_amount_fn()
    facts = []

    for kind, sign, docs in (("invoice", 1, inv), ("credit", -1, crd)):
        for d in docs:
            if customer and d.get("CardCode") != customer:
                continue
            base = {"date": parse_date(d.get("DocDate")), "doc": d.get("DocNum"), "entry": d.get("DocEntry"), "kind": kind,
                    "sign": sign, "customer": d.get("CardCode"), "customer_name": d.get("CardName"),
                    "salesperson": d.get("SalesPersonCode"), "currency": d.get("DocCurrency")}
            if not lines:
                net = num(d.get("DocTotal")) - num(d.get("VatSum"))
                facts.append({**base, "net": sign * net, "total": sign * num(d.get("DocTotal")), "vat": sign * num(d.get("VatSum"))})
                continue
            for ln in d.get("DocumentLines") or []:
                net = amount(d, ln)
                qty = num(ln.get("Quantity"))
                profit = None
                if ln.get("GrossProfit") is not None:
                    profit = sign * num(ln.get("GrossProfit"))
                elif ln.get("GrossBuyPrice") is not None:
                    profit = sign * (net - qty * num(ln.get("GrossBuyPrice")))
                facts.append({**base, "item": ln.get("ItemCode") or NO_ITEM, "item_name": ln.get("ItemDescription"),
                              "qty": sign * qty, "net": sign * net, "profit": profit,
                              "discount": num(ln.get("DiscountPercent")), "warehouse": ln.get("WarehouseCode") or "(none)"})
    return facts


def invoices_only(facts):
    return [f for f in facts if f["kind"] == "invoice"]


def sort_desc(rows, key):
    return sorted(rows, key=lambda r: (-(r[key] or 0), str(r.get("name") or "")))


def auto_grain(s: date, e: date) -> str:
    n = (e - s).days + 1
    return "day" if n <= 35 else "week" if n <= 120 else "month" if n <= 1100 else "quarter"


# ----------------------------------------------------------------------
# 1. Overview
# ----------------------------------------------------------------------
@report("sales.overview", "Sales overview", "sales",
        "Net sales, invoices, credit memos and customers for the period, compared with the previous period and last year, with trend and top customers/items.",
        period="this_year", tags=("kpi", "summary", "revenue", "dashboard"))
async def sales_overview(ctx, out: Out):
    s, e = ctx.start, ctx.end
    ps, pe = previous_period(s, e)
    ys, ye = year_ago(s, e)
    cur = await load_sales(ctx, s, e, lines=True)
    prev = await load_sales(ctx, ps, pe, lines=False)
    last_year = await load_sales(ctx, ys, ye, lines=False)

    def totals(facts):
        net = sum(f["net"] for f in facts)
        inv = [f for f in facts if f["kind"] == "invoice"]
        docs = {f["entry"] for f in inv}
        return net, len(docs), len({f["customer"] for f in inv})

    net, n_inv, n_cust = totals(cur)
    p_net = totals(prev)[0]
    y_net = totals(last_year)[0]
    credits = -sum(f["net"] for f in cur if f["kind"] == "credit")
    invoiced = sum(f["net"] for f in cur if f["kind"] == "invoice")

    out.kpi("Net sales", r2(net), "money", change=change_pct(net, p_net), hint="vs previous period")
    out.kpi("Same period last year", r2(y_net), "money", change=change_pct(net, y_net), hint="change this year vs last year")
    out.kpi("Invoices", n_inv, "int")
    out.kpi("Average invoice", r2(div(invoiced, n_inv)), "money")
    out.kpi("Credit memos", r2(credits), "money", hint=f"{pct(credits, invoiced) or 0}% of invoiced")
    out.kpi("Active customers", n_cust, "int")

    grain = auto_grain(s, e)
    labels = bucket_range(s, e, grain)
    series = defaultdict(float)
    for f in cur:
        series[bucket_key(f["date"], grain)] += f["net"]
    out.chart("line", f"Net sales by {grain}", labels, {"Net sales": [series.get(k, 0) for k in labels]})

    by_cust = defaultdict(float)
    by_item = defaultdict(float)
    names = {}
    for f in cur:
        by_cust[f["customer_name"] or f["customer"]] += f["net"]
        by_item[f["item"]] += f["net"]
        names[f["item"]] = f.get("item_name") or f["item"]
    top_c = sorted(by_cust.items(), key=lambda kv: -kv[1])[:10]
    top_i = sorted(by_item.items(), key=lambda kv: -kv[1])[:10]
    out.chart("hbar", "Top 10 customers", [k for k, _ in top_c], {"Net sales": [v for _, v in top_c]})
    out.chart("hbar", "Top 10 items", [names[k] for k, _ in top_i], {"Net sales": [v for _, v in top_i]})

    out.table("Top customers", [("name", "Customer", "text"), ("net", "Net sales", "money"), ("share", "Share", "pct")],
              [{"name": k, "net": r2(v), "share": pct(v, net)} for k, v in sorted(by_cust.items(), key=lambda kv: -kv[1])[:10]])
    out.note("Net sales = invoices minus credit memos, excluding VAT, in local currency. Cancelled documents are excluded.")


# ----------------------------------------------------------------------
# 2. Trend (with last-year comparison)
# ----------------------------------------------------------------------
@report("sales.trend", "Sales trend", "sales",
        "Net sales over time by day, week, month, quarter or year, with the same period last year alongside.",
        params=[Param("grain", "Group by", "choice", "month", GRAINS), Param("compare", "Compare with last year", "bool", True)],
        period="last_12_months", tags=("trend", "time series", "monthly", "year over year"))
async def sales_trend(ctx, out: Out):
    s, e, grain = ctx.start, ctx.end, ctx.p["grain"] or "month"
    ys, ye = year_ago(s, e)
    cur = await load_sales(ctx, s, e)
    prev = await load_sales(ctx, ys, ye) if ctx.p["compare"] else []

    labels = bucket_range(s, e, grain)
    now, then = defaultdict(float), defaultdict(float)
    count = defaultdict(set)
    credit = defaultdict(float)
    for f in cur:
        k = bucket_key(f["date"], grain)
        now[k] += f["net"]
        if f["kind"] == "invoice":
            count[k].add(f["entry"])
        else:
            credit[k] += -f["net"]
    for f in prev:
        d = f["date"]
        try:
            shifted = d.replace(year=d.year + 1)
        except ValueError:
            shifted = d.replace(year=d.year + 1, day=28)
        then[bucket_key(shifted, grain)] += f["net"]

    rows = [{"period": k, "net": r2(now.get(k, 0)), "invoices": len(count.get(k, ())), "credits": r2(credit.get(k, 0)),
             "last_year": r2(then.get(k, 0)) if ctx.p["compare"] else None,
             "change": change_pct(now.get(k, 0), then.get(k, 0)) if ctx.p["compare"] else None} for k in labels]
    total = sum(now.values())
    series = {"Net sales": [now.get(k, 0) for k in labels]}
    if ctx.p["compare"]:
        series["Last year"] = [then.get(k, 0) for k in labels]
    out.chart("line", f"Net sales by {grain}", labels, series)
    out.kpi("Net sales", r2(total), "money", change=change_pct(total, sum(then.values())) if ctx.p["compare"] else None,
            hint="vs last year" if ctx.p["compare"] else None)
    best = max(rows, key=lambda r: r["net"], default=None)
    if best and best["net"]:
        out.kpi("Best period", best["period"], "text", hint=f"{best['net']:,.0f}")
    out.table("Sales by period", [("period", "Period", "text"), ("net", "Net sales", "money"), ("invoices", "Invoices", "int"),
                                  ("credits", "Credit memos", "money"), ("last_year", "Same period last year", "money"),
                                  ("change", "Change", "pct")], rows,
              total={"period": "Total", "net": r2(total), "invoices": sum(r["invoices"] for r in rows),
                     "credits": r2(sum(r["credits"] for r in rows))})


# ----------------------------------------------------------------------
# 3. Sales by dimension (customer, item, group, salesperson, region, warehouse, currency)
# ----------------------------------------------------------------------
async def _masters(ctx, need):
    m = {}
    if "items" in need:
        m["items"] = await ctx.lookup("Items", "ItemCode", "ItemCode,ItemName,ItemsGroupCode")
        m["item_groups"] = await ctx.lookup("ItemGroups", "Number", "Number,GroupName")
    if "partners" in need:
        m["partners"] = await ctx.lookup("BusinessPartners", "CardCode", "CardCode,CardName,GroupCode,Country,City",
                                         filter="CardType eq 'cCustomer'")
        m["bp_groups"] = await ctx.lookup("BusinessPartnerGroups", "Code", "Code,Name")
    if "people" in need:
        m["people"] = await ctx.lookup("SalesPersons", "SalesEmployeeCode", "SalesEmployeeCode,SalesEmployeeName")
    return m


def _dim_customer(f, m):
    return f["customer"] or "(none)", f["customer_name"] or f["customer"]


def _dim_item(f, m):
    return f["item"], f.get("item_name") or (m.get("items", {}).get(f["item"], {}) or {}).get("ItemName")


def _dim_item_group(f, m):
    it = m["items"].get(f["item"])
    code = it.get("ItemsGroupCode") if it else None
    name = m["item_groups"].get(str(code), {}).get("GroupName") if code is not None else None
    return str(code if code is not None else "(none)"), name or ("(no item group)" if code is None else f"Group {code}")


def _dim_cust_group(f, m):
    bp = m["partners"].get(f["customer"])
    code = bp.get("GroupCode") if bp else None
    name = m["bp_groups"].get(str(code), {}).get("Name") if code is not None else None
    return str(code if code is not None else "(none)"), name or ("(no group)" if code is None else f"Group {code}")


def _dim_salesperson(f, m):
    code = f["salesperson"]
    if code in (None, -1, "-1"):
        return "(none)", "(no salesperson)"
    return str(code), m["people"].get(str(code), {}).get("SalesEmployeeName") or f"Salesperson {code}"


def _dim_region(f, m):
    bp = m["partners"].get(f["customer"]) or {}
    c = bp.get("Country") or "(unknown)"
    return c, c


def _dim_warehouse(f, m):
    return f["warehouse"], f["warehouse"]


def _dim_currency(f, m):
    c = f.get("currency") or "(local)"
    return c, c


DIMENSIONS = [
    # id, title, what, label, level ('doc'|'line'), needs, fn
    ("customer", "Sales by customer", "Net sales, invoices, credits and share for every customer.", "Customer", "doc", set(), _dim_customer),
    ("item", "Sales by item", "Quantity, net sales and average selling price for every item.", "Item", "line", {"items"}, _dim_item),
    ("item_group", "Sales by item group", "Net sales and quantity per item group.", "Item group", "line", {"items"}, _dim_item_group),
    ("customer_group", "Sales by customer group", "Net sales per customer group.", "Customer group", "doc", {"partners"}, _dim_cust_group),
    ("salesperson", "Sales by salesperson", "Net sales and invoices per sales employee.", "Salesperson", "doc", {"people"}, _dim_salesperson),
    ("region", "Sales by country / region", "Net sales per customer country.", "Country", "doc", {"partners"}, _dim_region),
    ("warehouse", "Sales by warehouse", "Net sales and quantity shipped from each warehouse.", "Warehouse", "line", set(), _dim_warehouse),
    ("currency", "Sales by currency", "Net sales (local currency) by document currency.", "Currency", "doc", set(), _dim_currency),
]


def _make_dimension_report(dim_id, title, what, label, level, needs, fn):
    @report(f"sales.by_{dim_id}", title, "sales", what, params=[P_TOP], period="this_year",
            tags=("revenue", "ranking", dim_id.replace("_", " ")))
    async def run(ctx, out: Out):
        lines = level == "line"
        facts = await load_sales(ctx, ctx.start, ctx.end, lines=lines)
        m = await _masters(ctx, needs | ({"items"} if dim_id == "item_group" else set()))
        groups = defaultdict(lambda: {"name": None, "net": 0.0, "invoices": set(), "credits": 0.0, "qty": 0.0, "last": None,
                                      "customers": set()})
        for f in facts:
            key, name = fn(f, m)
            g = groups[key]
            g["name"] = g["name"] or name
            g["net"] += f["net"]
            if f["kind"] == "invoice":
                g["invoices"].add(f["entry"])
                g["customers"].add(f["customer"])
                if f["date"] and (g["last"] is None or f["date"] > g["last"]):
                    g["last"] = f["date"]
            else:
                g["credits"] += -f["net"]
            g["qty"] += f.get("qty", 0)

        total = sum(g["net"] for g in groups.values())
        rows = [{"code": k, "name": g["name"] or k, "net": r2(g["net"]), "share": pct(g["net"], total),
                 "invoices": len(g["invoices"]), "credits": r2(g["credits"]), "qty": round(g["qty"], 4),
                 "avg": r2(div(g["net"], g["qty"])) if lines else r2(div(g["net"], len(g["invoices"]))),
                 "customers": len(g["customers"]), "last": g["last"].isoformat() if g["last"] else None}
                for k, g in groups.items()]
        rows = sort_desc(rows, "net")

        out.kpi("Net sales", r2(total), "money")
        out.kpi(f"{label}s with sales" if not label.endswith("y") else "Countries with sales", len(rows), "int")
        if rows:
            out.kpi(f"Top {label.lower()}", rows[0]["name"], "text", hint=f"{rows[0]['share'] or 0}% of sales")
        top_chart(out, f"Top {label.lower()}s by net sales" if dim_id != "region" else "Top countries by net sales",
                  rows, "name", "net", n=10)
        if 1 < len(rows) <= 8:
            out.chart("doughnut", "Share of net sales", [r["name"] for r in rows], {"Net sales": [r["net"] for r in rows]})

        cols = [("name", label, "text"), ("net", "Net sales", "money"), ("share", "Share", "pct"), ("invoices", "Invoices", "int"),
                ("credits", "Credit memos", "money")]
        if lines:
            cols += [("qty", "Quantity", "num"), ("avg", "Avg price", "money")]
        else:
            cols += [("avg", "Avg invoice", "money")]
        if dim_id != "customer":
            cols.append(("customers", "Customers", "int"))
        cols.append(("last", "Last invoice", "date"))
        shown = rows[: ctx.p["top"]] if ctx.p["top"] and dim_id in ("customer", "item") else rows
        out.table(title, cols, shown, total={"name": "Total", "net": r2(total)},
                  note=f"Top {len(shown)} of {len(rows)}." if len(shown) < len(rows) else None)
        if dim_id in ("customer", "item"):
            out.drill("sales_invoice", param="partner" if dim_id == "customer" else "item", label="Show invoices")
        out.note("Net of VAT, credit memos subtracted, local currency. Line-level reports use line totals (before header discounts).")
    return run


for _d in DIMENSIONS:
    _make_dimension_report(*_d)


# ----------------------------------------------------------------------
# 4. Pareto / ABC
# ----------------------------------------------------------------------
def _pareto_report(rid, title, what, label, key_fn, lines):
    @report(rid, title, "sales", what, period="last_12_months", tags=("abc", "pareto", "80/20", "concentration"))
    async def run(ctx, out: Out):
        facts = await load_sales(ctx, ctx.start, ctx.end, lines=lines)
        g = defaultdict(lambda: {"name": None, "net": 0.0})
        for f in facts:
            k, n = key_fn(f)
            g[k]["name"] = g[k]["name"] or n
            g[k]["net"] += f["net"]
        rows = pareto([{"code": k, "name": v["name"] or k, "net": r2(v["net"])} for k, v in g.items() if v["net"] > 0], "net")
        for i, r in enumerate(rows, 1):
            r["rank"] = i
        a = [r for r in rows if r["abc"] == "A"]
        total = sum(r["net"] for r in rows)
        out.kpi(f"{label}s", len(rows), "int")
        out.kpi(f"Class A {label.lower()}s", len(a), "int", hint=f"{pct(sum(r['net'] for r in a), total) or 0}% of sales")
        out.kpi("Net sales", r2(total), "money")
        out.chart("line", "Cumulative share of sales (by rank)", [r["rank"] for r in rows[:100]],
                  {"Cumulative %": [r["cumulative_pct"] for r in rows[:100]]}, unit="%")
        top_chart(out, f"Top {label.lower()}s", rows, "name", "net", n=10)
        out.table(title, [("rank", "#", "int"), ("name", label, "text"), ("net", "Net sales", "money"), ("share_pct", "Share", "pct"),
                          ("cumulative_pct", "Cumulative", "pct"), ("abc", "Class", "text")], rows)
        out.drill("sales_invoice", param="partner" if label == "Customer" else "item", label="Show invoices")
        out.note("Class A = the customers/items that make up the first 80 % of sales, B the next 15 %, C the last 5 %.")
    return run


_pareto_report("sales.pareto_customers", "Customer ABC (Pareto) analysis", "Which customers generate 80 % of your sales.",
               "Customer", lambda f: (f["customer"], f["customer_name"]), False)
_pareto_report("sales.pareto_items", "Item ABC (Pareto) analysis", "Which items generate 80 % of your sales.",
               "Item", lambda f: (f["item"], f.get("item_name")), True)


# ----------------------------------------------------------------------
# 5. Margin
# ----------------------------------------------------------------------
def _margin_report(rid, title, label, key_fn):
    @report(rid, title, "sales", f"Revenue, cost and gross profit by {label.lower()}, using SAP's own line gross profit.",
            params=[P_TOP], period="this_year", tags=("margin", "profit", "profitability", "gross profit"))
    async def run(ctx, out: Out):
        facts = [f for f in await load_sales(ctx, ctx.start, ctx.end, lines=True) if f["profit"] is not None]
        g = defaultdict(lambda: {"name": None, "rev": 0.0, "profit": 0.0, "qty": 0.0})
        for f in facts:
            k, n = key_fn(f)
            g[k]["name"] = g[k]["name"] or n
            g[k]["rev"] += f["net"]
            g[k]["profit"] += f["profit"]
            g[k]["qty"] += f["qty"]
        rows = [{"code": k, "name": v["name"] or k, "revenue": r2(v["rev"]), "cost": r2(v["rev"] - v["profit"]),
                 "profit": r2(v["profit"]), "margin": pct(v["profit"], v["rev"]), "qty": round(v["qty"], 4)} for k, v in g.items()]
        rows = sorted(rows, key=lambda r: -(r["profit"] or 0))
        rev = sum(r["revenue"] for r in rows)
        prof = sum(r["profit"] for r in rows)
        if not rows:
            out.note("SAP returned no gross-profit figures for these documents. Gross profit needs item cost to be maintained in SAP.")
        out.kpi("Revenue", r2(rev), "money")
        out.kpi("Gross profit", r2(prof), "money")
        out.kpi("Gross margin", pct(prof, rev), "pct")
        top_chart(out, f"Gross profit by {label.lower()} (top 10)", rows, "name", "profit", n=10)
        low = sorted([r for r in rows if r["revenue"] and r["revenue"] > 0], key=lambda r: r["margin"] if r["margin"] is not None else 0)[:10]
        top_chart(out, "Lowest margin %", low, "name", "margin", n=10)
        out.table(title, [("name", label, "text"), ("revenue", "Revenue", "money"), ("cost", "Cost", "money"),
                          ("profit", "Gross profit", "money"), ("margin", "Margin", "pct"), ("qty", "Quantity", "num")],
                  rows[: ctx.p["top"]], total={"name": "Total", "revenue": r2(rev), "profit": r2(prof), "margin": pct(prof, rev)})
        out.drill("sales_invoice", param="partner" if label == "Customer" else "item", label="Show invoices")
    return run


_margin_report("sales.margin_by_item", "Gross margin by item", "Item", lambda f: (f["item"], f.get("item_name")))
_margin_report("sales.margin_by_customer", "Gross margin by customer", "Customer", lambda f: (f["customer"], f["customer_name"]))


# ----------------------------------------------------------------------
# 6. Discounts
# ----------------------------------------------------------------------
@report("sales.discounts", "Discount analysis", "sales",
        "How much discount was given, to whom and on which items (line discount percentages).",
        params=[P_TOP], period="this_year", tags=("discount", "pricing", "leakage"))
async def sales_discounts(ctx, out: Out):
    facts = invoices_only(await load_sales(ctx, ctx.start, ctx.end, lines=True))
    disc = [f for f in facts if f["discount"] > 0 and f["discount"] < 100]
    for f in disc:
        gross = f["net"] / (1 - f["discount"] / 100)
        f["disc_value"] = gross - f["net"]
    total_net = sum(f["net"] for f in facts)
    dv = sum(f["disc_value"] for f in disc)
    out.kpi("Discount given", r2(dv), "money", hint=f"{pct(dv, total_net + dv) or 0}% of list value")
    out.kpi("Discounted lines", len(disc), "int", hint=f"of {len(facts)} lines")
    out.kpi("Average discount", r2(div(sum(f['discount'] for f in disc), len(disc))), "pct")

    for label, keyfn, namefn, cid in (("Customer", lambda f: f["customer"], lambda f: f["customer_name"], "c"),
                                      ("Item", lambda f: f["item"], lambda f: f.get("item_name"), "i")):
        g = defaultdict(lambda: {"name": None, "n": 0, "disc": 0.0, "dv": 0.0, "net": 0.0})
        for f in disc:
            x = g[keyfn(f)]
            x["name"] = x["name"] or namefn(f)
            x["n"] += 1
            x["disc"] += f["discount"]
            x["dv"] += f["disc_value"]
            x["net"] += f["net"]
        rows = sorted(({"name": v["name"] or k, "lines": v["n"], "avg": r2(v["disc"] / v["n"]), "value": r2(v["dv"]),
                        "net": r2(v["net"])} for k, v in g.items()), key=lambda r: -r["value"])
        top_chart(out, f"Discount given, top {label.lower()}s", rows, "name", "value", n=10)
        out.table(f"Discounts by {label.lower()}", [("name", label, "text"), ("lines", "Discounted lines", "int"),
                                                     ("avg", "Avg discount %", "pct"), ("value", "Discount value", "money"),
                                                     ("net", "Net sales on those lines", "money")], rows[: ctx.p["top"]])


# ----------------------------------------------------------------------
# 7. Weekday / seasonality
# ----------------------------------------------------------------------
@report("sales.seasonality", "Sales by weekday and month", "sales",
        "When do customers buy? Net sales by day of the week and by calendar month.",
        period="last_12_months", tags=("weekday", "seasonality", "pattern"))
async def sales_seasonality(ctx, out: Out):
    facts = [f for f in await load_sales(ctx, ctx.start, ctx.end) if f["date"]]
    wd = defaultdict(lambda: {"net": 0.0, "docs": set()})
    mo = defaultdict(float)
    for f in facts:
        wd[f["date"].weekday()]["net"] += f["net"]
        if f["kind"] == "invoice":
            wd[f["date"].weekday()]["docs"].add(f["entry"])
        mo[f["date"].month] += f["net"]
    total = sum(v["net"] for v in wd.values())
    rows = [{"day": WEEKDAYS[i], "net": r2(wd[i]["net"]), "invoices": len(wd[i]["docs"]), "share": pct(wd[i]["net"], total)}
            for i in range(7)]
    out.chart("bar", "Net sales by weekday", WEEKDAYS, {"Net sales": [wd[i]["net"] for i in range(7)]})
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    out.chart("bar", "Net sales by calendar month", months, {"Net sales": [mo.get(i, 0) for i in range(1, 13)]})
    best = max(rows, key=lambda r: r["net"], default=None)
    if best and best["net"]:
        out.kpi("Strongest weekday", best["day"], "text", hint=f"{best['share']}% of sales")
    out.kpi("Net sales", r2(total), "money")
    out.table("By weekday", [("day", "Weekday", "text"), ("net", "Net sales", "money"), ("invoices", "Invoices", "int"),
                             ("share", "Share", "pct")], rows)
    out.table("By calendar month", [("month", "Month", "text"), ("net", "Net sales", "money")],
              [{"month": months[i - 1], "net": r2(mo.get(i, 0))} for i in range(1, 13)])


# ----------------------------------------------------------------------
# 8. New vs returning, lost customers
# ----------------------------------------------------------------------
@report("sales.new_vs_returning", "New vs returning customers", "sales",
        "How much of the period's sales came from customers who bought for the first time, compared with existing ones.",
        params=[Param("lookback", "Look back (months)", "int", 24, minimum=3, maximum=60)],
        period="this_year", tags=("customers", "acquisition", "retention", "new customers"))
async def sales_new_vs_returning(ctx, out: Out):
    s, e = ctx.start, ctx.end
    back = s - timedelta(days=int(ctx.p["lookback"] * 30.4))
    facts = invoices_only(await load_sales(ctx, back, e))
    first = {}
    for f in facts:
        c = f["customer"]
        if f["date"] and (c not in first or f["date"] < first[c]):
            first[c] = f["date"]
    cur = [f for f in facts if f["date"] and f["date"] >= s]
    g = defaultdict(lambda: {"name": None, "net": 0.0, "n": set()})
    for f in cur:
        x = g[f["customer"]]
        x["name"] = f["customer_name"]
        x["net"] += f["net"]
        x["n"].add(f["entry"])
    new = {c for c in g if first.get(c) and first[c] >= s}
    ret = set(g) - new
    rev_new = sum(g[c]["net"] for c in new)
    rev_ret = sum(g[c]["net"] for c in ret)
    out.kpi("New customers", len(new), "int")
    out.kpi("Returning customers", len(ret), "int")
    out.kpi("Sales from new customers", r2(rev_new), "money", hint=f"{pct(rev_new, rev_new + rev_ret) or 0}% of sales")
    out.kpi("Sales from returning customers", r2(rev_ret), "money")
    out.chart("doughnut", "Sales: new vs returning", ["New customers", "Returning customers"], {"Net sales": [rev_new, rev_ret]})
    grain = auto_grain(s, e)
    labels = bucket_range(s, e, grain)
    nb, rb = defaultdict(float), defaultdict(float)
    for f in cur:
        (nb if f["customer"] in new else rb)[bucket_key(f["date"], grain)] += f["net"]
    out.chart("bar", f"Sales by {grain}: new vs returning", labels, {"New": [nb.get(k, 0) for k in labels], "Returning": [rb.get(k, 0) for k in labels]})
    out.table("New customers in the period", [("name", "Customer", "text"), ("first", "First invoice", "date"),
                                              ("net", "Net sales", "money"), ("invoices", "Invoices", "int")],
              sorted(({"name": g[c]["name"] or c, "first": first[c].isoformat(), "net": r2(g[c]["net"]), "invoices": len(g[c]["n"])}
                      for c in new), key=lambda r: -r["net"]))
    out.note(f"A customer counts as new when their first invoice within the last {ctx.p['lookback']} months falls in the period.")


@report("sales.lost_customers", "Lapsed customers (no recent purchases)", "sales",
        "Customers who bought before but have not been invoiced for the last N days: your win-back list.",
        params=[Param("days", "No purchase for (days)", "int", 90, minimum=14, maximum=730), P_TOP],
        tags=("churn", "inactive", "win back", "lost customers", "dormant"))
async def sales_lost_customers(ctx, out: Out):
    days = ctx.p["days"]
    cut = ctx.today - timedelta(days=days)
    facts = invoices_only(await load_sales(ctx, cut - timedelta(days=2 * days), ctx.today))
    before, recent = defaultdict(lambda: {"name": None, "net": 0.0, "n": set(), "last": None}), set()
    for f in facts:
        if not f["date"]:
            continue
        if f["date"] > cut:
            recent.add(f["customer"])
        else:
            x = before[f["customer"]]
            x["name"] = f["customer_name"]
            x["net"] += f["net"]
            x["n"].add(f["entry"])
            if x["last"] is None or f["date"] > x["last"]:
                x["last"] = f["date"]
    lost = [{"name": v["name"] or c, "code": c, "last": v["last"].isoformat(), "days": (ctx.today - v["last"]).days,
             "net": r2(v["net"]), "invoices": len(v["n"])} for c, v in before.items() if c not in recent]
    lost.sort(key=lambda r: -r["net"])
    out.kpi("Lapsed customers", len(lost), "int", hint=f"no invoice in {days} days")
    out.kpi("Sales they used to bring", r2(sum(r["net"] for r in lost)), "money", hint=f"in the {days} days before")
    top_chart(out, "Biggest lapsed customers", lost, "name", "net", n=10)
    out.table("Lapsed customers", [("name", "Customer", "text"), ("code", "Code", "text"), ("last", "Last invoice", "date"),
                                   ("days", "Days since", "days"), ("net", f"Sales in prior {days} days", "money"),
                                   ("invoices", "Invoices", "int")], lost[: ctx.p["top"]])


# ----------------------------------------------------------------------
# 9. Item price trend
# ----------------------------------------------------------------------
@report("sales.item_price_trend", "Item selling price trend", "sales",
        "Average selling price of one item over time, with the lowest and highest price charged.",
        params=[Param("item", "Item code", "text", lookup="item", required=True)], period="last_12_months",
        tags=("price", "pricing", "price history"))
async def sales_item_price_trend(ctx, out: Out):
    item = ctx.p["item"]
    facts = [f for f in invoices_only(await load_sales(ctx, ctx.start, ctx.end, lines=True)) if f["item"] == item and f["qty"]]
    g = defaultdict(lambda: {"qty": 0.0, "net": 0.0, "min": None, "max": None})
    for f in facts:
        price = f["net"] / f["qty"]
        x = g[bucket_key(f["date"], "month")]
        x["qty"] += f["qty"]
        x["net"] += f["net"]
        x["min"] = price if x["min"] is None else min(x["min"], price)
        x["max"] = price if x["max"] is None else max(x["max"], price)
    labels = sorted(g)
    rows = [{"month": k, "qty": round(g[k]["qty"], 4), "avg": r2(g[k]["net"] / g[k]["qty"]), "min": r2(g[k]["min"]),
             "max": r2(g[k]["max"]), "net": r2(g[k]["net"])} for k in labels]
    if not rows:
        out.note(f"No invoices for item {item} in this period.")
    else:
        prices = [f["net"] / f["qty"] for f in facts]
        out.kpi("Average price", r2(sum(f["net"] for f in facts) / sum(f["qty"] for f in facts)), "money")
        out.kpi("Lowest price", r2(min(prices)), "money")
        out.kpi("Highest price", r2(max(prices)), "money")
        out.kpi("Quantity sold", round(sum(f["qty"] for f in facts), 4), "num")
    out.chart("line", f"Average price of {item}", labels, {"Average": [r["avg"] for r in rows], "Lowest": [r["min"] for r in rows],
                                                          "Highest": [r["max"] for r in rows]})
    out.table("Price by month", [("month", "Month", "text"), ("qty", "Quantity", "num"), ("avg", "Avg price", "money"),
                                 ("min", "Lowest", "money"), ("max", "Highest", "money"), ("net", "Net sales", "money")], rows)


# ----------------------------------------------------------------------
# 10. Order book (backlog), quotation conversion, fulfilment
# ----------------------------------------------------------------------
def _open_lines(doc):
    """[(line, open_qty, open_value)] of a sales/purchase order's open lines."""
    out = []
    for ln in doc.get("DocumentLines") or []:
        if str(ln.get("LineStatus")) == "bost_Close":
            continue
        qty = num(ln.get("Quantity"))
        open_qty = num(ln.get("RemainingOpenQuantity"), None) if ln.get("RemainingOpenQuantity") is not None else (
            num(ln.get("OpenQuantity"), None) if ln.get("OpenQuantity") is not None else qty)
        if open_qty is None or open_qty <= 0:
            continue
        value = num(ln.get("LineTotal")) * (open_qty / qty if qty else 1)
        out.append((ln, open_qty, value))
    return out


def _backlog(ctx, out: Out, orders, *, partner_label, entity_label):
    rows, by_partner, by_month = [], defaultdict(lambda: {"name": None, "orders": 0, "value": 0.0, "late_value": 0.0, "oldest": None}), defaultdict(float)
    for d in orders:
        ol = _open_lines(d)
        if not ol:
            continue
        value = sum(v for _, _, v in ol)
        due = parse_date(d.get("DocDueDate"))
        late = (ctx.today - due).days if due and due < ctx.today else 0
        rows.append({"doc": d.get("DocNum"), "partner": d.get("CardName") or d.get("CardCode"), "date": d.get("DocDate"),
                     "due": d.get("DocDueDate"), "late": late, "lines": len(ol), "value": r2(value)})
        p = by_partner[d.get("CardCode")]
        p["name"] = d.get("CardName") or d.get("CardCode")
        p["orders"] += 1
        p["value"] += value
        if late:
            p["late_value"] += value
        if due and (p["oldest"] is None or due < p["oldest"]):
            p["oldest"] = due
        by_month[bucket_key(due, "month") if due else "(no due date)"] += value
    total = sum(r["value"] for r in rows)
    late_rows = [r for r in rows if r["late"]]
    out.kpi(f"Open {entity_label}", len(rows), "int")
    out.kpi("Open value", r2(total), "money")
    out.kpi("Overdue", len(late_rows), "int", hint=f"{r2(sum(r['value'] for r in late_rows)):,} past due date")
    out.kpi("Oldest overdue (days)", max((r["late"] for r in rows), default=0), "days")
    plist = sorted(({"name": v["name"], "orders": v["orders"], "value": r2(v["value"]), "late": r2(v["late_value"]),
                     "oldest": v["oldest"].isoformat() if v["oldest"] else None} for v in by_partner.values()), key=lambda r: -r["value"])
    top_chart(out, f"Open value by {partner_label.lower()}", plist, "name", "value", n=10)
    months = sorted(by_month)
    out.chart("bar", "Open value by due month", months, {"Open value": [by_month[m] for m in months]})
    out.table(f"By {partner_label.lower()}", [("name", partner_label, "text"), ("orders", "Open orders", "int"), ("value", "Open value", "money"),
                                              ("late", "Overdue value", "money"), ("oldest", "Oldest due", "date")], plist)
    out.table(f"Open {entity_label}", [("doc", "Order no.", "int"), ("partner", partner_label, "text"), ("date", "Order date", "date"),
                                       ("due", "Due date", "date"), ("late", "Days late", "days"), ("lines", "Open lines", "int"),
                                       ("value", "Open value", "money")], sorted(rows, key=lambda r: (-r["late"], -r["value"])))
    out.note("Open value = value of the quantity still to be delivered on lines that are not closed.")


@report("sales.order_backlog", "Open sales orders (order book)", "sales",
        "Everything customers have ordered that is not yet delivered, by customer and due month, with what is overdue.",
        tags=("backlog", "open orders", "order book", "overdue orders", "undelivered"))
async def sales_order_backlog(ctx, out: Out):
    orders = await ctx.docs("Orders", status="open", lines=True, tag="open sales orders")
    _backlog(ctx, out, orders, partner_label="Customer", entity_label="sales orders")


@report("sales.quotation_conversion", "Quotation conversion", "sales",
        "How many sales quotations turned into sales orders, by month and by customer.",
        period="last_12_months", tags=("quotes", "win rate", "conversion", "pipeline"))
async def sales_quotation_conversion(ctx, out: Out):
    quotes = await ctx.docs("Quotations", start=ctx.start, end=ctx.end, tag="sales quotations")
    orders = await ctx.docs("Orders", start=ctx.start, end=ctx.today, lines=True, select="DocEntry,DocDate,Cancelled,DocumentLines", tag="sales orders")
    based = {num(ln.get("BaseEntry")) for o in orders for ln in o.get("DocumentLines") or []
             if str(ln.get("BaseType")) == "23" and ln.get("BaseEntry") is not None}
    conv = [q for q in quotes if float(q.get("DocEntry") or -1) in based]
    value = sum(num(q.get("DocTotal")) for q in quotes)
    cval = sum(num(q.get("DocTotal")) for q in conv)
    still_open = [q for q in quotes if str(q.get("DocumentStatus")) == "bost_Open" and q not in conv]
    out.kpi("Quotations", len(quotes), "int", hint=f"{value:,.0f} total")
    out.kpi("Converted to orders", len(conv), "int", hint=f"{cval:,.0f}")
    out.kpi("Conversion rate", pct(len(conv), len(quotes)), "pct")
    out.kpi("Value conversion", pct(cval, value), "pct")
    out.kpi("Still open", len(still_open), "int", hint=f"{sum(num(q.get('DocTotal')) for q in still_open):,.0f} pipeline")

    def build(keyfn, namefn):
        g = defaultdict(lambda: {"name": None, "n": 0, "c": 0, "v": 0.0, "cv": 0.0})
        for q in quotes:
            x = g[keyfn(q)]
            x["name"] = x["name"] or namefn(q)
            x["n"] += 1
            x["v"] += num(q.get("DocTotal"))
            if q in conv:
                x["c"] += 1
                x["cv"] += num(q.get("DocTotal"))
        return g

    gm = build(lambda q: bucket_key(q.get("DocDate"), "month"), lambda q: bucket_key(q.get("DocDate"), "month"))
    months = sorted(gm)
    out.chart("bar", "Quotations vs converted, by month", months, {"Quotations": [gm[m]["n"] for m in months], "Converted": [gm[m]["c"] for m in months]})
    out.table("By month", [("name", "Month", "text"), ("n", "Quotations", "int"), ("c", "Converted", "int"), ("rate", "Rate", "pct"),
                           ("v", "Quoted value", "money"), ("cv", "Converted value", "money")],
              [{**gm[m], "rate": pct(gm[m]["c"], gm[m]["n"]), "v": r2(gm[m]["v"]), "cv": r2(gm[m]["cv"])} for m in months])
    gc = build(lambda q: q.get("CardCode"), lambda q: q.get("CardName"))
    out.table("By customer", [("name", "Customer", "text"), ("n", "Quotations", "int"), ("c", "Converted", "int"), ("rate", "Rate", "pct"),
                              ("v", "Quoted value", "money"), ("cv", "Converted value", "money")],
              sorted(({**v, "name": v["name"] or k, "rate": pct(v["c"], v["n"]), "v": r2(v["v"]), "cv": r2(v["cv"])} for k, v in gc.items()),
                     key=lambda r: -r["v"])[:50])
    out.note("A quotation counts as converted when a sales order line in the period was copied from it.")


@report("sales.delivery_performance", "On-time delivery performance", "sales",
        "Were deliveries made on or before the sales order due date? On-time rate, average days late, by month and customer.",
        period="last_12_months", tags=("otif", "on time", "fulfilment", "service level", "late deliveries"))
async def sales_delivery_performance(ctx, out: Out):
    s = ctx.start
    deliveries = await ctx.docs("DeliveryNotes", start=ctx.start, end=ctx.end, lines=True, tag="deliveries")
    orders = await ctx.docs("Orders", start=s - timedelta(days=365), end=ctx.end, select="DocEntry,DocNum,DocDueDate,Cancelled", tag="sales orders")
    due = {num(o.get("DocEntry")): (o.get("DocDueDate"), o.get("DocNum")) for o in orders}
    rows = []
    for d in deliveries:
        base = next((ln for ln in d.get("DocumentLines") or [] if str(ln.get("BaseType")) == "17" and ln.get("BaseEntry") is not None), None)
        if not base or num(base.get("BaseEntry")) not in due:
            continue
        due_date, order_no = due[num(base.get("BaseEntry"))]
        dd, dr = parse_date(d.get("DocDate")), parse_date(due_date)
        if not dd or not dr:
            continue
        rows.append({"delivery": d.get("DocNum"), "order": order_no, "customer": d.get("CardName") or d.get("CardCode"),
                     "due": dr.isoformat(), "delivered": dd.isoformat(), "late": max(0, (dd - dr).days), "on_time": dd <= dr,
                     "month": bucket_key(dd, "month")})
    n = len(rows)
    on = sum(1 for r in rows if r["on_time"])
    late = [r for r in rows if not r["on_time"]]
    out.kpi("Deliveries linked to orders", n, "int", hint=f"of {len(deliveries)} deliveries")
    out.kpi("On-time rate", pct(on, n), "pct")
    out.kpi("Late deliveries", len(late), "int")
    out.kpi("Average days late", r2(div(sum(r["late"] for r in late), len(late))), "days")
    gm = group(rows, lambda r: r["month"])
    months = sorted(gm)
    out.chart("line", "On-time rate by month", months, {"On-time %": [pct(sum(1 for r in gm[m] if r["on_time"]), len(gm[m])) for m in months]}, unit="%")
    gc = group(rows, lambda r: r["customer"])
    crow = sorted(({"name": k, "n": len(v), "on": sum(1 for r in v if r["on_time"]), "rate": pct(sum(1 for r in v if r["on_time"]), len(v)),
                    "avg": r2(div(sum(r["late"] for r in v if not r["on_time"]), sum(1 for r in v if not r["on_time"])))}
                   for k, v in gc.items()), key=lambda r: (r["rate"] if r["rate"] is not None else 101))
    out.table("By customer", [("name", "Customer", "text"), ("n", "Deliveries", "int"), ("on", "On time", "int"), ("rate", "On-time %", "pct"),
                              ("avg", "Avg days late", "days")], crow)
    out.table("Late deliveries", [("delivery", "Delivery", "int"), ("order", "Order", "int"), ("customer", "Customer", "text"),
                                  ("due", "Due", "date"), ("delivered", "Delivered", "date"), ("late", "Days late", "days")],
              sorted(late, key=lambda r: -r["late"])[:200])
    out.note("Based on the first order line each delivery was copied from; deliveries not created from an order are not measured.")


# ----------------------------------------------------------------------
# 11. Returns and credit memos
# ----------------------------------------------------------------------
@report("sales.returns_analysis", "Returns and credit memos", "sales",
        "Customer returns and credit memos by item and customer, as a share of what was sold.",
        params=[P_TOP], period="this_year", tags=("returns", "credit notes", "quality", "refunds"))
async def sales_returns(ctx, out: Out):
    s, e = ctx.start, ctx.end
    facts = await load_sales(ctx, s, e, lines=True)
    returns = await ctx.docs("Returns", start=s, end=e, lines=True, tag="sales returns")
    amount = await ctx.line_amount_fn()
    sold = defaultdict(float)
    sold_val = 0.0
    for f in facts:
        if f["kind"] == "invoice":
            sold[f["item"]] += f["qty"]
            sold_val += f["net"]
    cred = [f for f in facts if f["kind"] == "credit"]
    g = defaultdict(lambda: {"name": None, "qty": 0.0, "value": 0.0, "docs": set()})
    for f in cred:
        x = g[f["item"]]
        x["name"] = x["name"] or f.get("item_name")
        x["qty"] += -f["qty"]
        x["value"] += -f["net"]
        x["docs"].add(f["entry"])
    ret_qty = defaultdict(float)
    ret_val = 0.0
    for d in returns:
        for ln in d.get("DocumentLines") or []:
            ret_qty[ln.get("ItemCode") or NO_ITEM] += num(ln.get("Quantity"))
            ret_val += amount(d, ln)
    cvalue = sum(x["value"] for x in g.values())
    out.kpi("Credit memos", r2(cvalue), "money", hint=f"{pct(cvalue, sold_val) or 0}% of invoiced")
    out.kpi("Returned goods (returns docs)", r2(ret_val), "money")
    out.kpi("Credit memo documents", len({f["entry"] for f in cred}), "int")
    rows = sorted(({"name": v["name"] or k, "code": k, "qty": round(v["qty"], 4), "value": r2(v["value"]), "docs": len(v["docs"]),
                    "sold": round(sold.get(k, 0), 4), "rate": pct(v["qty"], sold.get(k, 0)), "returned": round(ret_qty.get(k, 0), 4)}
                   for k, v in g.items()), key=lambda r: -r["value"])
    top_chart(out, "Credit memo value by item (top 10)", rows, "name", "value", n=10)
    out.table("By item", [("name", "Item", "text"), ("code", "Code", "text"), ("qty", "Credited qty", "num"), ("value", "Credit value", "money"),
                          ("sold", "Qty sold", "num"), ("rate", "Credit rate (qty)", "pct"), ("returned", "Qty on return docs", "num")],
              rows[: ctx.p["top"]])
    gc = defaultdict(lambda: {"name": None, "value": 0.0})
    sc = defaultdict(float)
    for f in facts:
        if f["kind"] == "credit":
            gc[f["customer"]]["name"] = f["customer_name"]
            gc[f["customer"]]["value"] += -f["net"]
        else:
            sc[f["customer"]] += f["net"]
    crow = sorted(({"name": v["name"] or k, "value": r2(v["value"]), "sales": r2(sc.get(k, 0)), "rate": pct(v["value"], sc.get(k, 0))}
                   for k, v in gc.items()), key=lambda r: -r["value"])
    out.table("By customer", [("name", "Customer", "text"), ("value", "Credit value", "money"), ("sales", "Invoiced", "money"),
                              ("rate", "Credit %", "pct")], crow[: ctx.p["top"]])


# ----------------------------------------------------------------------
# 12. Top movers
# ----------------------------------------------------------------------
@report("sales.top_movers", "Growing and declining items", "sales",
        "Which items grew or fell the most compared with the previous period of the same length.",
        params=[Param("top", "Rows per list", "int", 15, minimum=5, maximum=100)], period="last_90_days",
        tags=("growth", "decline", "movers", "trending", "change"))
async def sales_top_movers(ctx, out: Out):
    s, e = ctx.start, ctx.end
    ps, pe = previous_period(s, e)
    cur = await load_sales(ctx, s, e, lines=True)
    prev = await load_sales(ctx, ps, pe, lines=True)
    a, b, names = defaultdict(float), defaultdict(float), {}
    for f in cur:
        a[f["item"]] += f["net"]
        names[f["item"]] = f.get("item_name") or f["item"]
    for f in prev:
        b[f["item"]] += f["net"]
        names.setdefault(f["item"], f.get("item_name") or f["item"])
    rows = [{"name": names[k], "code": k, "now": r2(a.get(k, 0)), "before": r2(b.get(k, 0)), "delta": r2(a.get(k, 0) - b.get(k, 0)),
             "change": change_pct(a.get(k, 0), b.get(k, 0))} for k in set(a) | set(b)]
    gain = sorted((r for r in rows if r["delta"] > 0), key=lambda r: -r["delta"])[: ctx.p["top"]]
    fall = sorted((r for r in rows if r["delta"] < 0), key=lambda r: r["delta"])[: ctx.p["top"]]
    cols = [("name", "Item", "text"), ("code", "Code", "text"), ("now", "This period", "money"), ("before", "Previous period", "money"),
            ("delta", "Change", "money"), ("change", "Change %", "pct")]
    out.kpi("This period", r2(sum(a.values())), "money", change=change_pct(sum(a.values()), sum(b.values())), hint=f"vs {ps} to {pe}")
    out.kpi("New items (no sales before)", sum(1 for r in rows if not r["before"] and r["now"]), "int")
    out.kpi("Items with no sales now", sum(1 for r in rows if not r["now"] and r["before"]), "int")
    top_chart(out, "Biggest increases", gain, "name", "delta", n=10)
    top_chart(out, "Biggest decreases", [{**r, "delta": abs(r["delta"])} for r in fall], "name", "delta", n=10)
    out.table("Growing items", cols, gain)
    out.table("Declining items", cols, fall)
