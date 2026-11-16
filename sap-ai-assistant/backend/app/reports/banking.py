"""Banking and cash control: unreconciled bank items, post-dated cheques, payment run proposal, collections worklist."""
import re
from collections import defaultdict
from datetime import timedelta

from app.reports.engine import Out, Param, bucket_key, group, num, parse_date, r2, report, top_chart
from app.reports.finance import chart_of_accounts, open_items
from app.reports.sales import P_TOP

BANKISH = re.compile(r"bank|cash|petty|m-?pesa|mobile money|till|checking|current acc", re.I)
P_ACCOUNTS = Param("accounts", "Bank / cash account codes", "text", help="Comma-separated G/L codes. Empty = every account whose name looks like bank or cash.")


async def cash_accounts(ctx) -> dict:
    """{code: account row} of the bank and cash accounts: the codes given, or those whose name says bank/cash."""
    acc = await chart_of_accounts(ctx)
    wanted = [c.strip() for c in (ctx.p.get("accounts") or "").split(",") if c.strip()]
    if wanted:
        return {c: acc.get(c, {"Code": c, "Name": c}) for c in wanted}
    return {c: a for c, a in acc.items() if BANKISH.search(a.get("Name") or "") and str(a.get("AccountType")) not in ("at_Revenues", "at_Expenses")}


def _age_bucket(days: int) -> str:
    return "0-30" if days <= 30 else "31-60" if days <= 60 else "61-90" if days <= 90 else "90+"


AGE_BUCKETS = ("0-30", "31-60", "61-90", "90+")


# ----------------------------------------------------------------------
@report("banking.unreconciled", "Bank reconciliation status", "banking",
        "Bank and cash ledger lines that are still open (not reconciled), how old they are and which accounts they sit on.",
        params=[P_ACCOUNTS, Param("months", "Look back (months)", "int", 12, minimum=1, maximum=60), P_TOP],
        tags=("bank reconciliation", "unreconciled", "open items", "bank", "ledger", "cash control"))
async def unreconciled(ctx, out: Out):
    accounts = await cash_accounts(ctx)
    if not accounts:
        out.note("No bank or cash accounts were found. Enter the account codes in the 'Bank / cash account codes' box.")
        return
    start = ctx.today - timedelta(days=30 * ctx.p["months"])
    entries = await ctx.docs("JournalEntries", start=start, end=ctx.today, date_field="ReferenceDate", include_cancelled=True,
                             select="JdtNum,ReferenceDate,Memo,Reference,JournalEntryLines", tag="journal entries")
    rows, seen_field = [], False
    for e in entries:
        d = parse_date(e.get("ReferenceDate"))
        for ln in e.get("JournalEntryLines") or []:
            code = ln.get("AccountCode")
            if code not in accounts:
                continue
            if "BalanceDueDebit" in ln or "BalanceDueCredit" in ln:
                seen_field = True
            open_amt = num(ln.get("BalanceDueDebit")) - num(ln.get("BalanceDueCredit"))
            if abs(open_amt) < 0.005:
                continue
            age = (ctx.today - d).days if d else 0
            rows.append({"account": code, "account_name": accounts[code].get("Name") or code, "entry": e.get("JdtNum"), "date": d.isoformat() if d else None,
                         "memo": ln.get("LineMemo") or e.get("Memo"), "ref": e.get("Reference"), "amount": r2(open_amt), "age": age, "bucket": _age_bucket(age)})
    if not seen_field and entries:
        ctx.warnings.append("This SAP database does not return the open-balance fields of journal lines, so reconciliation status cannot be shown. Check /api/reports/_columns?table=JDT1.")
    rows.sort(key=lambda r: -r["age"])
    out.kpi("Unreconciled items", len(rows), "int")
    out.kpi("Net unreconciled", r2(sum(r["amount"] for r in rows)), "money", hint="debits minus credits still open")
    out.kpi("Older than 30 days", sum(1 for r in rows if r["age"] > 30), "int")
    out.kpi("Older than 90 days", sum(1 for r in rows if r["age"] > 90), "int")
    out.kpi("Oldest item (days)", max((r["age"] for r in rows), default=0), "days")
    out.chart("bar", "Unreconciled items by age (days)", list(AGE_BUCKETS), {"Items": [sum(1 for r in rows if r["bucket"] == b) for b in AGE_BUCKETS]})
    ga = group(rows, lambda r: r["account"])
    arows = [{"account": k, "name": v[0]["account_name"], "items": len(v), "net": r2(sum(x["amount"] for x in v)), "oldest": max(x["age"] for x in v)} for k, v in ga.items()]
    arows.sort(key=lambda r: -r["oldest"])
    out.table("By account", [("account", "Account", "text"), ("name", "Name", "text"), ("items", "Open items", "int"), ("net", "Net open", "money"), ("oldest", "Oldest (days)", "days")], arows)
    out.table("Oldest open items", [("account", "Account", "text"), ("entry", "Journal entry", "int"), ("date", "Date", "date"), ("memo", "Memo", "text"), ("ref", "Reference", "text"),
                                    ("amount", "Open amount", "money"), ("age", "Age (days)", "days")], rows[: ctx.p["top"] * 4])
    out.note("An item is unreconciled when its ledger line still has an open balance. Only accounts flagged for reconciliation in SAP carry one.")


