"""Management reporting: ratios, year-on-year, cost centres, cash position, headcount and the management pack."""
from collections import defaultdict
from datetime import date, timedelta

from app.reports.engine import (REPORTS, Out, bucket_key, bucket_range, change_pct, div, num, parse_date, previous_period, pct, r2, report)
from app.reports.banking import cash_accounts
from app.reports.finance import chart_of_accounts, is_pl, je_lines, open_items
from app.reports.inventory import stock_rows
from app.reports.sales import load_sales


def pl_section(a: dict):
    t = str(a.get("AccountType"))
    if t == "at_Revenues":
        return "Revenue"
    if t == "at_Expenses":
        return "Cost of sales" if str(a.get("GroupMask")) == "5" else "Operating expenses"
    return None


def years_back(d: date, n: int = 1) -> date:
    try:
        return d.replace(year=d.year - n)
    except ValueError:                      # 29 February
        return d.replace(year=d.year - n, day=28)


def pl_totals(acc, lines, start, end, key=None):
    """{key: {Revenue, Cost of sales, Operating expenses}} for journal lines dated in [start, end]; key(line) groups them."""
    out = defaultdict(lambda: defaultdict(float))
    for ln in lines:
        sec = pl_section(acc.get(ln["account"], {}))
        if sec is None or ln["date"] is None or not (start <= ln["date"] <= end):
            continue
        out[key(ln) if key else "all"][sec] += (ln["credit"] - ln["debit"]) if sec == "Revenue" else (ln["debit"] - ln["credit"])
    return out


def gross(m): return m.get("Revenue", 0) - m.get("Cost of sales", 0)
def net(m): return gross(m) - m.get("Operating expenses", 0)


def balance_position(acc):
    """Assets, liabilities, equity (incl. the current-year result) from SAP's current account balances."""
    a = l = e = result = 0.0
    for code, x in acc.items():
        bal = num(x.get("Balance"))
        if is_pl(x):
            result += bal
            continue
        gm = str(x.get("GroupMask"))
        sec = "A" if gm == "1" else "L" if gm == "2" else "E" if gm == "3" else ("A" if bal > 0 else "L")
        if sec == "A":
            a += bal
        elif sec == "L":
            l -= bal
        else:
            e -= bal
    return {"assets": a, "liabilities": l, "equity": e - result}


# ----------------------------------------------------------------------
@report("finance.financial_ratios", "Financial ratios", "finance",
        "Margins, expense ratio, liquidity, leverage, collection and payment days and stock days, each with what it means.",
        period="this_year", tags=("financial ratios", "ratios", "kpi", "margins", "liquidity", "leverage", "management report", "dso", "dpo", "gearing"))
