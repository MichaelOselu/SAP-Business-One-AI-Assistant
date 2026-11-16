"""Profitability and fulfilment: margin by dimension, sales below cost/list, sales vs budget, commission, unbilled deliveries, OTIF."""
from collections import defaultdict
from datetime import timedelta

from app.reports.engine import HEADER_FIELDS, Out, Param, change_pct, group, num, parse_date, pct, r2, report, top_chart, year_ago
from app.reports.sales import P_TOP, load_sales, sort_desc

SALES_EXTRA = ",UserSign,Project,BPL_IDAssignedToInvoice"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


async def names(ctx, entity: str, key: str, name_field: str) -> dict:
    """{code: display name} from a master-data entity; an entity this SAP does not offer is skipped silently."""
    before = len(ctx.warnings)
    got = await ctx.lookup(entity, key, f"{key},{name_field}")
    del ctx.warnings[before:]
    return {k: v.get(name_field) for k, v in got.items()}


def budget_map(ctx, dimension: str, kind: str = "sales") -> dict:
    """{(key, year, month): amount} from the budgets MIKE holds (supplied by report_service)."""
    out = defaultdict(float)
    for b in ctx.extra.get("budgets", []):
        if b.get("kind") == kind and b.get("dimension") == dimension:
            out[(str(b["key"]), int(b["year"]), int(b["month"]))] += float(b["amount"])
    return out


# ----------------------------------------------------------------------
DIMENSIONS = (("salesperson", "Salesperson"), ("branch", "Branch"), ("project", "Project"), ("cost_centre", "Cost centre"))


@report("sales.margin_by_dimension", "Margin by salesperson, branch, project or cost centre", "sales",
        "Sales, gross profit and margin split by the dimension you choose: who or where the profit really comes from.",
        params=[Param("dimension", "Split by", "choice", "salesperson", DIMENSIONS), P_TOP],
        period="this_year", tags=("margin", "profitability", "salesperson", "branch", "project", "cost centre", "profit centre", "dimension"))
async def margin_by_dimension(ctx, out: Out):
    dim = ctx.p["dimension"] or "salesperson"
    docs = {}
    for entity, kind, sign in (("Invoices", "invoice", 1), ("CreditNotes", "credit", -1)):
        docs[kind] = (sign, await ctx.docs(entity, start=ctx.start, end=ctx.end, lines=True, select=HEADER_FIELDS + SALES_EXTRA, tag=entity))
    amount = await ctx.line_amount_fn()
    nm = {"salesperson": await names(ctx, "SalesPersons", "SalesEmployeeCode", "SalesEmployeeName"),
          "branch": await names(ctx, "Branches", "BPLID", "BPLName"),
          "project": await names(ctx, "Projects", "Code", "Name"),
          "cost_centre": await names(ctx, "ProfitCenters", "CenterCode", "CenterName")}[dim]
    agg = defaultdict(lambda: {"net": 0.0, "profit": 0.0, "known": 0.0, "docs": set()})
    for kind, (sign, rows) in docs.items():
        for d in rows:
            for ln in d.get("DocumentLines") or []:
                key = {"salesperson": d.get("SalesPersonCode"), "branch": d.get("BPL_IDAssignedToInvoice"),
                       "project": ln.get("ProjectCode") or d.get("Project"), "cost_centre": ln.get("CostingCode")}[dim]
                key = "(none)" if key in (None, "", -1, "-1") else str(key)
                net = sign * amount(d, ln)
                qty = num(ln.get("Quantity"))
                if ln.get("GrossProfit") is not None:
                    profit = sign * num(ln.get("GrossProfit"))
                elif ln.get("GrossBuyPrice") is not None:
                    profit = sign * (amount(d, ln) - qty * num(ln.get("GrossBuyPrice")))
                else:
                    profit = None
                a = agg[key]
                a["net"] += net
                if profit is not None:
                    a["profit"] += profit
                    a["known"] += net
                a["docs"].add((kind, d.get("DocEntry")))
    rows = [{"name": nm.get(k) or ("(not assigned)" if k == "(none)" else k), "code": k, "net": r2(a["net"]), "profit": r2(a["profit"]),
             "margin": pct(a["profit"], a["known"]), "docs": len(a["docs"])} for k, a in agg.items()]
    total = sum(r["net"] for r in rows)
    for r in rows:
        r["share"] = pct(r["net"], total)
    rows = sort_desc(rows, "net")
    prof = sum(r["profit"] for r in rows)
    known = sum(a["known"] for a in agg.values())
    label = dict(DIMENSIONS)[dim]
    out.kpi("Net sales", r2(total), "money")
    out.kpi("Gross profit", r2(prof), "money")
    out.kpi("Margin", pct(prof, known), "pct")
    out.kpi(f"{label}s with sales", sum(1 for r in rows if r["code"] != "(none)"), "int")
    top_chart(out, f"Net sales by {label.lower()}", rows, "name", "net", n=12)
    out.chart("hbar", f"Margin % by {label.lower()}", [r["name"] for r in rows[:12]], {"Margin %": [r["margin"] or 0 for r in rows[:12]]}, unit="%")
    out.table(f"By {label.lower()}", [("name", label, "text"), ("code", "Code", "text"), ("net", "Net sales", "money"), ("share", "Share", "pct"), ("profit", "Gross profit", "money"),
                                      ("margin", "Margin", "pct"), ("docs", "Documents", "int")], rows[: ctx.p["top"]], total={"name": "Total", "net": r2(total), "profit": r2(prof), "margin": pct(prof, known)})
    none = next((r for r in rows if r["code"] == "(none)"), None)
    if none and total and none["net"] / total > 0.05:
        out.note(f"{pct(none['net'], total)}% of sales have no {label.lower()} assigned in SAP, so they are grouped as '(not assigned)'.")
    out.note("Profit uses SAP's own gross profit on each invoice line; credit memos are netted. Local currency, excluding VAT.")


