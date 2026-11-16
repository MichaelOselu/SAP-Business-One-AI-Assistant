"""Executive summary: the numbers a manager looks at first, across all areas."""
from collections import defaultdict
from datetime import timedelta

from app.reports.engine import Out, bucket_key, bucket_range, change_pct, previous_period, r2, report, top_chart
from app.reports.finance import open_items
from app.reports.inventory import stock_rows
from app.reports.purchasing import load_purchases
from app.reports.sales import auto_grain, load_sales, sort_desc


@report("exec.summary", "Executive summary", "executive",
        "One page for management: sales, purchasing, receivables, payables, stock value and the top customers and items.",
        period="this_month", tags=("dashboard", "kpi", "summary", "management", "overview", "executive", "scorecard"))
async def summary(ctx, out: Out):
    s, e = ctx.start, ctx.end
    ps, pe = previous_period(s, e)
    sales = await load_sales(ctx, s, e, lines=True)
    prev = await load_sales(ctx, ps, pe)
    buys = await load_purchases(ctx, s, e)
    net = sum(f["net"] for f in sales)
    spend = sum(f["net"] for f in buys)
    out.kpi("Net sales", r2(net), "money", change=change_pct(net, sum(f["net"] for f in prev)), hint="vs previous period")
    out.kpi("Net purchases", r2(spend), "money")
    out.kpi("Sales less purchases", r2(net - spend), "money", hint="not a profit figure: purchases include stock")
    for label, side in (("Receivables", "ar"), ("Payables", "ap")):
        try:
            rows = await open_items(ctx, side)
            out.kpi(f"{label} outstanding", r2(sum(r["outstanding"] for r in rows)), "money")
            out.kpi(f"{label} overdue", r2(sum(r["outstanding"] for r in rows if r["late"] > 0)), "money")
        except Exception as exc:                       # one broken source must not blank the page
            ctx.warnings.append(f"{label} could not be read: {exc}")
    try:
        stock = await stock_rows(ctx, None, True)
        out.kpi("Stock value", r2(sum(r["value"] for r in stock)), "money")
    except Exception as exc:
        ctx.warnings.append(f"Stock could not be read: {exc}")
    grain = auto_grain(s, e)
    labels = bucket_range(s, e, grain)
    sv, pv = defaultdict(float), defaultdict(float)
    for f in sales:
        sv[bucket_key(f["date"], grain)] += f["net"]
    for f in buys:
        pv[bucket_key(f["date"], grain)] += f["net"]
    out.chart("line", f"Sales and purchases by {grain}", labels, {"Sales": [r2(sv[k]) for k in labels], "Purchases": [r2(pv[k]) for k in labels]})
    cust = defaultdict(float)
    item = defaultdict(float)
    for f in sales:
        cust[f.get("customer_name") or f.get("customer") or "(blank)"] += f["net"]
        item[f.get("item_name") or f.get("item") or "(blank)"] += f["net"]
    for title, d in (("Top customers", cust), ("Top items", item)):
        rows = sort_desc([{"name": k, "net": r2(v)} for k, v in d.items()], "net")
        top_chart(out, title, rows, "name", "net", n=8)
        out.table(title, [("name", "Name", "text"), ("net", "Net sales", "money")], rows[:10])
    out.note("Open the dedicated reports for detail; every figure here comes straight from SAP documents in the period.")


@report("exec.briefing", "Morning briefing", "executive",
        "The one-page start-of-day view: cash, yesterday's and this month's sales, overdue receivables and payables, stock risks and what MIKE noticed. Schedule it for 7am.",
        tags=("morning briefing", "daily", "ceo", "dashboard", "kpi", "executive", "summary", "today", "yesterday", "scorecard"))