async def financial_ratios(ctx, out: Out):
    acc = await chart_of_accounts(ctx)
    lines = await je_lines(ctx, ctx.start, ctx.end)
    m = pl_totals(acc, lines, ctx.start, ctx.end)["all"]
    rev, cogs, opex = m.get("Revenue", 0), m.get("Cost of sales", 0), m.get("Operating expenses", 0)
    days = max((ctx.end - ctx.start).days + 1, 1)
    pos = balance_position(acc)
    cash = sum(num(a.get("Balance")) for a in (await cash_accounts(ctx)).values())
    ar = sum(r["outstanding"] for r in await open_items(ctx, "ar"))
    ap = sum(r["outstanding"] for r in await open_items(ctx, "ap"))
    try:
        stock = sum(r["value"] for r in await stock_rows(ctx, None, True))
    except Exception as exc:
        stock = None
        ctx.warnings.append(f"Stock could not be read: {exc}")
    rows = []

    def add(group, name, value, unit, how, meaning):
        if value is not None:
            rows.append({"group": group, "name": name, "value": r2(value), "unit": unit, "how": how, "meaning": meaning})

    add("Profitability", "Gross margin", pct(gross(m), rev), "%", "Gross profit / revenue", "What is left of each sale after the direct cost of sales.")
    add("Profitability", "Net margin", pct(net(m), rev), "%", "Net profit / revenue", "Profit kept from each sale after all expenses.")
    add("Profitability", "Operating expense ratio", pct(opex, rev), "%", "Operating expenses / revenue", "How much of each sale is spent running the business.")
    add("Liquidity", "Cash and receivables vs payables", div(cash + ar, ap), "x", "(Bank and cash + receivables) / payables", "Above 1 means you can cover suppliers from cash and money owed to you.")
    add("Liquidity", "Cash cover of monthly costs", div(cash, (cogs + opex) / days * 30), "months", "Bank and cash / average monthly costs", "How many months of costs the cash on hand would fund.")
    add("Leverage", "Equity ratio", pct(pos["equity"], pos["assets"]), "%", "Equity / total assets", "The share of assets owned outright rather than financed by debt.")
    add("Leverage", "Liabilities to equity", div(pos["liabilities"], pos["equity"]), "x", "Total liabilities / equity", "How much is owed for every unit of owners' money.")
    add("Efficiency", "Collection days (DSO)", div(ar, rev) * days if rev else None, "days", "Receivables / revenue x days in period", "Average days to collect from customers.")
    add("Efficiency", "Payment days (DPO)", div(ap, cogs) * days if cogs else None, "days", "Payables / cost of sales x days in period", "Average days taken to pay suppliers.")
    add("Efficiency", "Stock days", div(stock, cogs) * days if cogs and stock is not None else None, "days", "Stock value / cost of sales x days in period", "How long stock lasts at the current rate of sales.")
    by = {r["name"]: r["value"] for r in rows}
    for k, lab, fmt in (("Gross margin", "Gross margin", "pct"), ("Net margin", "Net margin", "pct"), ("Equity ratio", "Equity ratio", "pct"), ("Collection days (DSO)", "Collection days", "days")):
        if k in by:
            out.kpi(lab, by[k], fmt)
    prof = [r for r in rows if r["group"] == "Profitability"]
    out.chart("bar", "Profitability ratios (% of revenue)", [r["name"] for r in prof], {"%": [r["value"] for r in prof]})
    out.table("Ratios", [("group", "Area", "text"), ("name", "Ratio", "text"), ("value", "Value", "num"), ("unit", "Unit", "text"), ("how", "How it is calculated", "text"),
                         ("meaning", "What it tells you", "text")], rows)
    out.table("Figures used", [("item", "Figure", "text"), ("amount", "Amount", "money")], [
        {"item": "Revenue (period)", "amount": r2(rev)}, {"item": "Cost of sales (period)", "amount": r2(cogs)}, {"item": "Operating expenses (period)", "amount": r2(opex)},
        {"item": "Net profit (period)", "amount": r2(net(m))}, {"item": "Bank and cash (today)", "amount": r2(cash)}, {"item": "Receivables (today)", "amount": r2(ar)},
        {"item": "Payables (today)", "amount": r2(ap)}, {"item": "Stock value (today)", "amount": r2(stock or 0)}, {"item": "Total assets (today)", "amount": r2(pos["assets"])},
        {"item": "Total liabilities (today)", "amount": r2(pos["liabilities"])}, {"item": "Equity incl. current result (today)", "amount": r2(pos["equity"])}])
    out.note("Profit ratios use the period; liquidity, leverage, collection and payment days use today's balances. Bank/cash accounts are those whose name says bank or cash.")


@report("finance.pnl_comparison", "Profit and loss: this year vs last year", "finance",
        "Revenue and net profit by month for the period against the same months a year earlier, with the change.",
        period="this_year", tags=("year on year", "yoy", "compare years", "profit and loss comparison", "p&l comparison", "versus last year", "management report"))
