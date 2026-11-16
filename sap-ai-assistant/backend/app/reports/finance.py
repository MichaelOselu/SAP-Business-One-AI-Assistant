"""Finance reports: ageing, statements, collections, cash flow and forecast, working capital, P&L, trial balance, balance sheet, VAT."""
from collections import defaultdict
from datetime import date, timedelta

from app.reports.engine import (
    Out, Param, auto_table, bucket_key, bucket_range, change_pct, div, group, num, parse_date, previous_period, pct, r2, report,
    top_chart, yes,
)
from app.reports.sales import P_TOP, load_sales
from app.reports.purchasing import load_purchases

BUCKETS = ("current", "1-30", "31-60", "61-90", "90+")
P_PARTNER_C = Param("customer", "Customer code", "text", lookup="customer", required=True)
P_PARTNER_S = Param("supplier", "Supplier code", "text", lookup="supplier", required=True)


def bucket_of(days_overdue: int) -> str:
    return BUCKETS[0] if days_overdue <= 0 else BUCKETS[1] if days_overdue <= 30 else BUCKETS[2] if days_overdue <= 60 else BUCKETS[3] if days_overdue <= 90 else BUCKETS[4]


async def open_items(ctx, side: str, partner: str | None = None):
    """Open invoices (+) and credit memos (-) with outstanding amount and days overdue, as of today."""
    inv_e, crd_e = ("Invoices", "CreditNotes") if side == "ar" else ("PurchaseInvoices", "PurchaseCreditNotes")
    flt = [f"CardCode eq '{partner.replace(chr(39), chr(39) * 2)}'"] if partner else None
    rows = []
    for kind, sign, entity in (("Invoice", 1, inv_e), ("Credit memo", -1, crd_e)):
        for d in await ctx.docs(entity, status="open", filters=flt, tag=f"open {entity}"):
            if partner and d.get("CardCode") != partner:
                continue
            out_amt = (num(d.get("DocTotal")) - num(d.get("PaidToDate"))) * sign
            if abs(out_amt) < 0.005:
                continue
            due = parse_date(d.get("DocDueDate")) or parse_date(d.get("DocDate"))
            late = (ctx.today - due).days if due else 0
            rows.append({"type": kind, "doc": d.get("DocNum"), "entry": d.get("DocEntry"), "code": d.get("CardCode"), "name": d.get("CardName") or d.get("CardCode"),
                         "date": d.get("DocDate"), "due": due.isoformat() if due else None, "total": r2(num(d.get("DocTotal")) * sign),
                         "outstanding": r2(out_amt), "late": late, "bucket": bucket_of(late), "ref": d.get("NumAtCard")})
    return rows


def _ageing(ctx, out: Out, rows, who, what):
    total = sum(r["outstanding"] for r in rows)
    overdue = sum(r["outstanding"] for r in rows if r["late"] > 0)
    by_b = {b: sum(r["outstanding"] for r in rows if r["bucket"] == b) for b in BUCKETS}
    out.kpi(f"{what} outstanding", r2(total), "money")
    out.kpi("Overdue", r2(overdue), "money", hint=f"{pct(overdue, total) or 0}% of outstanding")
    out.kpi("Over 90 days", r2(by_b["90+"]), "money")
    out.kpi("Open documents", len(rows), "int")
    wlate = div(sum(r["late"] * r["outstanding"] for r in rows if r["late"] > 0), overdue)
    out.kpi("Avg days overdue (weighted)", r2(wlate), "days")
    out.chart("bar", f"{what} by days overdue", list(BUCKETS), {"Outstanding": [by_b[b] for b in BUCKETS]})
    g = group(rows, lambda r: r["code"])
    prow = []
    for code, v in g.items():
        x = {"name": v[0]["name"], "code": code, "total": r2(sum(r["outstanding"] for r in v)), "docs": len(v)}
        for b in BUCKETS:
            x[b] = r2(sum(r["outstanding"] for r in v if r["bucket"] == b))
        prow.append(x)
    prow.sort(key=lambda r: -r["total"])
    top_chart(out, f"Top {who.lower()}s by amount outstanding", prow, "name", "total", n=10)
    cols = [("name", who, "text"), ("code", "Code", "text"), ("current", "Current", "money"), ("1-30", "1-30", "money"), ("31-60", "31-60", "money"),
            ("61-90", "61-90", "money"), ("90+", "90+", "money"), ("total", "Total", "money"), ("docs", "Documents", "int")]
    out.table(f"Ageing by {who.lower()}", cols, prow, total={"name": "Total", **{b: r2(by_b[b]) for b in BUCKETS}, "total": r2(total)})
    out.drill("sales_invoice" if who == "Customer" else "purchase_invoice", status="open", period=False, label="Show open invoices")
    out.note("Outstanding = document total minus amount paid; credit memos are netted. Days overdue are counted from the due date, as of today. Local currency.")


@report("finance.receivables_ageing", "Receivables ageing", "finance", "Who owes you what, bucketed by days overdue (current, 1-30, 31-60, 61-90, 90+), per customer.",
        tags=("ageing", "aging", "debtors", "ar", "accounts receivable", "overdue", "outstanding"))
async def receivables_ageing(ctx, out: Out):
    _ageing(ctx, out, await open_items(ctx, "ar"), "Customer", "Receivables")


@report("finance.payables_ageing", "Payables ageing", "finance", "What you owe suppliers, bucketed by days overdue, per supplier.",
        tags=("ageing", "aging", "creditors", "ap", "accounts payable", "overdue", "bills"))
async def payables_ageing(ctx, out: Out):
    _ageing(ctx, out, await open_items(ctx, "ap"), "Supplier", "Payables")


def _overdue_list(side, who):
    async def run(ctx, out: Out):
        rows = [r for r in await open_items(ctx, side) if r["late"] >= ctx.p["min_days"]]
        rows.sort(key=lambda r: (-r["late"], -r["outstanding"]))
        out.kpi("Overdue documents", len(rows), "int")
        out.kpi("Overdue amount", r2(sum(r["outstanding"] for r in rows)), "money")
        out.kpi("Oldest (days)", max((r["late"] for r in rows), default=0), "days")
        g = group(rows, lambda r: r["name"])
        top = sorted(({"name": k, "v": r2(sum(r["outstanding"] for r in v))} for k, v in g.items()), key=lambda r: -r["v"])
        top_chart(out, f"Overdue by {who.lower()}", top, "name", "v", n=10)
        out.table("Overdue documents", [("name", who, "text"), ("type", "Type", "text"), ("doc", "Document", "int"), ("ref", "Reference", "text"), ("date", "Date", "date"),
                                        ("due", "Due", "date"), ("late", "Days overdue", "days"), ("outstanding", "Outstanding", "money")], rows)
    return run