# ----------------------------------------------------------------------
@report("banking.postdated_cheques", "Post-dated cheques and payments in transit", "banking",
        "Cheques received from customers and issued to suppliers whose cheque date is still in the future, by due date.",
        params=[Param("lookback", "Payments entered in the last (days)", "int", 180, minimum=7, maximum=730), P_TOP],
        tags=("cheques", "checks", "post dated", "payments in transit", "bank", "cash forecast"))
async def postdated_cheques(ctx, out: Out):
    start = ctx.today - timedelta(days=ctx.p["lookback"])
    rows = []
    for entity, direction in (("IncomingPayments", "Received"), ("VendorPayments", "Issued")):
        for p in await ctx.docs(entity, start=start, end=ctx.today + timedelta(days=366), lines=False, select="DocEntry,DocNum,DocDate,CardCode,CardName,DocCurrency,PaymentChecks",
                                tag=entity):
            for c in p.get("PaymentChecks") or []:
                due = parse_date(c.get("DueDate"))
                if due is None or due <= ctx.today or num(c.get("CheckSum")) == 0:
                    continue
                days = (due - ctx.today).days
                rows.append({"direction": direction, "payment": p.get("DocNum"), "partner": p.get("CardName") or p.get("CardCode"), "code": p.get("CardCode"),
                             "entered": p.get("DocDate"), "cheque": c.get("CheckNumber"), "bank": c.get("BankCode"), "due": due.isoformat(), "days": days, "amount": r2(num(c.get("CheckSum"))),
                             "month": bucket_key(due, "month")})
    rows.sort(key=lambda r: (r["due"], r["payment"] or 0))
    rec = sum(r["amount"] for r in rows if r["direction"] == "Received")
    iss = sum(r["amount"] for r in rows if r["direction"] == "Issued")
    out.kpi("Post-dated cheques received", r2(rec), "money", hint=f"{sum(1 for r in rows if r['direction'] == 'Received')} cheques")
    out.kpi("Post-dated cheques issued", r2(iss), "money", hint=f"{sum(1 for r in rows if r['direction'] == 'Issued')} cheques")
    out.kpi("Net cash effect", r2(rec - iss), "money", hint="received minus issued, once they mature")
    out.kpi("Maturing in 7 days", r2(sum(r["amount"] if r["direction"] == "Received" else -r["amount"] for r in rows if r["days"] <= 7)), "money")
    months = sorted({r["month"] for r in rows})
    out.chart("bar", "Cheques maturing by month", months, {"Received": [sum(r["amount"] for r in rows if r["month"] == m and r["direction"] == "Received") for m in months],
                                                           "Issued": [sum(r["amount"] for r in rows if r["month"] == m and r["direction"] == "Issued") for m in months]})
    out.table("Post-dated cheques", [("direction", "Direction", "text"), ("due", "Cheque date", "date"), ("days", "Days to go", "days"), ("partner", "Customer / supplier", "text"),
                                     ("cheque", "Cheque no.", "text"), ("bank", "Bank", "text"), ("payment", "Payment", "int"), ("entered", "Entered", "date"), ("amount", "Amount", "money")],
              rows[: max(ctx.p["top"] * 4, 100)])
    out.note("Cheques with a date after today, from payments entered in the period. SAP does not tell whether a cheque has been deposited; check deposits before relying on the cash effect.")