async def pnl_comparison(ctx, out: Out):
    acc = await chart_of_accounts(ctx)
    ps, pe = years_back(ctx.start), years_back(ctx.end)
    lines = await je_lines(ctx, ps, ctx.end)
    cur = pl_totals(acc, lines, ctx.start, ctx.end, lambda ln: bucket_key(ln["date"], "month"))
    prv = pl_totals(acc, lines, ps, pe, lambda ln: bucket_key(ln["date"], "month"))
    labels = bucket_range(ctx.start, ctx.end, "month")
    rows = []
    for k in labels:
        c, p = cur.get(k, {}), prv.get(f"{int(k[:4]) - 1}{k[4:]}", {})
        rows.append({"month": k, "revenue": r2(c.get("Revenue", 0)), "revenue_ly": r2(p.get("Revenue", 0)), "revenue_chg": change_pct(c.get("Revenue", 0), p.get("Revenue", 0)),
                     "net": r2(net(c)), "net_ly": r2(net(p)), "net_chg": change_pct(net(c), net(p))})
    t = {f: r2(sum(r[f] for r in rows)) for f in ("revenue", "revenue_ly", "net", "net_ly")}
    t.update(month="Total", revenue_chg=change_pct(t["revenue"], t["revenue_ly"]), net_chg=change_pct(t["net"], t["net_ly"]))
    out.kpi("Revenue", t["revenue"], "money", change=t["revenue_chg"], hint="vs same months last year")
    out.kpi("Net profit", t["net"], "money", change=t["net_chg"], hint="vs same months last year")
    out.kpi("Revenue last year", t["revenue_ly"], "money")
    out.kpi("Net profit last year", t["net_ly"], "money")
    out.chart("bar", "Revenue by month: this year vs last year", labels, {"This year": [r["revenue"] for r in rows], "Last year": [r["revenue_ly"] for r in rows]})
    out.chart("bar", "Net profit by month: this year vs last year", labels, {"This year": [r["net"] for r in rows], "Last year": [r["net_ly"] for r in rows]})
    out.table("By month", [("month", "Month", "text"), ("revenue", "Revenue", "money"), ("revenue_ly", "Revenue last year", "money"), ("revenue_chg", "Change %", "pct"),
                           ("net", "Net profit", "money"), ("net_ly", "Net profit last year", "money"), ("net_chg", "Change %", "pct")], rows, total=t)
    out.note("Built from journal lines on income and expense accounts, the same basis as the profit and loss report.")


@report("finance.pnl_by_cost_centre", "Profit and loss by cost centre", "finance",
        "Revenue, costs and profit for each cost centre (profit centre / dimension 1), so each department's result is visible.",
        period="this_year", tags=("cost centre", "cost center", "profit centre", "profit center", "department", "dimension", "management report", "segment"))
async def pnl_by_cost_centre(ctx, out: Out):
    acc = await chart_of_accounts(ctx)
    names = await ctx.lookup("ProfitCenters", "CenterCode", "CenterCode,CenterName")
    lines = await je_lines(ctx, ctx.start, ctx.end)
    g = pl_totals(acc, lines, ctx.start, ctx.end, lambda ln: ln.get("dim") or "")
    rows = []
    for code, m in g.items():
        rows.append({"code": code or "-", "name": names.get(code, {}).get("CenterName") if code else "(no cost centre)", "revenue": r2(m.get("Revenue", 0)),
                     "cost_of_sales": r2(m.get("Cost of sales", 0)), "operating_expenses": r2(m.get("Operating expenses", 0)), "profit": r2(net(m))})
    rows.sort(key=lambda r: -r["profit"])
    out.kpi("Cost centres with activity", sum(1 for r in rows if r["code"] != "-"), "int")
    if rows:
        best, worst = rows[0], rows[-1]
        out.kpi("Most profitable", f"{best['name'] or best['code']}", "text")
        out.kpi("Weakest result", f"{worst['name'] or worst['code']}", "text")
    out.chart("bar", "Profit by cost centre", [r["name"] or r["code"] for r in rows[:12]], {"Profit": [r["profit"] for r in rows[:12]]})
    out.table("By cost centre", [("code", "Code", "text"), ("name", "Cost centre", "text"), ("revenue", "Revenue", "money"), ("cost_of_sales", "Cost of sales", "money"),
                                 ("operating_expenses", "Operating expenses", "money"), ("profit", "Profit", "money")], rows,
              total={"name": "Total", **{f: r2(sum(r[f] for r in rows)) for f in ("revenue", "cost_of_sales", "operating_expenses", "profit")}})
    if not any(r["code"] != "-" for r in rows):
        out.note("No journal lines carry a cost centre. Cost centres appear here once your postings use dimension 1.")


@report("banking.cash_position", "Cash position", "banking",
        "Balance of every bank and cash account today, with money in and out over the last 30 days.",
        params=[], tags=("cash position", "bank balances", "cash balance", "cash on hand", "liquidity", "management report"))