report("finance.overdue_invoices", "Overdue customer invoices", "finance", "Every unpaid customer invoice past its due date, oldest first: your collection list.",
       params=[Param("min_days", "At least this many days overdue", "int", 1, minimum=1, maximum=3650)], tags=("collections", "overdue", "dunning", "chase", "late payers"))(_overdue_list("ar", "Customer"))
report("finance.overdue_bills", "Overdue supplier bills", "finance", "Every unpaid supplier invoice past its due date: what to pay first.",
       params=[Param("min_days", "At least this many days overdue", "int", 1, minimum=1, maximum=3650)], tags=("payments due", "overdue", "bills", "pay supplier"))(_overdue_list("ap", "Supplier"))


# ----------------------------------------------------------------------
# Payments (incoming / outgoing)
# ----------------------------------------------------------------------
def payment_total(p) -> float:
    direct = num(p.get("CashSum")) + num(p.get("TransferSum")) + sum(num(c.get("CheckSum")) for c in p.get("PaymentChecks") or []) \
        + sum(num(c.get("CreditSum")) for c in p.get("PaymentCreditCards") or [])
    return direct or sum(num(i.get("SumApplied")) for i in p.get("PaymentInvoices") or [])


def payment_method(p) -> str:
    if num(p.get("TransferSum")):
        return "Bank transfer"
    if p.get("PaymentChecks"):
        return "Check"
    if p.get("PaymentCreditCards"):
        return "Credit card"
    if num(p.get("CashSum")):
        return "Cash"
    return "Other"


async def load_payments(ctx, entity, start, end):
    rows = await ctx.docs(entity, start=start, end=end, select="", tag=entity)
    return [{"date": parse_date(p.get("DocDate")), "doc": p.get("DocNum"), "entry": p.get("DocEntry"), "code": p.get("CardCode"), "name": p.get("CardName") or p.get("CardCode"),
             "amount": payment_total(p), "method": payment_method(p), "ref": p.get("TransferReference") or p.get("Remarks"), "raw": p} for p in rows
            if str(p.get("DocType", "rCustomer")) in {"rCustomer", "rSupplier", ""} or True]


def _payments_report(rid, title, what, entity, who, verb):
    @report(rid, title, "finance", what, params=[P_TOP], period="this_year", tags=("payments", "cash", verb))
    async def run(ctx, out: Out):
        rows = await load_payments(ctx, entity, ctx.start, ctx.end)
        total = sum(r["amount"] for r in rows)
        out.kpi(f"Total {verb}", r2(total), "money")
        out.kpi("Payments", len(rows), "int")
        out.kpi("Average payment", r2(div(total, len(rows))), "money")
        grain = "month"
        labels = bucket_range(ctx.start, ctx.end, grain)
        m = defaultdict(float)
        for r in rows:
            m[bucket_key(r["date"], grain)] += r["amount"]
        out.chart("bar", f"{verb.capitalize()} by month", labels, {verb.capitalize(): [m.get(k, 0) for k in labels]})
        gm = group(rows, lambda r: r["method"])
        if len(gm) > 1:
            out.chart("doughnut", "By payment method", list(gm), {"Amount": [sum(r["amount"] for r in v) for v in gm.values()]})
        gp = group(rows, lambda r: r["name"])
        prow = sorted(({"name": k, "n": len(v), "amount": r2(sum(r["amount"] for r in v)), "share": pct(sum(r["amount"] for r in v), total),
                        "last": max(r["date"] for r in v if r["date"]).isoformat() if any(r["date"] for r in v) else None} for k, v in gp.items()), key=lambda r: -r["amount"])
        top_chart(out, f"Top {who.lower()}s", prow, "name", "amount", n=10)
        out.table(f"By {who.lower()}", [("name", who, "text"), ("n", "Payments", "int"), ("amount", "Amount", "money"), ("share", "Share", "pct"), ("last", "Last payment", "date")],
                  prow[: ctx.p["top"]], total={"name": "Total", "amount": r2(total)})
        out.table("Payments", [("date", "Date", "date"), ("doc", "No.", "int"), ("name", who, "text"), ("method", "Method", "text"), ("ref", "Reference", "text"), ("amount", "Amount", "money")],
                  [{**{k: (r[k].isoformat() if k == "date" and r[k] else r[k]) for k in ("date", "doc", "name", "method", "ref")}, "amount": r2(r["amount"])}
                   for r in sorted(rows, key=lambda r: (r["date"] or date.min), reverse=True)])
    return run


_payments_report("finance.collections", "Customer payments received (collections)", "Money received from customers by month, customer and payment method.",
                 "IncomingPayments", "Customer", "received")
_payments_report("finance.payments_made", "Supplier payments made", "Money paid to suppliers by month, supplier and payment method.",
                 "VendorPayments", "Supplier", "paid")


@report("finance.cash_flow", "Cash flow (actual receipts and payments)", "finance",
        "Money in from customers against money out to suppliers, per month, with running net cash movement.",
        period="last_12_months", tags=("cash flow", "cashflow", "receipts", "payments", "net cash"))
async def cash_flow(ctx, out: Out):
    rin = await load_payments(ctx, "IncomingPayments", ctx.start, ctx.end)
    rout = await load_payments(ctx, "VendorPayments", ctx.start, ctx.end)
    labels = bucket_range(ctx.start, ctx.end, "month")
    a, b = defaultdict(float), defaultdict(float)
    for r in rin:
        a[bucket_key(r["date"], "month")] += r["amount"]
    for r in rout:
        b[bucket_key(r["date"], "month")] += r["amount"]
    cum, rows = 0.0, []
    for k in labels:
        net = a.get(k, 0) - b.get(k, 0)
        cum += net
        rows.append({"month": k, "in": r2(a.get(k, 0)), "out": r2(b.get(k, 0)), "net": r2(net), "cum": r2(cum)})
    ti, to = sum(a.values()), sum(b.values())
    out.kpi("Cash received", r2(ti), "money")
    out.kpi("Cash paid out", r2(to), "money")
    out.kpi("Net cash movement", r2(ti - to), "money")
    out.chart("bar", "Receipts vs payments by month", labels, {"Received": [a.get(k, 0) for k in labels], "Paid": [b.get(k, 0) for k in labels]})
    out.chart("line", "Cumulative net cash", labels, {"Cumulative": [r["cum"] for r in rows]})
    out.table("By month", [("month", "Month", "text"), ("in", "Received", "money"), ("out", "Paid", "money"), ("net", "Net", "money"), ("cum", "Cumulative", "money")], rows,
              total={"month": "Total", "in": r2(ti), "out": r2(to), "net": r2(ti - to)})
    out.note("Customer and supplier payments only (IncomingPayments / VendorPayments). Bank charges, journal entries and deposits are not included.")