# ----------------------------------------------------------------------
@report("banking.payment_run", "Payment run proposal", "banking",
        "Which supplier invoices to pay now: overdue first, then early-payment discounts, then due date, within the cash you have.",
        params=[Param("pay_within", "Include invoices due within (days)", "int", 7, minimum=0, maximum=120), P_ACCOUNTS,
                Param("cash", "Cash to use (override)", "text", help="Leave empty to use the current balance of the bank and cash accounts."),
                Param("discount_pct", "Early-payment discount (%)", "text", "0", help="If your suppliers give a discount for early payment, e.g. 2"),
                Param("discount_days", "Discount applies if invoice is at most (days old)", "int", 10, minimum=1, maximum=90), P_TOP],
        tags=("payment run", "pay suppliers", "payables", "cash management", "early payment discount", "cash available"))
async def payment_run(ctx, out: Out):
    items = await open_items(ctx, "ap")
    try:
        pct_d = max(0.0, float(str(ctx.p.get("discount_pct") or 0).replace(",", ".")))
    except ValueError:
        pct_d = 0.0
    cash_txt = str(ctx.p.get("cash") or "").replace(",", "").strip()
    if cash_txt:
        try:
            cash = float(cash_txt)
        except ValueError:
            cash = 0.0
        cash_src = "entered by you"
    else:
        accts = await cash_accounts(ctx)
        cash = sum(num(a.get("Balance")) for a in accts.values())
        cash_src = f"balance of {len(accts)} bank/cash account(s)" if accts else "no bank/cash accounts found"
    horizon = ctx.today + timedelta(days=ctx.p["pay_within"])
    rows = []
    for r in items:
        due = parse_date(r["due"])
        if r["outstanding"] > 0 and (due is None or due > horizon):
            continue
        docd = parse_date(r["date"])
        eligible = bool(pct_d and docd and r["outstanding"] > 0 and (ctx.today - docd).days <= ctx.p["discount_days"])
        saving = r2(r["outstanding"] * pct_d / 100) if eligible else 0.0
        reason = "Credit memo (offsets)" if r["outstanding"] < 0 else "Overdue" if r["late"] > 0 else "Discount available" if eligible else "Due soon"
        rows.append({"supplier": r["name"], "code": r["code"], "doc": r["doc"], "type": r["type"], "date": r["date"], "due": r["due"], "late": max(0, r["late"]),
                     "amount": r["outstanding"], "saving": saving, "reason": reason,
                     "_k": (0 if r["outstanding"] < 0 else 1 if r["late"] > 0 else 2 if eligible else 3, -max(0, r["late"]), r["due"] or "")})
    rows.sort(key=lambda r: r["_k"])
    running, total_pay, hold = 0.0, 0.0, 0.0
    for r in rows:
        r.pop("_k")
        if r["amount"] < 0:
            running += r["amount"]
            r["cumulative"], r["decision"] = r2(running), "Offset"
            continue
        if running + r["amount"] <= cash:
            running += r["amount"]
            total_pay += r["amount"]
            r["decision"] = "Pay now"
        else:
            hold += r["amount"]
            r["decision"] = "Hold (not enough cash)"
        r["cumulative"] = r2(running)
    out.kpi("Cash available", r2(cash), "money", hint=cash_src)
    out.kpi("Proposed to pay", r2(total_pay), "money", hint=f"{sum(1 for r in rows if r['decision'] == 'Pay now')} invoices")
    out.kpi("Held back", r2(hold), "money", hint="not enough cash")
    out.kpi("Overdue in proposal", r2(sum(r["amount"] for r in rows if r["reason"] == "Overdue")), "money")
    out.kpi("Early-payment savings", r2(sum(r["saving"] for r in rows if r["decision"] == "Pay now")), "money")
    gs = defaultdict(float)
    for r in rows:
        if r["decision"] == "Pay now":
            gs[r["supplier"]] += r["amount"]
    top = sorted(gs.items(), key=lambda kv: -kv[1])[:10]
    out.chart("hbar", "Proposed payments by supplier", [k for k, _ in top], {"Pay now": [v for _, v in top]})
    out.table("Proposed payment run", [("decision", "Decision", "text"), ("supplier", "Supplier", "text"), ("doc", "Invoice", "int"), ("due", "Due", "date"), ("late", "Days overdue", "days"),
                                       ("reason", "Why", "text"), ("amount", "Amount", "money"), ("saving", "Discount saved", "money"), ("cumulative", "Running total", "money")], rows)
    out.note("A proposal, not a payment: nothing is posted. Order: overdue first, then invoices with an early-payment discount, then by due date. Credit memos reduce the running total. An invoice that does not fit the remaining cash is held, but smaller invoices after it may still be paid.")