# ----------------------------------------------------------------------
@report("sales.below_cost", "Sales below cost or below list price", "sales",
        "Invoice lines sold for less than they cost, or far below the price list: the leaks in your pricing.",
        params=[Param("price_list", "Price list number", "int", 1, minimum=1, maximum=999), Param("tolerance", "Report if below list by more than (%)", "int", 10, minimum=0, maximum=90),
                Param("mode", "Show", "choice", "both", (("both", "Below cost and below list"), ("cost", "Below cost only"), ("list", "Below list only"))), P_TOP],
        period="last_90_days", tags=("below cost", "loss making", "price leakage", "discount abuse", "price list", "pricing control", "selling at a loss"))
async def below_cost(ctx, out: Out):
    mode, tol, plist = ctx.p["mode"] or "both", ctx.p["tolerance"] or 0, ctx.p["price_list"] or 1
    invoices = await ctx.docs("Invoices", start=ctx.start, end=ctx.end, lines=True, select=HEADER_FIELDS + SALES_EXTRA, tag="A/R invoices")
    amount = await ctx.line_amount_fn()
    items = await ctx.lookup("Items", "ItemCode", "ItemCode,ItemName,MovingAveragePrice,ItemPrices")
    users = await names(ctx, "Users", "InternalKey", "UserName")
    rows, lines_seen, net_all = [], 0, 0.0
    for d in invoices:
        for ln in d.get("DocumentLines") or []:
            qty = num(ln.get("Quantity"))
            code = ln.get("ItemCode")
            if qty <= 0 or not code:
                continue
            net = amount(d, ln)
            lines_seen += 1
            net_all += net
            unit = net / qty
            if ln.get("GrossBuyPrice") is not None and num(ln.get("GrossBuyPrice")) > 0:
                cost = num(ln.get("GrossBuyPrice"))
            elif ln.get("GrossProfit") is not None:
                cost = (net - num(ln.get("GrossProfit"))) / qty
            elif ln.get("StockPrice") is not None and num(ln.get("StockPrice")) > 0:
                cost = num(ln.get("StockPrice"))
            else:
                cost = num((items.get(code) or {}).get("MovingAveragePrice"))
            lp = next((num(p.get("Price")) for p in (items.get(code) or {}).get("ItemPrices") or [] if str(p.get("PriceList")) == str(plist)), 0.0)
            below_cost = cost > 0 and unit < cost - 0.005
            below_list = lp > 0 and unit < lp * (1 - tol / 100)
            reasons = []
            if below_cost and mode in ("both", "cost"):
                reasons.append("Below cost")
            if below_list and mode in ("both", "list"):
                reasons.append(f"Below list by {round((1 - unit / lp) * 100)}%")
            if not reasons:
                continue
            rows.append({"date": d.get("DocDate"), "doc": d.get("DocNum"), "customer": d.get("CardName") or d.get("CardCode"), "item": code,
                         "name": (items.get(code) or {}).get("ItemName") or ln.get("ItemDescription"), "qty": qty, "unit": r2(unit), "cost": r2(cost) if cost else None,
                         "list": r2(lp) if lp else None, "loss": r2(max(0.0, (cost - unit) * qty)) if below_cost else 0.0, "leak": r2(max(0.0, (lp - unit) * qty)) if lp else 0.0,
                         "user": users.get(str(d.get("UserSign"))) or (f"User {d.get('UserSign')}" if d.get("UserSign") not in (None, "") else None),
                         "why": ", ".join(reasons), "_cost": below_cost})
    rows.sort(key=lambda r: (-r["loss"], -r["leak"]))
    out.kpi("Lines checked", lines_seen, "int")
    out.kpi("Lines sold below cost", sum(1 for r in rows if r["_cost"]), "int")
    out.kpi("Loss on those lines", r2(sum(r["loss"] for r in rows)), "money", hint="cost minus selling price")
    out.kpi("Discount leakage vs list", r2(sum(r["leak"] for r in rows)), "money", hint=f"lines more than {tol}% under list")
    out.kpi("Share of lines flagged", pct(len(rows), lines_seen), "pct")
    gi = group(rows, lambda r: r["name"] or r["item"])
    top = sorted(((k, sum(x["loss"] + (0 if x["_cost"] else x["leak"]) for x in v)) for k, v in gi.items()), key=lambda kv: -kv[1])[:10]
    out.chart("hbar", "Items with the biggest leakage", [k for k, _ in top], {"Loss / leakage": [r2(v) for _, v in top]})
    gu = group([r for r in rows if r["user"]], lambda r: r["user"])
    out.table("By user", [("user", "Entered by", "text"), ("n", "Flagged lines", "int"), ("loss", "Loss", "money"), ("leak", "Leakage vs list", "money")],
              sorted(({"user": k, "n": len(v), "loss": r2(sum(x["loss"] for x in v)), "leak": r2(sum(x["leak"] for x in v))} for k, v in gu.items()), key=lambda r: -(r["loss"] + r["leak"])))
    for r in rows:
        r.pop("_cost")
    out.table("Flagged invoice lines", [("date", "Date", "date"), ("doc", "Invoice", "int"), ("customer", "Customer", "text"), ("name", "Item", "text"), ("qty", "Qty", "num"), ("unit", "Sold at", "money"),
                                        ("cost", "Cost", "money"), ("list", "List price", "money"), ("loss", "Loss", "money"), ("leak", "Below list by", "money"), ("user", "Entered by", "text"),
                                        ("why", "Why", "text")], rows[: ctx.p["top"] * 4])
    out.note("Cost comes from the invoice line (SAP's gross buy price), else the item's moving average. List price is the base price of the chosen price list in local currency.")