@report("finance.cash_forecast", "Cash forecast (from open invoices)", "finance",
        "Expected receipts from open customer invoices and payments due on supplier invoices, week by week, plus what is already overdue.",
        params=[Param("weeks", "Weeks ahead", "int", 12, minimum=2, maximum=52)], tags=("forecast", "liquidity", "cash flow", "projected", "due dates"))
async def cash_forecast(ctx, out: Out):
    ar, ap = await open_items(ctx, "ar"), await open_items(ctx, "ap")
    weeks = ctx.p["weeks"]
    start = ctx.today - timedelta(days=ctx.today.weekday())
    labels = ["Overdue"] + [(start + timedelta(weeks=i)).isoformat() for i in range(weeks)] + ["Later"]

    def slot(due):
        d = parse_date(due)
        if d is None or d < ctx.today:
            return "Overdue"
        i = (d - start).days // 7
        return labels[1 + i] if i < weeks else "Later"

    rin, rout = defaultdict(float), defaultdict(float)
    for r in ar:
        rin[slot(r["due"])] += r["outstanding"]
    for r in ap:
        rout[slot(r["due"])] += r["outstanding"]
    cum, rows = 0.0, []
    for k in labels:
        net = rin.get(k, 0) - rout.get(k, 0)
        cum += net
        rows.append({"week": "Week of " + k if k[:1].isdigit() else k, "in": r2(rin.get(k, 0)), "out": r2(rout.get(k, 0)), "net": r2(net), "cum": r2(cum)})
    out.kpi("Expected receipts", r2(sum(rin.values())), "money", hint=f"{r2(rin.get('Overdue', 0)):,} already overdue")
    out.kpi("Payments due", r2(sum(rout.values())), "money", hint=f"{r2(rout.get('Overdue', 0)):,} already overdue")
    out.kpi("Net position", r2(sum(rin.values()) - sum(rout.values())), "money")
    out.chart("bar", "Expected receipts vs payments by due week", labels, {"Receipts": [rin.get(k, 0) for k in labels], "Payments": [rout.get(k, 0) for k in labels]})
    out.chart("line", "Cumulative net position", labels, {"Cumulative": [r["cum"] for r in rows]})
    out.table("By due week", [("week", "Due", "text"), ("in", "Receipts", "money"), ("out", "Payments", "money"), ("net", "Net", "money"), ("cum", "Cumulative", "money")], rows)
    out.note("Assumes every open invoice is paid exactly on its due date. Overdue items are shown as due now. Does not include orders not yet invoiced, payroll or tax.")


@report("finance.payment_behaviour", "Customer payment behaviour", "finance",
        "How long each customer really takes to pay, against their terms: average days to pay and share paid on time.",
        params=[P_TOP], period="last_12_months", tags=("days to pay", "payment terms", "late payers", "credit risk", "dso"))
async def payment_behaviour(ctx, out: Out):
    pays = await ctx.docs("IncomingPayments", start=ctx.start, end=ctx.end, select="", tag="incoming payments")
    inv = await ctx.docs("Invoices", start=ctx.start - timedelta(days=400), end=ctx.end, select="DocEntry,DocNum,DocDate,DocDueDate,CardCode,CardName,Cancelled", tag="A/R invoices")
    by_entry = {num(i.get("DocEntry")): i for i in inv}
    rows = []
    for p in pays:
        pd = parse_date(p.get("DocDate"))
        for ap in p.get("PaymentInvoices") or []:
            if str(ap.get("InvoiceType")) not in {"it_Invoice", "13", "13.0"} and ap.get("InvoiceType") is not None:
                continue
            i = by_entry.get(num(ap.get("DocEntry")))
            if not i or not pd:
                continue
            idate, due = parse_date(i.get("DocDate")), parse_date(i.get("DocDueDate"))
            if not idate:
                continue
            rows.append({"code": i.get("CardCode"), "name": i.get("CardName") or i.get("CardCode"), "days": (pd - idate).days,
                         "late": max(0, (pd - due).days) if due else 0, "amount": num(ap.get("SumApplied")), "on_time": (pd <= due) if due else True})
    g = group(rows, lambda r: r["code"])
    crow = sorted(({"name": v[0]["name"], "code": k, "n": len(v), "amount": r2(sum(r["amount"] for r in v)),
                    "avg": r2(div(sum(r["days"] * r["amount"] for r in v), sum(r["amount"] for r in v))),
                    "late": r2(div(sum(r["late"] * r["amount"] for r in v), sum(r["amount"] for r in v))),
                    "ontime": pct(sum(1 for r in v if r["on_time"]), len(v))} for k, v in g.items()), key=lambda r: -(r["late"] or 0))
    tot = sum(r["amount"] for r in rows)
    out.kpi("Payments matched to invoices", len(rows), "int")
    out.kpi("Average days to pay", r2(div(sum(r["days"] * r["amount"] for r in rows), tot)), "days", hint="amount-weighted, from invoice date")
    out.kpi("Paid on time", pct(sum(1 for r in rows if r["on_time"]), len(rows)), "pct")
    out.kpi("Average days late", r2(div(sum(r["late"] * r["amount"] for r in rows), tot)), "days")
    top_chart(out, "Slowest payers (avg days late)", [{**r, "late": r["late"] or 0} for r in crow], "name", "late", n=10)
    out.table("By customer", [("name", "Customer", "text"), ("code", "Code", "text"), ("n", "Invoices paid", "int"), ("amount", "Amount", "money"),
                              ("avg", "Avg days to pay", "days"), ("late", "Avg days late", "days"), ("ontime", "Paid on time", "pct")], crow[: ctx.p["top"] * 2])
    out.note("Matched through the invoices listed on each incoming payment; payments on account are not included.")


@report("finance.credit_exposure", "Credit limit and exposure", "finance",
        "Customer balances against their credit limits, including open orders, with customers over their limit flagged.",
        params=[Param("only_flagged", "Only customers near or over limit", "bool", False), P_TOP], tags=("credit limit", "credit risk", "exposure", "balance"))