# ----------------------------------------------------------------------
@report("banking.collections", "Customer collections worklist", "banking",
        "Overdue customers ranked by amount x days late, with the last payment received and what to do next.",
        params=[Param("min_days", "Overdue at least (days)", "int", 1, minimum=1, maximum=365), P_TOP],
        tags=("collections", "overdue", "debt collection", "receivables", "chase", "credit control", "worklist"))
async def collections(ctx, out: Out):
    items = [r for r in await open_items(ctx, "ar") if r["late"] >= ctx.p["min_days"]]
    pays = {}
    for p in await ctx.docs("IncomingPayments", start=ctx.today - timedelta(days=730), end=ctx.today, select="DocEntry,DocNum,DocDate,CardCode,CashSum,TransferSum,CheckSum,CreditSum,Cancelled",
                            tag="customer payments"):
        d = parse_date(p.get("DocDate"))
        amt = sum(num(p.get(k)) for k in ("CashSum", "TransferSum", "CheckSum", "CreditSum"))
        c = p.get("CardCode")
        if d and c and (c not in pays or d > pays[c][0]):
            pays[c] = (d, amt)
    bp = await ctx.lookup("BusinessPartners", "CardCode", "CardCode,Phone1,EmailAddress,CreditLimit,CurrentAccountBalance", filter="CardType eq 'cCustomer'")
    rows = []
    for code, v in group(items, lambda r: r["code"]).items():
        overdue = sum(r["outstanding"] for r in v)
        oldest = max(r["late"] for r in v)
        score = sum(r["outstanding"] * r["late"] for r in v)
        action = "Escalate: final notice / credit hold" if oldest > 90 else "Call and send statement" if oldest > 60 else "Call" if oldest > 30 else "Reminder e-mail"
        lp = pays.get(code)
        b = bp.get(str(code), {})
        rows.append({"name": v[0]["name"], "code": code, "overdue": r2(overdue), "oldest": oldest, "invoices": len(v), "score": r2(score),
                     "last_pay": lp[0].isoformat() if lp else None, "last_amount": r2(lp[1]) if lp else None,
                     "since_pay": (ctx.today - lp[0]).days if lp else None, "phone": b.get("Phone1"), "email": b.get("EmailAddress"), "action": action})
    rows.sort(key=lambda r: -r["score"])
    out.kpi("Customers to chase", len(rows), "int")
    out.kpi("Total overdue", r2(sum(r["overdue"] for r in rows)), "money")
    out.kpi("Over 90 days", r2(sum(r["overdue"] for r in rows if r["oldest"] > 90)), "money")
    out.kpi("No payment in 90+ days", sum(1 for r in rows if r["since_pay"] is None or r["since_pay"] > 90), "int", hint="or never paid")
    top_chart(out, "Biggest collection priorities (amount x days)", rows, "name", "score", n=10)
    out.table("Collections worklist", [("name", "Customer", "text"), ("overdue", "Overdue", "money"), ("oldest", "Oldest (days)", "days"), ("invoices", "Invoices", "int"),
                                       ("last_pay", "Last payment", "date"), ("last_amount", "Last amount", "money"), ("action", "Suggested action", "text"),
                                       ("phone", "Phone", "text"), ("email", "E-mail", "text"), ("score", "Priority score", "money"), ("code", "Code", "text")], rows[: ctx.p["top"] * 2])
    out.drill("sales_invoice", status="open", period=False, label="Show open invoices")
    out.note("Priority score = overdue amount x days late, summed over the customer's invoices, so a large old debt ranks above a small recent one.")