# ----------------------------------------------------------------------
@report("sales.vs_budget", "Sales vs budget and last year", "sales",
        "This year's sales by month against budget and last year, year-to-date attainment and a full-year projection.",
        params=[Param("salesperson", "Salesperson code (empty = whole company)", "text")],
        period="this_year", tags=("budget", "target", "forecast", "year to date", "ytd", "projection", "attainment", "plan vs actual", "last year"))
async def vs_budget(ctx, out: Out):
    year = ctx.end.year
    ytd_m = ctx.end.month
    sp = (ctx.p.get("salesperson") or "").strip()
    cur = await load_sales(ctx, ctx.end.replace(month=1, day=1), ctx.end)
    ys, ye = year_ago(ctx.end.replace(month=1, day=1), ctx.end)
    last = await load_sales(ctx, ys, ye.replace(month=12, day=31) if ye.year < year else ye)
    sel = lambda f: (not sp) or str(f.get("salesperson")) == sp
    now_m, ly_m = [0.0] * 12, [0.0] * 12
    for f in filter(sel, cur):
        if f["date"] and f["date"].year == year:
            now_m[f["date"].month - 1] += f["net"]
    for f in filter(sel, last):
        if f["date"] and f["date"].year == year - 1:
            ly_m[f["date"].month - 1] += f["net"]
    bud = budget_map(ctx, "salesperson" if sp else "company")
    key = sp if sp else "all"
    bud_m = [bud.get((key, year, m + 1), 0.0) for m in range(12)]
    has_budget = any(bud_m)
    ytd, ytd_b, ytd_ly = sum(now_m[:ytd_m]), sum(bud_m[:ytd_m]), sum(ly_m[:ytd_m])
    fy_b, fy_ly = sum(bud_m), sum(ly_m)
    out.kpi("Sales year to date", r2(ytd), "money", change=change_pct(ytd, ytd_ly), hint="vs same months last year")
    if has_budget:
        out.kpi("Budget year to date", r2(ytd_b), "money")
        out.kpi("Attainment", pct(ytd, ytd_b), "pct", hint="of budget to date")
        out.kpi("Full-year budget", r2(fy_b), "money")
        out.kpi("Projection (at current attainment)", r2(fy_b * ytd / ytd_b) if ytd_b else None, "money")
    out.kpi("Same months last year", r2(ytd_ly), "money")
    proj_season = ytd * fy_ly / ytd_ly if ytd_ly else None
    out.kpi("Projection (last year's pattern)", r2(proj_season), "money", hint="year to date x last year's full year / last year's same months")
    cum = lambda xs: [sum(xs[:i + 1]) for i in range(12)]
    series = {str(year): [r2(v) if i < ytd_m else None for i, v in enumerate(now_m)], f"{year - 1}": [r2(v) for v in ly_m]}
    if has_budget:
        series["Budget"] = [r2(v) for v in bud_m]
    out.chart("line", "Sales by month", list(MONTHS), {k: [v or 0 for v in vs] for k, vs in series.items()})
    out.chart("line", "Cumulative sales", list(MONTHS), {**{str(year): [r2(v) if i < ytd_m else 0 for i, v in enumerate(cum(now_m))]}, f"{year - 1}": [r2(v) for v in cum(ly_m)],
                                                           **({"Budget": [r2(v) for v in cum(bud_m)]} if has_budget else {})})
    rows = [{"month": MONTHS[i], "actual": r2(now_m[i]) if i < ytd_m else None, "budget": r2(bud_m[i]) if has_budget else None, "var": r2(now_m[i] - bud_m[i]) if has_budget and i < ytd_m else None,
             "attain": pct(now_m[i], bud_m[i]) if has_budget and i < ytd_m else None, "last": r2(ly_m[i]), "change": change_pct(now_m[i], ly_m[i]) if i < ytd_m else None} for i in range(12)]
    out.table("By month", [("month", "Month", "text"), ("actual", f"{year} actual", "money"), ("budget", "Budget", "money"), ("var", "Over / under budget", "money"), ("attain", "Attainment", "pct"),
                           ("last", f"{year - 1}", "money"), ("change", "vs last year", "pct")], rows,
              total={"month": "Year to date", "actual": r2(ytd), "budget": r2(ytd_b) if has_budget else None, "var": r2(ytd - ytd_b) if has_budget else None,
                     "attain": pct(ytd, ytd_b) if has_budget else None, "last": r2(ytd_ly), "change": change_pct(ytd, ytd_ly)})
    if not sp:
        sb = budget_map(ctx, "salesperson")
        people = await names(ctx, "SalesPersons", "SalesEmployeeCode", "SalesEmployeeName")
        by = defaultdict(float)
        for f in cur:
            if f["date"] and f["date"].year == year:
                by[str(f["salesperson"])] += f["net"]
        prow = []
        for code in sorted(set(by) | {k for (k, y, _m) in sb if y == year}):
            b = sum(v for (k, y, m), v in sb.items() if k == code and y == year and m <= ytd_m)
            prow.append({"name": people.get(code) or f"Salesperson {code}", "actual": r2(by.get(code, 0)), "budget": r2(b) if b else None, "attain": pct(by.get(code, 0), b) if b else None})
        prow.sort(key=lambda r: -r["actual"])
        out.table("By salesperson (year to date)", [("name", "Salesperson", "text"), ("actual", "Actual", "money"), ("budget", "Budget to date", "money"), ("attain", "Attainment", "pct")], prow)
    if not has_budget:
        out.note("No budget has been entered for this view. Add monthly targets under Reports > Budgets to see attainment and the budget-based projection.")
    out.note("Net sales excluding VAT, credit memos netted. The two projections are estimates, not promises: one assumes you keep the attainment so far, the other that the year follows last year's seasonal pattern.")