async def credit_exposure(ctx, out: Out):
    bps = await ctx.rows("BusinessPartners", select="CardCode,CardName,CurrentAccountBalance,OpenOrdersBalance,CreditLimit,Valid,Frozen", filter="CardType eq 'cCustomer'", tag="customers")
    rows = []
    for b in bps:
        bal, orders, limit = num(b.get("CurrentAccountBalance")), num(b.get("OpenOrdersBalance")), num(b.get("CreditLimit"))
        if not bal and not orders and not limit:
            continue
        exposure = bal + orders
        util = pct(exposure, limit) if limit else None
        status = "Over limit" if limit and exposure > limit else "Near limit" if limit and exposure > 0.8 * limit else "No limit set" if not limit and exposure > 0 else "OK"
        rows.append({"name": b.get("CardName") or b.get("CardCode"), "code": b.get("CardCode"), "balance": r2(bal), "orders": r2(orders), "exposure": r2(exposure),
                     "limit": r2(limit) if limit else None, "util": util, "status": status, "frozen": "Yes" if yes(b.get("Frozen")) else ""})
    if ctx.p["only_flagged"]:
        rows = [r for r in rows if r["status"] in ("Over limit", "Near limit")]
    rows.sort(key=lambda r: (-(r["util"] or 0), -r["exposure"]))
    out.kpi("Total receivable balance", r2(sum(r["balance"] for r in rows)), "money")
    out.kpi("Open orders (not yet invoiced)", r2(sum(r["orders"] for r in rows)), "money")
    out.kpi("Over limit", sum(1 for r in rows if r["status"] == "Over limit"), "int")
    out.kpi("Near limit (80%+)", sum(1 for r in rows if r["status"] == "Near limit"), "int")
    top_chart(out, "Highest exposure", sorted(rows, key=lambda r: -r["exposure"]), "name", "exposure", n=10)
    out.table("Customers", [("name", "Customer", "text"), ("code", "Code", "text"), ("balance", "Balance", "money"), ("orders", "Open orders", "money"), ("exposure", "Exposure", "money"),
                            ("limit", "Credit limit", "money"), ("util", "Used", "pct"), ("status", "Status", "text"), ("frozen", "Frozen", "text")], rows[: ctx.p["top"] * 4])


# ----------------------------------------------------------------------
# Statements
# ----------------------------------------------------------------------
async def _statement(ctx, out: Out, side: str, code: str):
    inv_e, crd_e, pay_e = ("Invoices", "CreditNotes", "IncomingPayments") if side == "ar" else ("PurchaseInvoices", "PurchaseCreditNotes", "VendorPayments")
    esc = code.replace("'", "''")
    flt = [f"CardCode eq '{esc}'"]
    ev = []
    for kind, sign, entity in (("Invoice", 1, inv_e), ("Credit memo", -1, crd_e)):
        for d in await ctx.docs(entity, filters=flt, tag=entity):
            if d.get("CardCode") != code:
                continue
            amt = num(d.get("DocTotal")) * sign
            ev.append({"date": parse_date(d.get("DocDate")), "type": kind, "doc": d.get("DocNum"), "ref": d.get("NumAtCard"), "debit": amt if amt > 0 else 0.0, "credit": -amt if amt < 0 else 0.0,
                       "due": d.get("DocDueDate")})
    for p in await ctx.docs(pay_e, filters=flt, select="", tag=pay_e):
        if p.get("CardCode") != code:
            continue
        ev.append({"date": parse_date(p.get("DocDate")), "type": "Payment", "doc": p.get("DocNum"), "ref": p.get("TransferReference"), "debit": 0.0, "credit": payment_total(p), "due": None})
    ev.sort(key=lambda e: (e["date"] or date.min, str(e["type"])))
    opening = sum(e["debit"] - e["credit"] for e in ev if e["date"] and e["date"] < ctx.start)
    bal, rows = opening, [{"date": ctx.start.isoformat(), "type": "Opening balance", "doc": None, "ref": None, "debit": None, "credit": None, "balance": r2(opening)}]
    period = [e for e in ev if e["date"] and ctx.start <= e["date"] <= ctx.end]
    for e in period:
        bal += e["debit"] - e["credit"]
        rows.append({"date": e["date"].isoformat(), "type": e["type"], "doc": e["doc"], "ref": e["ref"], "debit": r2(e["debit"]) or None, "credit": r2(e["credit"]) or None, "balance": r2(bal)})
    name = None
    bp = await ctx.rows("BusinessPartners", select="CardCode,CardName", filter=f"CardCode eq '{esc}'", tag="business partner")
    if bp:
        name = bp[0].get("CardName")
    out.kpi("Opening balance", r2(opening), "money")
    out.kpi("Invoiced" if side == "ar" else "Billed", r2(sum(e["debit"] for e in period)), "money")
    out.kpi("Credits and payments", r2(sum(e["credit"] for e in period)), "money")
    out.kpi("Closing balance", r2(bal), "money")
    open_rows = await open_items(ctx, side, code)
    out.kpi("Overdue", r2(sum(r["outstanding"] for r in open_rows if r["late"] > 0)), "money")
    out.table(f"Statement for {code}" + (f" · {name}" if name else ""), [("date", "Date", "date"), ("type", "Type", "text"), ("doc", "No.", "int"), ("ref", "Reference", "text"),
                                                                      ("debit", "Debit" if side == "ar" else "Billed", "money"), ("credit", "Credit" if side == "ar" else "Paid / credited", "money"),
                                                                      ("balance", "Balance", "money")], rows)
    out.table("Open items", [("type", "Type", "text"), ("doc", "No.", "int"), ("date", "Date", "date"), ("due", "Due", "date"), ("late", "Days overdue", "days"), ("outstanding", "Outstanding", "money")],
              sorted(open_rows, key=lambda r: -r["late"]))
    if not ev:
        out.note(f"No documents found for {code}.")
    out.note("Built from invoices, credit memos and payments. Journal entries posted directly to the partner's account are not included.")


@report("finance.customer_statement", "Customer statement", "finance", "Every invoice, credit memo and payment for one customer with a running balance and open items.",
        params=[P_PARTNER_C], period="this_year", tags=("statement", "account", "ledger", "customer account"))
async def customer_statement(ctx, out: Out):
    await _statement(ctx, out, "ar", ctx.p["customer"])


@report("finance.supplier_statement", "Supplier statement", "finance", "Every bill, credit memo and payment for one supplier with a running balance and open items.",
        params=[P_PARTNER_S], period="this_year", tags=("statement", "account", "ledger", "supplier account"))
async def supplier_statement(ctx, out: Out):
    await _statement(ctx, out, "ap", ctx.p["supplier"])


@report("finance.working_capital", "Working capital (DSO, DPO, DIO)", "finance",
        "Receivables, payables and inventory, and how many days of sales, purchases and cost of sales they represent.",
        params=[Param("days", "Measure over (days)", "int", 90, minimum=30, maximum=365)], tags=("dso", "dpo", "dio", "cash conversion", "working capital", "days sales outstanding"))