async def briefing(ctx, out: Out):
    from app.reports.banking import cash_accounts
    from app.reports.profit import budget_map
    from app.reports.engine import pct
    today = ctx.today
    y = today - timedelta(days=1)
    week_ago = y - timedelta(days=7)
    month_start = today.replace(day=1)
    prev_month_end = month_start - timedelta(days=1)
    prev_same = min(prev_month_end.replace(day=1) + timedelta(days=today.day - 1), prev_month_end)
    s14 = today - timedelta(days=14)
    last_month_start = prev_month_end.replace(day=1)
    facts = await load_sales(ctx, min(s14, last_month_start), today)
    tot = lambda a, b: sum(f["net"] for f in facts if f["date"] and a <= f["date"] <= b)
    out.kpi("Sales yesterday", r2(tot(y, y)), "money", change=change_pct(tot(y, y), tot(week_ago, week_ago)), hint="vs same weekday last week")
    out.kpi("Sales last 7 days", r2(tot(today - timedelta(days=7), y)), "money", change=change_pct(tot(today - timedelta(days=7), y), tot(today - timedelta(days=14), today - timedelta(days=8))), hint="vs the 7 days before")
    mtd = tot(month_start, today)
    out.kpi("Sales this month so far", r2(mtd), "money", change=change_pct(mtd, tot(last_month_start, prev_same)), hint="vs same days last month")
    bud = budget_map(ctx, "company").get(("all", today.year, today.month), 0.0)
    if bud:
        import calendar
        pro = bud * today.day / calendar.monthrange(today.year, today.month)[1]
        out.kpi("Month budget attainment", pct(mtd, pro), "pct", hint="pro-rata to today")
    try:
        accts = await cash_accounts(ctx)
        if accts:
            out.kpi("Cash and bank", r2(sum(float(a.get("Balance") or 0) for a in accts.values())), "money", hint=f"{len(accts)} accounts, SAP balance")
    except Exception as exc:
        ctx.warnings.append(f"Cash balance could not be read: {exc}")
    ar = ap = None
    try:
        ar = await open_items(ctx, "ar")
        out.kpi("Receivables overdue", r2(sum(r["outstanding"] for r in ar if r["late"] > 0)), "money")
        ap = await open_items(ctx, "ap")
        out.kpi("Payables overdue", r2(sum(r["outstanding"] for r in ap if r["late"] > 0)), "money")
        out.kpi("Payables due in 7 days", r2(sum(r["outstanding"] for r in ap if -7 <= r["late"] <= 0)), "money")
    except Exception as exc:
        ctx.warnings.append(f"Receivables/payables could not be read: {exc}")
    try:
        stock = await stock_rows(ctx, None, False)
        out.kpi("Items out of stock with demand", len({r["item"] for r in stock if r["stock"] <= 0 and r["committed"] > 0}), "int")
        out.kpi("Items below minimum stock", len({r["item"] for r in stock if r["min"] > 0 and r["stock"] < r["min"]}), "int")
    except Exception as exc:
        ctx.warnings.append(f"Stock could not be read: {exc}")
    days = [(today - timedelta(days=i)) for i in range(13, -1, -1)]
    out.chart("bar", "Net sales, last 14 days", [d.strftime("%d %b") for d in days], {"Net sales": [r2(tot(d, d)) for d in days]})
    if ar:
        by = defaultdict(float)
        for r in ar:
            if r["late"] > 0:
                by[r["name"]] += r["outstanding"]
        rows = sorted(({"customer": k, "overdue": r2(v)} for k, v in by.items()), key=lambda r: -r["overdue"])[:5]
        out.table("Customers to chase first", [("customer", "Customer", "text"), ("overdue", "Overdue", "money")], rows)
    cust = defaultdict(float)
    for f in facts:
        if f["date"] and month_start <= f["date"] <= today:
            cust[f.get("customer_name") or f.get("customer") or "(blank)"] += f["net"]
    out.table("Top customers this month", [("name", "Customer", "text"), ("net", "Net sales", "money")],
              [{"name": k, "net": r2(v)} for k, v in sorted(cust.items(), key=lambda kv: -kv[1])[:5]])
    ins = ctx.extra.get("insights") or []
    if ins:
        out.table("What MIKE noticed", [("when", "When", "date"), ("title", "Finding", "text"), ("detail", "Detail", "text")],
                  [{"when": i["ts"][:10], "title": i["title"], "detail": i.get("detail") or ""} for i in ins])
    out.note("Sales are net of VAT and credit memos. Cash is the current SAP balance of bank and cash accounts.")