# ----------------------------------------------------------------------
def _rates(text: str, default: float) -> dict:
    """'Alice=3, 2=1.5' -> {'alice': 3.0, '2': 1.5}"""
    out = {}
    for part in (text or "").replace(";", ",").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            try:
                out[k.strip().lower()] = float(v.strip().replace("%", ""))
            except ValueError:
                pass
    return out


def _f(text, default=0.0):
    try:
        return float(str(text).replace(",", ".").replace("%", "").strip())
    except (TypeError, ValueError):
        return default


@report("sales.commission", "Commission and rebate calculation by salesperson", "sales",
        "Commission per salesperson on invoiced or collected sales, with personal rates and an optional bonus for beating budget.",
        params=[Param("default_rate", "Default commission rate (%)", "text", "2"), Param("rates", "Personal rates (name=% or code=%, comma separated)", "text", help="e.g. Alice=3, 2=1.5"),
                Param("basis", "Commission is earned on", "choice", "invoiced", (("invoiced", "Invoiced sales"), ("paid", "Sales already paid by the customer"))),
                Param("bonus_rate", "Extra rate on sales above budget (%)", "text", "0", help="Needs salesperson budgets (Reports > Budgets)")],
        period="last_month", tags=("commission", "bonus", "incentive", "rebate", "salesperson", "payout", "sales rep"))