async def cash_position(ctx, out: Out):
    accounts = await cash_accounts(ctx)
    if not accounts:
        out.note("No bank or cash accounts were found (accounts whose name says bank or cash).")
        return
    lines = await je_lines(ctx, ctx.today - timedelta(days=30), ctx.today)
    rows = []
    for code, a in accounts.items():
        mine = [ln for ln in lines if ln["account"] == code]
        rows.append({"code": code, "name": a.get("Name"), "balance": r2(num(a.get("Balance"))), "in": r2(sum(ln["debit"] for ln in mine)), "out": r2(sum(ln["credit"] for ln in mine))})
    rows.sort(key=lambda r: -r["balance"])
    tot = {f: r2(sum(r[f] for r in rows)) for f in ("balance", "in", "out")}
    out.kpi("Total cash and bank", tot["balance"], "money")
    out.kpi("Money in (30 days)", tot["in"], "money")
    out.kpi("Money out (30 days)", tot["out"], "money")
    out.kpi("Net movement (30 days)", r2(tot["in"] - tot["out"]), "money")
    out.chart("bar", "Balance by account", [r["name"] or r["code"] for r in rows[:12]], {"Balance": [r["balance"] for r in rows[:12]]})
    out.table("Accounts", [("code", "Account", "text"), ("name", "Name", "text"), ("balance", "Balance", "money"), ("in", "In (30 days)", "money"), ("out", "Out (30 days)", "money")],
              rows, total={"name": "Total", **tot})


@report("sales.year_on_year", "Sales: this year vs last year", "sales",
        "Net sales by month for the period against the same months a year earlier, with growth.",
        period="this_year", tags=("year on year", "yoy", "sales growth", "compare years", "versus last year", "management report"))
async def sales_yoy(ctx, out: Out):
    ps, pe = years_back(ctx.start), years_back(ctx.end)
    cur, prv = defaultdict(float), defaultdict(float)
    for f in await load_sales(ctx, ctx.start, ctx.end):
        cur[bucket_key(f["date"], "month")] += f["net"]
    for f in await load_sales(ctx, ps, pe):
        prv[bucket_key(f["date"], "month")] += f["net"]
    labels = bucket_range(ctx.start, ctx.end, "month")
    rows = [{"month": k, "current": r2(cur[k]), "last_year": r2(prv[f"{int(k[:4]) - 1}{k[4:]}"]), "change": r2(cur[k] - prv[f"{int(k[:4]) - 1}{k[4:]}"]),
             "pct": change_pct(cur[k], prv[f"{int(k[:4]) - 1}{k[4:]}"])} for k in labels]
    a, b = r2(sum(cur[k] for k in labels)), r2(sum(r["last_year"] for r in rows))
    out.kpi("Net sales", a, "money", change=change_pct(a, b), hint="vs same months last year")
    out.kpi("Net sales last year", b, "money")
    out.kpi("Growth", r2(a - b), "money")
    out.chart("bar", "Net sales by month: this year vs last year", labels, {"This year": [r["current"] for r in rows], "Last year": [r["last_year"] for r in rows]})
    out.table("By month", [("month", "Month", "text"), ("current", "This year", "money"), ("last_year", "Last year", "money"), ("change", "Change", "money"), ("pct", "Change %", "pct")],
              rows, total={"month": "Total", "current": a, "last_year": b, "change": r2(a - b), "pct": change_pct(a, b)})


@report("hr.headcount", "Headcount and staff movement", "hr",
        "Active employees by department and branch, hires and leavers in the period, and average length of service. No salaries are shown.",
        period="this_year", tags=("headcount", "employees", "staff", "hr report", "hires", "leavers", "turnover", "management report"))