async def working_capital(ctx, out: Out):
    from app.reports.inventory import stock_rows
    days = ctx.p["days"]
    s = ctx.today - timedelta(days=days - 1)
    ar = sum(r["outstanding"] for r in await open_items(ctx, "ar"))
    ap = sum(r["outstanding"] for r in await open_items(ctx, "ap"))
    sales = sum(f["total"] for f in await load_sales(ctx, s, ctx.today) if f["kind"] == "invoice") + sum(f["total"] for f in await load_sales(ctx, s, ctx.today) if f["kind"] == "credit")
    purchases = sum(f["total"] for f in await load_purchases(ctx, s, ctx.today))
    inv_value = sum(r["value"] for r in await stock_rows(ctx, None, False))
    lines = await load_sales(ctx, s, ctx.today, lines=True)
    cogs = sum((f["net"] - f["profit"]) for f in lines if f["profit"] is not None)
    dso = div(ar, sales / days) if sales else None
    dpo = div(ap, purchases / days) if purchases else None
    dio = div(inv_value, cogs / days) if cogs else None
    ccc = None if None in (dso, dpo, dio) else dso + dio - dpo
    out.kpi("DSO (days sales outstanding)", r2(dso), "days")
    out.kpi("DPO (days payables outstanding)", r2(dpo), "days")
    out.kpi("DIO (days inventory)", r2(dio), "days")
    out.kpi("Cash conversion cycle", r2(ccc), "days", hint="DSO + DIO - DPO")
    out.kpi("Net working capital", r2(ar + inv_value - ap), "money", hint="receivables + inventory - payables")
    out.chart("bar", "Working capital components", ["Receivables", "Inventory", "Payables"], {"Amount": [ar, inv_value, ap]})
    out.table("Components", [("name", "Measure", "text"), ("value", "Value", "money"), ("basis", "Basis", "text")], [
        {"name": "Receivables outstanding", "value": r2(ar), "basis": "open invoices less credit memos"},
        {"name": "Payables outstanding", "value": r2(ap), "basis": "open supplier invoices less credit memos"},
        {"name": "Inventory value", "value": r2(inv_value), "basis": "average cost x stock on hand"},
        {"name": f"Sales, last {days} days (incl. VAT)", "value": r2(sales), "basis": "invoices less credit memos"},
        {"name": f"Purchases, last {days} days (incl. VAT)", "value": r2(purchases), "basis": "supplier invoices less credit memos"},
        {"name": f"Cost of sales, last {days} days", "value": r2(cogs), "basis": "SAP line gross profit (sales less cost)"}])
    if dio is None:
        out.note("DIO needs SAP's line gross profit (item cost) on invoices; it could not be calculated here.")


# ----------------------------------------------------------------------
# VAT
# ----------------------------------------------------------------------
@report("finance.vat_summary", "VAT summary (output vs input)", "finance", "VAT charged on sales against VAT paid on purchases, per month, and the net amount payable.",
        period="this_year", tags=("vat", "tax", "gst", "sales tax", "output tax", "input tax"))
async def vat_summary(ctx, out: Out):
    sales = await load_sales(ctx, ctx.start, ctx.end)
    purch = await load_purchases(ctx, ctx.start, ctx.end)
    inv = await ctx.docs("Invoices", start=ctx.start, end=ctx.end, tag="A/R invoices")
    crd = await ctx.docs("CreditNotes", start=ctx.start, end=ctx.end, tag="A/R credit memos")
    pinv = await ctx.docs("PurchaseInvoices", start=ctx.start, end=ctx.end, tag="A/P invoices")
    pcrd = await ctx.docs("PurchaseCreditNotes", start=ctx.start, end=ctx.end, tag="A/P credit memos")
    del sales, purch
    o, i, base_o, base_i = defaultdict(float), defaultdict(float), defaultdict(float), defaultdict(float)
    for docs, sign, vat, base in ((inv, 1, o, base_o), (crd, -1, o, base_o), (pinv, 1, i, base_i), (pcrd, -1, i, base_i)):
        for d in docs:
            k = bucket_key(d.get("DocDate"), "month")
            vat[k] += sign * num(d.get("VatSum"))
            base[k] += sign * (num(d.get("DocTotal")) - num(d.get("VatSum")))
    labels = bucket_range(ctx.start, ctx.end, "month")
    rows = [{"month": k, "sales": r2(base_o.get(k, 0)), "output": r2(o.get(k, 0)), "purchases": r2(base_i.get(k, 0)), "input": r2(i.get(k, 0)), "net": r2(o.get(k, 0) - i.get(k, 0))} for k in labels]
    out.kpi("Output VAT (sales)", r2(sum(o.values())), "money")
    out.kpi("Input VAT (purchases)", r2(sum(i.values())), "money")
    out.kpi("Net VAT payable", r2(sum(o.values()) - sum(i.values())), "money", hint="negative = refund due")
    out.chart("bar", "Output vs input VAT by month", labels, {"Output VAT": [o.get(k, 0) for k in labels], "Input VAT": [i.get(k, 0) for k in labels]})
    out.table("VAT by month", [("month", "Month", "text"), ("sales", "Net sales", "money"), ("output", "Output VAT", "money"), ("purchases", "Net purchases", "money"),
                               ("input", "Input VAT", "money"), ("net", "Net payable", "money")], rows,
              total={"month": "Total", "output": r2(sum(o.values())), "input": r2(sum(i.values())), "net": r2(sum(o.values()) - sum(i.values()))})
    out.note("Taken from the VAT amount on A/R and A/P invoices and credit memos. Your official VAT return may include other postings.")


# ----------------------------------------------------------------------
# General ledger based reports
# ----------------------------------------------------------------------
async def chart_of_accounts(ctx):
    return await ctx.lookup("ChartOfAccounts", "Code", "Code,Name,AccountType,GroupMask,Balance,CashAccount,ActiveAccount,AcctCurrency")


async def je_lines(ctx, start, end):
    entries = await ctx.docs("JournalEntries", start=start, end=end, date_field="ReferenceDate", include_cancelled=True,
                             select="JdtNum,ReferenceDate,Memo,Reference,JournalEntryLines", tag="journal entries")
    out = []
    for e in entries:
        d = parse_date(e.get("ReferenceDate"))
        for ln in e.get("JournalEntryLines") or []:
            out.append({"entry": e.get("JdtNum"), "date": d, "memo": ln.get("LineMemo") or e.get("Memo"), "ref": e.get("Reference"), "account": ln.get("AccountCode"),
                        "partner": ln.get("ShortName") if ln.get("ShortName") != ln.get("AccountCode") else None, "debit": num(ln.get("Debit")), "credit": num(ln.get("Credit")),
                        "dim": ln.get("CostingCode")})
    return out