async def commission(ctx, out: Out):
    base = _f(ctx.p.get("default_rate"), 2.0)
    bonus = _f(ctx.p.get("bonus_rate"))
    personal = _rates(ctx.p.get("rates"), base)
    basis = ctx.p.get("basis") or "invoiced"
    people = await names(ctx, "SalesPersons", "SalesEmployeeCode", "SalesEmployeeName")
    agg = defaultdict(lambda: {"inv": 0.0, "cred": 0.0, "earn": 0.0, "n": 0})
    for entity, sign in (("Invoices", 1), ("CreditNotes", -1)):
        for d in await ctx.docs(entity, start=ctx.start, end=ctx.end, tag=entity):
            code = d.get("SalesPersonCode")
            code = "(none)" if code in (None, "", -1, "-1") else str(code)
            net = num(d.get("DocTotal")) - num(d.get("VatSum"))
            tot = num(d.get("DocTotal"))
            share = 1.0 if (sign < 0 or basis == "invoiced" or tot <= 0) else max(0.0, min(1.0, num(d.get("PaidToDate")) / tot))
            a = agg[code]
            a["n"] += 1
            if sign > 0:
                a["inv"] += net
            else:
                a["cred"] += net
            a["earn"] += sign * net * share
    bud = budget_map(ctx, "salesperson")
    months = {(d.year, d.month) for d in (ctx.start + timedelta(days=i) for i in range(0, (ctx.end - ctx.start).days + 1, 7))} | {(ctx.end.year, ctx.end.month)}
    rows = []
    for code, a in agg.items():
        name = people.get(code) or ("(no salesperson)" if code == "(none)" else f"Salesperson {code}")
        rate = personal.get(code.lower(), personal.get(str(name).lower(), base))
        target = sum(v for (k, y, m), v in bud.items() if k == code and (y, m) in months)
        over = max(0.0, a["earn"] - target) if (bonus and target) else 0.0
        comm = a["earn"] * rate / 100 + over * bonus / 100
        rows.append({"name": name, "code": code, "invoiced": r2(a["inv"]), "credits": r2(a["cred"]), "earn": r2(a["earn"]), "rate": rate, "target": r2(target) if target else None,
                     "bonus": r2(over * bonus / 100), "commission": r2(comm), "docs": a["n"]})
    rows.sort(key=lambda r: -r["commission"])
    out.kpi("Commission payable", r2(sum(r["commission"] for r in rows)), "money")
    out.kpi("Commissionable sales", r2(sum(r["earn"] for r in rows)), "money", hint="invoiced" if basis == "invoiced" else "only the paid part of invoices")
    out.kpi("Salespeople", len(rows), "int")
    out.kpi("Average effective rate", pct(sum(r["commission"] for r in rows), sum(r["earn"] for r in rows)), "pct")
    top_chart(out, "Commission by salesperson", rows, "name", "commission", n=12)
    out.table("Commission statement", [("name", "Salesperson", "text"), ("invoiced", "Invoiced", "money"), ("credits", "Credit memos", "money"), ("earn", "Commissionable sales", "money"),
                                       ("rate", "Rate %", "num"), ("target", "Budget", "money"), ("bonus", "Bonus", "money"), ("commission", "Commission", "money"), ("docs", "Documents", "int")], rows,
              total={"name": "Total", "commission": r2(sum(r["commission"] for r in rows)), "earn": r2(sum(r["earn"] for r in rows))})
    out.note("Net sales excluding VAT. Rates are the ones you enter here, not rates stored in SAP; check them against your commission policy before paying.")