async def headcount(ctx, out: Out):
    emps = await ctx.rows("EmployeesInfo", select="EmployeeID,FirstName,LastName,Department,Branch,JobTitle,StartDate,TerminationDate,Active", tag="employees")
    deps = await ctx.lookup("Departments", "Code", "Code,Name")
    brs = await ctx.lookup("Branches", "Code", "Code,Name")
    if not emps:
        out.note("No employee records were returned. Employees may not be set up in SAP, or this user may not be allowed to read them.")
        return
    active = [e for e in emps if str(e.get("Active")).lower() in ("tyes", "yes", "true") and not parse_date(e.get("TerminationDate"))]
    hires = [e for e in emps if (d := parse_date(e.get("StartDate"))) and ctx.start <= d <= ctx.end]
    left = [e for e in emps if (d := parse_date(e.get("TerminationDate"))) and ctx.start <= d <= ctx.end]
    ten = [(ctx.today - d).days / 365.25 for e in active if (d := parse_date(e.get("StartDate")))]
    out.kpi("Active employees", len(active), "int")
    out.kpi("Hired in period", len(hires), "int")
    out.kpi("Left in period", len(left), "int")
    out.kpi("Average service", r2(sum(ten) / len(ten)) if ten else 0, "num", hint="years")
    out.kpi("Staff turnover", pct(len(left), len(active) + len(left)) or 0, "pct", hint="leavers / (active + leavers)")
    for title, key, look in (("By department", "Department", deps), ("By branch", "Branch", brs)):
        g = defaultdict(int)
        for e in active:
            v = e.get(key)
            g[(look.get(str(v), {}).get("Name") if v not in (None, -2, "-2") else None) or "(none)"] += 1
        rows = sorted(({"name": k, "count": v} for k, v in g.items()), key=lambda r: -r["count"])
        out.chart("bar", f"Active employees {title.lower()}", [r["name"] for r in rows[:12]], {"Employees": [r["count"] for r in rows[:12]]})
        out.table(title, [("name", title.split()[-1].title(), "text"), ("count", "Employees", "int")], rows, total={"name": "Total", "count": len(active)})
    mh, ml = defaultdict(int), defaultdict(int)
    for e in hires:
        mh[bucket_key(parse_date(e["StartDate"]), "month")] += 1
    for e in left:
        ml[bucket_key(parse_date(e["TerminationDate"]), "month")] += 1
    labels = bucket_range(ctx.start, ctx.end, "month")
    out.table("Hires and leavers by month", [("month", "Month", "text"), ("hired", "Hired", "int"), ("left", "Left", "int")],
              [{"month": k, "hired": mh[k], "left": ml[k]} for k in labels])


# ----------------------------------------------------------------------
PACK = (
    ("Financial results", "finance.profit_and_loss", "Revenue, gross profit, expenses and net profit with a monthly table"),
    ("Financial results", "finance.pnl_comparison", "This year against last year, month by month"),
    ("Financial results", "finance.pnl_by_cost_centre", "Result of each department / cost centre"),
    ("Financial results", "finance.expenses", "Where the money is spent"),
    ("Financial results", "finance.balance_sheet", "Assets, liabilities and equity"),
    ("Financial results", "finance.trial_balance", "Every account's balance for the audit trail"),
    ("Financial results", "finance.financial_ratios", "Margins, liquidity, leverage, collection and payment days"),
    ("Cash and banking", "banking.cash_position", "Cash and bank balances and 30-day movement"),
    ("Cash and banking", "finance.cash_flow", "Actual receipts and payments"),
    ("Cash and banking", "finance.cash_forecast", "Expected cash in and out from open invoices"),
    ("Cash and banking", "banking.unreconciled", "Bank lines not yet reconciled"),
    ("Receivables and payables", "finance.receivables_ageing", "Who owes you, by age"),
    ("Receivables and payables", "finance.payables_ageing", "What you owe, by age"),
    ("Receivables and payables", "finance.overdue_invoices", "Collection list"),
    ("Receivables and payables", "finance.credit_exposure", "Customers near or over their credit limit"),
    ("Receivables and payables", "finance.working_capital", "DSO, DPO and stock days"),
    ("Tax", "finance.vat_summary", "Output vs input VAT by month"),
    ("Sales", "sales.overview", "Sales summary for the period"),
    ("Sales", "sales.year_on_year", "Sales growth against last year"),
    ("Sales", "sales.by_customer", "Sales per customer"),
    ("Sales", "sales.by_item", "Sales per item"),
    ("Sales", "sales.by_salesperson", "Sales per salesperson"),
    ("Sales", "sales.margin_by_item", "Profit margin per item"),
    ("Sales", "sales.vs_budget", "Sales against budget"),
    ("Sales", "sales.order_backlog", "Orders still to deliver"),
    ("Purchasing", "purchasing.overview", "Purchases summary"),
    ("Purchasing", "purchasing.by_supplier", "Spend per supplier"),
    ("Purchasing", "purchasing.open_po_backlog", "Purchase orders still to receive"),
    ("Inventory", "inventory.valuation", "Stock value"),
    ("Inventory", "inventory.below_minimum", "Items to reorder"),
    ("Inventory", "inventory.slow_moving", "Stock that is not selling"),
    ("Inventory", "inventory.abc", "Which items matter most"),
    ("People", "hr.headcount", "Headcount, hires and leavers"),
    ("Control", "controls.unusual_journals" if "controls.unusual_journals" in REPORTS else "finance.unusual_journals", "Journal entries that look unusual"),
    ("Control", "master.data_quality", "Gaps and errors in master data"),
)