def _net(lines):
    n = defaultdict(float)
    for ln in lines:
        n[ln["account"]] += ln["debit"] - ln["credit"]
    return n


def is_pl(acc) -> bool:
    return str(acc.get("AccountType")) in {"at_Revenues", "at_Expenses"}


async def ledger(ctx, start, end):
    """(accounts, lines from `start` to today, closing balance function at a date). Balance sheet balances are anchored on SAP's current balance."""
    acc = await chart_of_accounts(ctx)
    lines = await je_lines(ctx, start, ctx.today if ctx.today > end else end)
    return acc, lines


def closing_at(acc, lines, code, d: date, today: date) -> float:
    """Balance (debit +) of one account at the end of day d = SAP's current balance minus movements after d."""
    cur = num(acc.get(code, {}).get("Balance"))
    after = sum(ln["debit"] - ln["credit"] for ln in lines if ln["account"] == code and ln["date"] and ln["date"] > d)
    return cur - after


@report("finance.trial_balance", "Trial balance", "finance",
        "Opening balance, period debits and credits and closing balance for every G/L account.",
        params=[Param("hide_zero", "Hide accounts with no activity or balance", "bool", True)], period="this_month", tags=("trial balance", "general ledger", "gl", "accounts", "debits credits"))
async def trial_balance(ctx, out: Out):
    acc, lines = await ledger(ctx, ctx.start, ctx.end)
    inp = [ln for ln in lines if ln["date"] and ctx.start <= ln["date"] <= ctx.end]
    dr, cr = defaultdict(float), defaultdict(float)
    for ln in inp:
        dr[ln["account"]] += ln["debit"]
        cr[ln["account"]] += ln["credit"]
    after = defaultdict(float)
    for ln in lines:
        if ln["date"] and ln["date"] > ctx.end:
            after[ln["account"]] += ln["debit"] - ln["credit"]
    rows = []
    for code in sorted(set(acc) | set(dr) | set(cr)):
        a = acc.get(code, {})
        move = dr.get(code, 0) - cr.get(code, 0)
        if is_pl(a):
            opening, closing = 0.0, move
        else:
            closing = num(a.get("Balance")) - after.get(code, 0)
            opening = closing - move
        if ctx.p["hide_zero"] and not any(abs(x) > 0.004 for x in (opening, dr.get(code, 0), cr.get(code, 0), closing)):
            continue
        rows.append({"code": code, "name": a.get("Name") or "(unknown account)", "type": str(a.get("AccountType") or "").replace("at_", ""), "opening": r2(opening),
                     "debit": r2(dr.get(code, 0)), "credit": r2(cr.get(code, 0)), "closing": r2(closing)})
    td, tc = sum(r["debit"] for r in rows), sum(r["credit"] for r in rows)
    out.kpi("Total debits", r2(td), "money")
    out.kpi("Total credits", r2(tc), "money")
    out.kpi("Difference", r2(td - tc), "money", hint="should be zero")
    out.kpi("Accounts with activity", sum(1 for r in rows if r["debit"] or r["credit"]), "int")
    out.table("Trial balance", [("code", "Account", "text"), ("name", "Name", "text"), ("type", "Type", "text"), ("opening", "Opening", "money"), ("debit", "Debit", "money"),
                                ("credit", "Credit", "money"), ("closing", "Closing", "money")], rows, total={"code": "Total", "debit": r2(td), "credit": r2(tc), "closing": r2(sum(r["closing"] for r in rows))})
    out.note("Balance-sheet balances are anchored on SAP's current account balance and rolled back by journal lines after the period end. "
             "Income and expense accounts show the movement of the period only. Positive = debit, negative = credit.")


@report("finance.profit_and_loss", "Profit and loss (income statement)", "finance",
        "Revenue, cost of sales, gross profit, expenses and net profit for the period, compared with the previous period and by month.",
        period="this_year", tags=("p&l", "income statement", "profit", "loss", "revenue", "expenses", "net income", "pnl", "profit and loss",
              "profit & loss", "net profit", "gross profit", "profit per month", "statement of income"))