# ----------------------------------------------------------------------
@report("sales.unbilled_deliveries", "Delivered but not invoiced", "sales",
        "Goods delivered to customers that have not been invoiced yet: revenue waiting to be billed, by age and customer.",
        params=[P_TOP], tags=("unbilled", "uninvoiced", "work in progress", "wip", "deliveries", "revenue leakage", "billing"))
async def unbilled_deliveries(ctx, out: Out):
    docs = await ctx.docs("DeliveryNotes", status="open", lines=True, tag="open deliveries")
    amount = await ctx.line_amount_fn()
    rows = []
    for d in docs:
        dd = parse_date(d.get("DocDate"))
        age = (ctx.today - dd).days if dd else 0
        value, qty_open = 0.0, 0.0
        for ln in d.get("DocumentLines") or []:
            if ln.get("LineStatus") not in (None, "bost_Open"):
                continue
            q = num(ln.get("Quantity"))
            oq = num(ln.get("RemainingOpenQuantity", ln.get("OpenQuantity", q)))
            if oq <= 0 or q <= 0:
                continue
            value += amount(d, ln) * min(1.0, oq / q)
            qty_open += oq
        if value > 0.005:
            rows.append({"doc": d.get("DocNum"), "date": d.get("DocDate"), "customer": d.get("CardName") or d.get("CardCode"), "code": d.get("CardCode"), "age": age, "qty": r2(qty_open), "value": r2(value)})
    rows.sort(key=lambda r: -r["value"])
    out.kpi("Unbilled deliveries", len(rows), "int")
    out.kpi("Value waiting to be invoiced", r2(sum(r["value"] for r in rows)), "money", hint="excluding VAT")
    out.kpi("Older than 30 days", r2(sum(r["value"] for r in rows if r["age"] > 30)), "money")
    out.kpi("Oldest (days)", max((r["age"] for r in rows), default=0), "days")
    bk = (("0-7", 0, 7), ("8-30", 8, 30), ("31-60", 31, 60), ("60+", 61, 10**6))
    out.chart("bar", "Unbilled value by age (days)", [b for b, _, _ in bk], {"Value": [r2(sum(r["value"] for r in rows if lo <= r["age"] <= hi)) for _, lo, hi in bk]})
    gc = group(rows, lambda r: r["customer"])
    crow = sorted(({"customer": k, "docs": len(v), "value": r2(sum(x["value"] for x in v)), "oldest": max(x["age"] for x in v)} for k, v in gc.items()), key=lambda r: -r["value"])
    top_chart(out, "Customers with the most unbilled value", crow, "customer", "value", n=10)
    out.table("By customer", [("customer", "Customer", "text"), ("docs", "Deliveries", "int"), ("value", "Unbilled value", "money"), ("oldest", "Oldest (days)", "days")], crow[: ctx.p["top"]])
    out.table("Delivery notes", [("doc", "Delivery", "int"), ("date", "Date", "date"), ("customer", "Customer", "text"), ("age", "Age (days)", "days"), ("qty", "Open qty", "num"), ("value", "Value", "money")],
              sorted(rows, key=lambda r: -r["age"])[: ctx.p["top"] * 4])
    out.note("Open delivery notes valued at their selling price. Invoice them (or check why not) to bring the revenue in.")