@report("exec.management_pack", "Management report pack", "executive",
        "The monthly pack for management and the board: results, cash, receivables and payables, stock, plus an index of every report a manager needs, by area.",
        period="this_month", tags=("management report", "management reports", "management pack", "board pack", "board report", "monthly report", "reporting pack", "all reports"))
async def management_pack(ctx, out: Out):
    ps, pe = previous_period(ctx.start, ctx.end)
    acc = await chart_of_accounts(ctx)
    lines = await je_lines(ctx, ps, ctx.end)
    cur = pl_totals(acc, lines, ctx.start, ctx.end)["all"]
    prv = pl_totals(acc, lines, ps, pe)["all"]
    rev, gp, npf = cur.get("Revenue", 0), gross(cur), net(cur)
    out.kpi("Revenue", r2(rev), "money", change=change_pct(rev, prv.get("Revenue", 0)), hint="vs previous period")
    out.kpi("Gross profit", r2(gp), "money", hint=f"{pct(gp, rev) or 0}% margin")
    out.kpi("Net profit", r2(npf), "money", change=change_pct(npf, net(prv)), hint=f"{pct(npf, rev) or 0}% of revenue")
    pos = balance_position(acc)
    position = []
    try:
        cash = sum(num(a.get("Balance")) for a in (await cash_accounts(ctx)).values())
        out.kpi("Cash and bank", r2(cash), "money")
        position.append({"item": "Cash and bank", "amount": r2(cash)})
    except Exception as exc:
        ctx.warnings.append(f"Cash could not be read: {exc}")
    for label, side in (("Receivables", "ar"), ("Payables", "ap")):
        try:
            rows = await open_items(ctx, side)
            tot, late = r2(sum(r["outstanding"] for r in rows)), r2(sum(r["outstanding"] for r in rows if r["late"] > 0))
            out.kpi(f"{label} overdue", late, "money", hint=f"of {tot:,.2f} outstanding")
            position += [{"item": f"{label} outstanding", "amount": tot}, {"item": f"{label} overdue", "amount": late}]
        except Exception as exc:
            ctx.warnings.append(f"{label} could not be read: {exc}")
    try:
        stock = r2(sum(r["value"] for r in await stock_rows(ctx, None, True)))
        out.kpi("Stock value", stock, "money")
        position.append({"item": "Stock value", "amount": stock})
    except Exception as exc:
        ctx.warnings.append(f"Stock could not be read: {exc}")
    position += [{"item": "Total assets", "amount": r2(pos["assets"])}, {"item": "Total liabilities", "amount": r2(pos["liabilities"])},
                 {"item": "Equity (incl. current result)", "amount": r2(pos["equity"])}]
    perf = []
    for label, f in (("Revenue", lambda m: m.get("Revenue", 0)), ("Cost of sales", lambda m: m.get("Cost of sales", 0)), ("Gross profit", gross),
                     ("Operating expenses", lambda m: m.get("Operating expenses", 0)), ("Net profit", net)):
        a, b = f(cur), f(prv)
        perf.append({"line": label, "current": r2(a), "previous": r2(b), "change": r2(a - b), "pct": change_pct(a, b)})
    out.chart("bar", "Result for the period vs the previous period", [r["line"] for r in perf], {"This period": [r["current"] for r in perf], "Previous": [r["previous"] for r in perf]})
    out.table("Results", [("line", "", "text"), ("current", "This period", "money"), ("previous", "Previous period", "money"), ("change", "Change", "money"), ("pct", "Change %", "pct")], perf)
    out.table("Financial position today", [("item", "", "text"), ("amount", "Amount", "money")], position)
    index = [{"area": area, "report": REPORTS[rid].title, "id": rid, "answers": what} for area, rid, what in PACK if rid in REPORTS]
    out.table("Reports for management (ask MIKE for any of them by name)", [("area", "Area", "text"), ("report", "Report", "text"), ("id", "Report id", "text"), ("answers", "What it tells you", "text")], index)
    out.note(f"{len(index)} of the {len(REPORTS)} reports in MIKE are listed as the usual management set; the rest are on the Reports screen.")