async def profit_and_loss(ctx, out: Out):
    ps, pe = previous_period(ctx.start, ctx.end)
    acc = await chart_of_accounts(ctx)
    lines = await je_lines(ctx, ps, ctx.end)

    def section(a):
        t = str(a.get("AccountType"))
        if t == "at_Revenues":
            return "Revenue"
        if t == "at_Expenses":
            return "Cost of sales" if str(a.get("GroupMask")) == "5" else "Operating expenses"
        return None

    cur, prev, monthly = defaultdict(float), defaultdict(float), defaultdict(lambda: defaultdict(float))
    for ln in lines:
        a = acc.get(ln["account"], {})
        sec = section(a)
        if sec is None or ln["date"] is None:
            continue
        amt = (ln["credit"] - ln["debit"]) if sec == "Revenue" else (ln["debit"] - ln["credit"])
        if ctx.start <= ln["date"] <= ctx.end:
            cur[(sec, ln["account"])] += amt
            monthly[bucket_key(ln["date"], "month")][sec] += amt
        elif ps <= ln["date"] <= pe:
            prev[(sec, ln["account"])] += amt

    def tot(d, sec):
        return sum(v for (s_, _), v in d.items() if s_ == sec)

    summary = []
    for label, f in (("Revenue", lambda d: tot(d, "Revenue")), ("Cost of sales", lambda d: tot(d, "Cost of sales")),
                     ("Gross profit", lambda d: tot(d, "Revenue") - tot(d, "Cost of sales")), ("Operating expenses", lambda d: tot(d, "Operating expenses")),
                     ("Net profit", lambda d: tot(d, "Revenue") - tot(d, "Cost of sales") - tot(d, "Operating expenses"))):
        a_, b_ = f(cur), f(prev)
        summary.append({"line": label, "current": r2(a_), "previous": r2(b_), "change": r2(a_ - b_), "pct": change_pct(a_, b_)})
    rev, gp, net = summary[0]["current"], summary[2]["current"], summary[4]["current"]
    out.kpi("Revenue", rev, "money", change=summary[0]["pct"], hint="vs previous period")
    out.kpi("Gross profit", gp, "money", hint=f"{pct(gp, rev) or 0}% margin")
    out.kpi("Operating expenses", summary[3]["current"], "money", change=summary[3]["pct"])
    out.kpi("Net profit", net, "money", change=summary[4]["pct"], hint=f"{pct(net, rev) or 0}% of revenue")
    labels = bucket_range(ctx.start, ctx.end, "month")
    out.chart("bar", "Revenue, expenses and profit by month", labels, {
        "Revenue": [monthly[k].get("Revenue", 0) for k in labels],
        "Expenses": [monthly[k].get("Cost of sales", 0) + monthly[k].get("Operating expenses", 0) for k in labels],
        "Profit": [monthly[k].get("Revenue", 0) - monthly[k].get("Cost of sales", 0) - monthly[k].get("Operating expenses", 0) for k in labels]})
    exp = sorted(((a, v) for (s_, a), v in cur.items() if s_ != "Revenue" and v > 0), key=lambda kv: -kv[1])[:8]
    out.chart("doughnut", "Where the money goes (top expense accounts)", [acc.get(a, {}).get("Name") or a for a, _ in exp], {"Expense": [v for _, v in exp]})
    out.table("Summary", [("line", "", "text"), ("current", "Current period", "money"), ("previous", "Previous period", "money"), ("change", "Change", "money"), ("pct", "Change %", "pct")], summary)
    detail = []
    for sec in ("Revenue", "Cost of sales", "Operating expenses"):
        for (s_, a), v in sorted(cur.items(), key=lambda kv: -kv[1]):
            if s_ == sec:
                p_ = prev.get((s_, a), 0)
                detail.append({"section": sec, "account": a, "name": acc.get(a, {}).get("Name"), "current": r2(v), "previous": r2(p_), "change": r2(v - p_)})
        for (s_, a), p_ in prev.items():
            if s_ == sec and (s_, a) not in cur:
                detail.append({"section": sec, "account": a, "name": acc.get(a, {}).get("Name"), "current": 0.0, "previous": r2(p_), "change": r2(-p_)})
    by_month = []
    for k in labels:
        m = monthly[k]
        r_, c_, o_ = m.get("Revenue", 0), m.get("Cost of sales", 0), m.get("Operating expenses", 0)
        by_month.append({"month": k, "revenue": r2(r_), "cost_of_sales": r2(c_), "gross_profit": r2(r_ - c_),
                         "operating_expenses": r2(o_), "net_profit": r2(r_ - c_ - o_)})
    tot_m = {"month": "Total", **{f: r2(sum(x[f] for x in by_month)) for f in ("revenue", "cost_of_sales", "gross_profit", "operating_expenses", "net_profit")}}
    out.tables.insert(1, {"title": "By month", "columns": [{"key": k, "label": l, "type": t} for k, l, t in (
        ("month", "Month", "text"), ("revenue", "Revenue", "money"), ("cost_of_sales", "Cost of sales", "money"), ("gross_profit", "Gross profit", "money"),
        ("operating_expenses", "Operating expenses", "money"), ("net_profit", "Net profit", "money"))],
        "rows": by_month, "total": tot_m, "note": None, "row_count": len(by_month)})
    out.table("By account", [("section", "Section", "text"), ("account", "Account", "text"), ("name", "Name", "text"), ("current", "Current", "money"), ("previous", "Previous", "money"),
                             ("change", "Change", "money")], detail)
    out.note("Built from journal entry lines on income and expense accounts (account type and the 'cost of goods sold' group in your chart of accounts).")


@report("finance.balance_sheet", "Balance sheet", "finance", "Assets, liabilities and equity at a chosen date, with the current-year result.",
        params=[Param("as_of", "As of", "date")], tags=("balance sheet", "assets", "liabilities", "equity", "financial position"))
async def balance_sheet(ctx, out: Out):
    d = ctx.p["as_of"] or ctx.today
    if d > ctx.today:
        d = ctx.today
    acc = await chart_of_accounts(ctx)
    lines = await je_lines(ctx, d + timedelta(days=1), ctx.today) if d < ctx.today else []
    after = _net(lines)
    secs = {"Assets": [], "Liabilities": [], "Equity": []}
    result = 0.0
    for code, a in acc.items():
        bal = num(a.get("Balance")) - after.get(code, 0)
        if is_pl(a):
            result += bal
            continue
        if abs(bal) < 0.005:
            continue
        gm = str(a.get("GroupMask"))
        sec = "Assets" if gm == "1" else "Liabilities" if gm == "2" else "Equity" if gm == "3" else ("Assets" if bal > 0 else "Liabilities")
        shown = bal if sec == "Assets" else -bal
        secs[sec].append({"code": code, "name": a.get("Name"), "amount": r2(shown)})
    ta = sum(r["amount"] for r in secs["Assets"])
    tl = sum(r["amount"] for r in secs["Liabilities"])
    te = sum(r["amount"] for r in secs["Equity"])
    res = -result
    out.kpi("Total assets", r2(ta), "money")
    out.kpi("Total liabilities", r2(tl), "money")
    out.kpi("Equity (incl. current result)", r2(te + res), "money")
    out.kpi("Check: assets - liabilities - equity", r2(ta - tl - te - res), "money", hint="should be zero")
    out.chart("doughnut", "Funding of assets", ["Liabilities", "Equity", ], {"Amount": [tl, te + res]})
    for sec in ("Assets", "Liabilities", "Equity"):
        rows = sorted(secs[sec], key=lambda r: -abs(r["amount"]))
        if sec == "Equity":
            rows.append({"code": "", "name": "Current year result (income less expenses)", "amount": r2(res)})
        out.table(sec, [("code", "Account", "text"), ("name", "Name", "text"), ("amount", "Amount", "money")], rows,
                  total={"name": f"Total {sec.lower()}", "amount": r2({"Assets": ta, "Liabilities": tl, "Equity": te + res}[sec])})
    out.note(f"As of {d.isoformat()}. Anchored on SAP's current balances rolled back by later journal lines. Accounts without a group in the chart are placed by sign.")


@report("finance.general_ledger", "General ledger (account detail)", "finance", "Every journal line on one G/L account with a running balance.",
        params=[Param("account", "Account code", "text", lookup="account", required=True)], period="this_month", tags=("ledger", "account detail", "gl", "transactions", "drill down"))