# ----------------------------------------------------------------------
@report("sales.otif", "On time in full (OTIF) by customer", "sales",
        "Share of sales orders delivered completely and by the due date, per customer and per month.",
        params=[P_TOP], period="last_12_months", tags=("otif", "on time in full", "service level", "fill rate", "delivery performance", "fulfilment"))
async def otif(ctx, out: Out):
    orders = await ctx.docs("Orders", start=ctx.start, end=ctx.end, lines=True, tag="sales orders")
    deliveries = await ctx.docs("DeliveryNotes", start=ctx.start, end=ctx.today, lines=True, tag="deliveries")
    got = defaultdict(list)                                           # (order entry, line) -> [(date, qty)]
    for d in deliveries:
        dd = parse_date(d.get("DocDate"))
        for i, ln in enumerate(d.get("DocumentLines") or []):
            if str(ln.get("BaseType")) == "17" and ln.get("BaseEntry") is not None:
                got[(num(ln.get("BaseEntry")), num(ln.get("BaseLine", 0)))].append((dd, num(ln.get("Quantity"))))
    rows = []
    for o in orders:
        due = parse_date(o.get("DocDueDate"))
        if not due or due > ctx.today:
            continue                                                   # not due yet: not measurable
        ok_full, ok_time, n = True, True, 0
        for i, ln in enumerate(o.get("DocumentLines") or []):
            q = num(ln.get("Quantity"))
            if q <= 0:
                continue
            n += 1
            ds = got.get((num(o.get("DocEntry")), num(ln.get("LineNum", i))), [])
            total = sum(x[1] for x in ds)
            by_due = sum(x[1] for x in ds if x[0] and x[0] <= due)
            if total < q * 0.999:
                ok_full = False
            if by_due < q * 0.999:
                ok_time = False
        if n:
            rows.append({"order": o.get("DocNum"), "customer": o.get("CardName") or o.get("CardCode"), "code": o.get("CardCode"), "due": due.isoformat(), "full": ok_full, "ontime": ok_time,
                         "otif": ok_full and ok_time, "month": due.strftime("%Y-%m")})
    n = len(rows)
    out.kpi("Orders measured", n, "int", hint="orders whose due date has passed")
    out.kpi("OTIF", pct(sum(1 for r in rows if r["otif"]), n), "pct", hint="complete and on time")
    out.kpi("On time", pct(sum(1 for r in rows if r["ontime"]), n), "pct", hint="everything delivered by the due date")
    out.kpi("In full", pct(sum(1 for r in rows if r["full"]), n), "pct", hint="everything delivered, ever")
    gm = group(rows, lambda r: r["month"])
    ms = sorted(gm)
    out.chart("line", "OTIF % by month", ms, {"OTIF %": [pct(sum(1 for r in gm[m] if r["otif"]), len(gm[m])) or 0 for m in ms]}, unit="%")
    gc = group(rows, lambda r: r["customer"])
    crow = sorted(({"customer": k, "orders": len(v), "otif": pct(sum(1 for r in v if r["otif"]), len(v)), "ontime": pct(sum(1 for r in v if r["ontime"]), len(v)),
                    "full": pct(sum(1 for r in v if r["full"]), len(v))} for k, v in gc.items()), key=lambda r: (r["otif"] if r["otif"] is not None else 101, -r["orders"]))
    out.table("By customer (worst first)", [("customer", "Customer", "text"), ("orders", "Orders", "int"), ("otif", "OTIF %", "pct"), ("ontime", "On time %", "pct"), ("full", "In full %", "pct")], crow[: ctx.p["top"] * 2])
    out.note("An order counts as OTIF when every line was delivered in full, with the whole quantity delivered on or before the order's due date. Deliveries must be copied from the order to be matched.")