async def general_ledger(ctx, out: Out):
    code = ctx.p["account"]
    acc = await chart_of_accounts(ctx)
    if code not in acc:
        out.note(f"Account {code} was not found in the chart of accounts.")
        return
    a = acc[code]
    lines = [ln for ln in await je_lines(ctx, ctx.start, max(ctx.end, ctx.today)) if ln["account"] == code]
    inp = sorted((ln for ln in lines if ln["date"] and ctx.start <= ln["date"] <= ctx.end), key=lambda ln: (ln["date"], ln["entry"] or 0))
    move = sum(ln["debit"] - ln["credit"] for ln in inp)
    closing = num(a.get("Balance")) - sum(ln["debit"] - ln["credit"] for ln in lines if ln["date"] and ln["date"] > ctx.end)
    opening = 0.0 if is_pl(a) else closing - move
    bal, rows = opening, [{"date": ctx.start.isoformat(), "entry": None, "memo": "Opening balance", "ref": None, "partner": None, "debit": None, "credit": None, "balance": r2(opening)}]
    for ln in inp:
        bal += ln["debit"] - ln["credit"]
        rows.append({"date": ln["date"].isoformat(), "entry": ln["entry"], "memo": ln["memo"], "ref": ln["ref"], "partner": ln["partner"], "debit": r2(ln["debit"]) or None,
                     "credit": r2(ln["credit"]) or None, "balance": r2(bal)})
    out.kpi("Account", f"{code} · {a.get('Name')}", "text")
    out.kpi("Opening balance", r2(opening), "money")
    out.kpi("Debits", r2(sum(ln["debit"] for ln in inp)), "money")
    out.kpi("Credits", r2(sum(ln["credit"] for ln in inp)), "money")
    out.kpi("Closing balance", r2(bal), "money")
    m = defaultdict(float)
    for ln in inp:
        m[bucket_key(ln["date"], "month")] += ln["debit"] - ln["credit"]
    out.chart("bar", "Net movement by month", sorted(m), {"Net (debit +)": [m[k] for k in sorted(m)]})
    out.table("Ledger", [("date", "Date", "date"), ("entry", "Entry", "int"), ("memo", "Memo", "text"), ("ref", "Reference", "text"), ("partner", "Partner", "text"),
                         ("debit", "Debit", "money"), ("credit", "Credit", "money"), ("balance", "Balance", "money")], rows)


@report("finance.journal_register", "Journal entries register", "finance", "All journal entries in the period with memo, reference and amount.",
        params=[Param("search", "Memo or reference contains", "text"), Param("min_amount", "Minimum amount", "int", 0, minimum=0, maximum=10**9)], period="this_month",
        tags=("journal", "journal entries", "postings", "manual entries", "audit"))
async def journal_register(ctx, out: Out):
    entries = await ctx.docs("JournalEntries", start=ctx.start, end=ctx.end, date_field="ReferenceDate", include_cancelled=True,
                             select="JdtNum,ReferenceDate,Memo,Reference,JournalEntryLines", tag="journal entries")
    term = (ctx.p["search"] or "").lower()
    rows = []
    for e in entries:
        lines = e.get("JournalEntryLines") or []
        amount = sum(num(ln.get("Debit")) for ln in lines)
        text = f"{e.get('Memo') or ''} {e.get('Reference') or ''}".lower()
        if (term and term not in text) or amount < (ctx.p["min_amount"] or 0):
            continue
        rows.append({"entry": e.get("JdtNum"), "date": e.get("ReferenceDate"), "memo": e.get("Memo"), "ref": e.get("Reference"), "lines": len(lines), "amount": r2(amount)})
    rows.sort(key=lambda r: (str(r["date"]), r["entry"] or 0), reverse=True)
    out.kpi("Journal entries", len(rows), "int")
    out.kpi("Total debits", r2(sum(r["amount"] for r in rows)), "money")
    m = defaultdict(int)
    for r in rows:
        m[bucket_key(r["date"], "month")] += 1
    out.chart("bar", "Entries by month", sorted(m), {"Entries": [m[k] for k in sorted(m)]})
    out.table("Journal entries", [("entry", "Entry", "int"), ("date", "Date", "date"), ("memo", "Memo", "text"), ("ref", "Reference", "text"), ("lines", "Lines", "int"), ("amount", "Amount", "money")], rows)


@report("finance.expenses", "Expenses by account", "finance", "Operating and cost-of-sales expenses by G/L account, with the monthly pattern of the biggest ones.",
        params=[P_TOP], period="this_year", tags=("expenses", "costs", "spending", "opex", "overheads"))
async def expenses_report(ctx, out: Out):
    acc = await chart_of_accounts(ctx)
    lines = [ln for ln in await je_lines(ctx, ctx.start, ctx.end) if str(acc.get(ln["account"], {}).get("AccountType")) == "at_Expenses" and ln["date"] and ctx.start <= ln["date"] <= ctx.end]
    g = defaultdict(float)
    m = defaultdict(lambda: defaultdict(float))
    for ln in lines:
        v = ln["debit"] - ln["credit"]
        g[ln["account"]] += v
        m[ln["account"]][bucket_key(ln["date"], "month")] += v
    rows = sorted(({"code": k, "name": acc.get(k, {}).get("Name"), "amount": r2(v)} for k, v in g.items() if abs(v) > 0.004), key=lambda r: -r["amount"])
    total = sum(r["amount"] for r in rows)
    for r in rows:
        r["share"] = pct(r["amount"], total)
    out.kpi("Total expenses", r2(total), "money")
    out.kpi("Accounts", len(rows), "int")
    top_chart(out, "Top expense accounts", rows, "name", "amount", n=10)
    labels = bucket_range(ctx.start, ctx.end, "month")
    out.chart("line", "Top 5 accounts by month", labels, {(acc.get(r["code"], {}).get("Name") or r["code"]): [m[r["code"]].get(k, 0) for k in labels] for r in rows[:5]})
    out.table("Expenses by account", [("code", "Account", "text"), ("name", "Name", "text"), ("amount", "Amount", "money"), ("share", "Share", "pct")], rows[: ctx.p["top"] * 4], total={"name": "Total", "amount": r2(total)})


@report("finance.unusual_journals", "Unusual journal entries", "finance", "Journal lines whose amount is far outside the normal range for their account: a review list.",
        params=[Param("days", "Look back (days)", "int", 90, minimum=7, maximum=365), Param("threshold", "Sensitivity (z-score)", "int", 4, minimum=2, maximum=10)],
        tags=("anomaly", "audit", "exceptions", "fraud", "outliers", "review"))
async def unusual_journals(ctx, out: Out):
    from app.services import anomaly_service
    r = await anomaly_service.unusual_journal_entries(ctx.sap, days=ctx.p["days"], z_threshold=float(ctx.p["threshold"]), limit=200)
    ctx.sources.add("JournalEntries")
    out.kpi("Entries read", r["entries_read"], "int")
    out.kpi("Unusual lines", r["anomalies_found"], "int")
    auto_table(out, "Unusual journal lines", r["anomalies"])
    out.note("Robust z-score on the amount per account; a line is flagged when it is far from that account's usual amounts.")
