"""The checks behind 'What MIKE noticed'.

Every check reads a finished report (so the evidence is one click away) and applies a fixed rule to its own figures:
no AI, nothing estimated, nothing invented. A check yields findings as
    (key, severity, title, detail, impact, action)
where `impact` is the money involved (or None) and `action` says what a person should do next.
A rule must stay silent when the data is fine, and must never raise on missing fields.
"""


def money(v) -> str:
    return f"{v:,.0f}" if abs(v or 0) >= 100 else f"{(v or 0):,.2f}"


def table(res: dict, title: str) -> list[dict]:
    rows = next((t["rows"] for t in res["tables"] if t["title"] == title), [])
    return [r for r in rows if set(r) != {"note"}]          # reports put "nothing found" notes in the table; they are not data


def kpi(res: dict, label: str):
    return next((k["value"] for k in res["kpis"] if k["label"] == label), None)


def wk(today) -> str:
    y, w, _ = today.isocalendar()
    return f"{y}-{w:02d}"


def n(v) -> float:
    return v if isinstance(v, (int, float)) else 0


def plural(k, one, many=None):
    return f"{k:,} {one if k == 1 else (many or one + 's')}"


# ------------------------------------------------------------------ SALES
def lapsed(res, today):
    for r in table(res, "Lapsed customers")[:3]:
        yield (f"lapsed:{r['code']}", "warning", f"{r['name']} has stopped ordering",
               f"No invoice for {r['days']} days (last one {r['last']}). In the 60 days before that they bought {money(r['net'])}.",
               r["net"], "Phone them this week to find out why and offer to restart.")


def below_cost(res, today):
    k, loss = n(kpi(res, "Lines sold below cost")), n(kpi(res, "Loss on those lines"))
    if k:
        worst = max(table(res, "By user"), key=lambda r: n(r.get("loss")), default=None)
        who = f" Most of it is on invoices entered by {worst['user']}." if worst and worst.get("user") else ""
        yield (f"belowcost:{wk(today)}", "warning", f"{plural(int(k), 'invoice line')} sold below cost this month",
               f"Together they lost {money(loss)}.{who}", loss, "Open the report, check the prices on the flagged lines and correct the price list or the discount rights.")


def off_budget(res, today):
    a = kpi(res, "Attainment")
    if a is not None and a < 85:
        gap = n(kpi(res, "Budget year to date")) - n(kpi(res, "Sales year to date"))
        yield (f"budget:{today.year}-{today.month}", "warning", f"Sales are {a:.0f}% of budget so far this year",
               f"Sales {money(n(kpi(res, 'Sales year to date')))} against a budget of {money(n(kpi(res, 'Budget year to date')))} for the same months.",
               gap if gap > 0 else None, "Look at the by-salesperson table to see where the gap is.")


def sales_overdue_orders(res, today):
    late, oldest = n(kpi(res, "Overdue")), n(kpi(res, "Oldest overdue (days)"))
    if late:
        worst = [r for r in table(res, "By customer") if n(r.get("late"))][:3]
        who = ", ".join(f"{r['name']} ({int(r['late'])})" for r in worst)
        yield (f"so_late:{wk(today)}", "critical" if oldest > 30 else "warning", f"{plural(int(late), 'sales order')} past the promised date",
               f"The oldest is {int(oldest)} days late. Most affected: {who}." if who else f"The oldest is {int(oldest)} days late.",
               None, "Deliver, or agree a new date with the customer and update the order.")


def unbilled(res, today):
    val, old_val = n(kpi(res, "Value waiting to be invoiced")), n(kpi(res, "Older than 30 days"))
    old = sum(1 for r in table(res, "Delivery notes") if n(r.get("age")) > 30)
    if old_val > 0 and old:
        yield (f"unbilled:{wk(today)}", "warning", f"{plural(old, 'delivery', 'deliveries')} made more than 30 days ago have not been invoiced",
               f"{money(old_val)} of delivered goods is waiting to be invoiced ({money(val)} including newer ones); the oldest is {int(n(kpi(res, 'Oldest (days)')))} days old.",
               old_val, "Invoice them now; this is revenue and cash you have earned but not claimed.")


def late_deliveries(res, today):
    rate = kpi(res, "On-time rate")
    if rate is not None and rate < 85:
        bad = sorted((r for r in table(res, "By customer") if n(r.get("rate")) < 85 and n(r.get("n")) >= 3), key=lambda r: r["rate"])[:3]
        who = ", ".join(f"{r['name']} {r['rate']:.0f}%" for r in bad)
        yield (f"ontime:{wk(today)}", "warning" if rate >= 70 else "critical", f"Only {rate:.0f}% of customer deliveries were on time",
               f"{int(n(kpi(res, 'Late deliveries')))} late deliveries, on average {n(kpi(res, 'Average days late')):.0f} days late." + (f" Worst: {who}." if who else ""),
               None, "Review the late deliveries list for the reason (stock, planning or picking).")


def otif(res, today):
    v = kpi(res, "OTIF")
    if v is not None and v < 80 and n(kpi(res, "Orders measured")) >= 10:
        yield (f"otif:{wk(today)}", "warning", f"Orders on time and in full: {v:.0f}%",
               f"On time {n(kpi(res, 'On time')):.0f}%, in full {n(kpi(res, 'In full')):.0f}% across {int(n(kpi(res, 'Orders measured')))} orders.",
               None, "Check whether late or short shipments come from the same items or warehouses.")


def declining_items(res, today):
    for r in [r for r in table(res, "Declining items") if n(r.get("change")) <= -30 and n(r.get("before")) >= 1000][:2]:
        yield (f"decline:{r['code']}:{today.year}-{today.month}", "info", f"Sales of {r['name']} fell {abs(r['change']):.0f}%",
               f"{money(r['now'])} this period against {money(r['before'])} in the period before.", abs(n(r.get("delta"))),
               "Find out whether it is price, stock or a lost customer.")


def returns(res, today):
    for r in [r for r in table(res, "By customer") if n(r.get("rate")) >= 8 and n(r.get("value")) >= 100][:2]:
        yield (f"returns:{r['name']}:{today.year}-{today.month}", "info", f"{r['name']} returned {r['rate']:.0f}% of what they bought",
               f"Credit notes of {money(r['value'])} against sales of {money(r['sales'])}.", r["value"], "Ask what is wrong with the goods or the order process.")


def heavy_discounts(res, today):
    for r in [r for r in table(res, "Discounts by customer") if n(r.get("avg")) >= 15 and n(r.get("lines")) >= 5][:2]:
        yield (f"disc:{r['name']}:{today.year}-{today.month}", "info", f"{r['name']} gets an average discount of {r['avg']:.0f}%",
               f"{int(r['lines'])} lines, {money(r['value'])} given away on {money(r['net'])} of sales.", r["value"], "Confirm the discount is agreed and approved.")


def customer_concentration(res, today):
    rows = table(res, "Customer ABC (Pareto) analysis")
    if rows and n(rows[0].get("share_pct")) >= 40 and len(rows) >= 3:
        yield (f"conc:{rows[0].get('code') or rows[0]['name']}:{today.year}", "info", f"{rows[0]['name']} is {rows[0]['share_pct']:.0f}% of your sales",
               f"One customer accounts for {money(rows[0]['net'])}. Losing them would hurt badly.", None, "Work on growing other accounts and protect this relationship.")


def loss_making_customers(res, today):
    for r in sorted([r for r in table(res, "Gross margin by customer") if n(r.get("profit")) < 0 and n(r.get("revenue")) > 0], key=lambda r: r["profit"])[:3]:
        yield (f"negmargin:{r['name']}:{today.year}-{today.month}", "warning", f"Selling to {r['name']} loses money",
               f"Revenue {money(r['revenue'])}, cost {money(r['cost'])}, a loss of {money(-r['profit'])}.", -r["profit"], "Renegotiate the prices or stop discounting.")


# ------------------------------------------------------------------ FINANCE
def old_debts(res, today):
    rows = []
    for r in table(res, "Ageing by customer")[:300]:
        old = n(r.get("61-90")) + n(r.get("90+"))
        if old > 0 and old >= 0.3 * n(r.get("total")):
            rows.append((old, r))
    for old, r in sorted(rows, key=lambda x: -x[0])[:3]:
        yield (f"ar60:{r['code']}", "critical" if n(r.get("90+")) >= 0.5 * old and old > 10000 else "warning", f"{r['name']} owes {money(old)} for more than 60 days",
               f"Total outstanding {money(r['total'])}, of which {money(n(r.get('90+')))} is over 90 days.", old,
               "Chase payment now and consider a credit hold on new orders.")


def credit_limit(res, today):
    for r in [r for r in table(res, "Customers") if r.get("status") == "Over limit"][:3]:
        yield (f"credit:{r['code']}:{wk(today)}", "warning", f"{r['name']} is over their credit limit",
               f"They owe {money(r['balance'])} against a limit of {money(r['limit'])}.", n(r["balance"]) - n(r["limit"]),
               "Hold new orders until they pay, or review the limit.")


def old_payables(res, today):
    over90 = n(kpi(res, "Over 90 days"))
    if over90 > 0:
        yield (f"ap90:{wk(today)}", "warning", f"You owe suppliers {money(over90)} for more than 90 days",
               f"Total overdue to suppliers is {money(n(kpi(res, 'Overdue')))}. Late payment can cost goodwill and supply.", over90, "Schedule these in the next payment run.")


def overdue_bills(res, today):
    k, amt = n(kpi(res, "Overdue documents")), n(kpi(res, "Overdue amount"))
    if k:
        yield (f"bills:{wk(today)}", "info", f"{plural(int(k), 'supplier bill')} overdue, {money(amt)} in total",
               f"The oldest is {int(n(kpi(res, 'Oldest (days)')))} days overdue.", amt, "Open the payment run report to decide what to pay first.")


def cash_runs_short(res, today):
    rows = table(res, "By due week")
    first = next((r for r in rows if n(r.get("cum")) < 0), None)
    if first:
        low = min(n(r.get("cum")) for r in rows)
        yield (f"cash:{wk(today)}", "critical", f"Cash is forecast to go negative ({first['week']})",
               f"Expected receipts {money(n(kpi(res, 'Expected receipts')))} against payments due {money(n(kpi(res, 'Payments due')))}; the lowest point is {money(low)}.",
               -low, "Speed up collections or delay non-urgent payments before then.")


def books_dont_balance(res, today):
    d = n(kpi(res, "Difference"))
    if abs(d) > 0.5:
        yield (f"tb:{wk(today)}", "critical", f"The trial balance is out by {money(abs(d))}",
               f"Debits {money(n(kpi(res, 'Total debits')))} do not equal credits {money(n(kpi(res, 'Total credits')))}.", abs(d), "Ask the accountant to find the unbalanced entry before closing the period.")


def balance_sheet_check(res, today):
    d = n(kpi(res, "Check: assets - liabilities - equity"))
    if abs(d) > 1:
        yield (f"bs:{wk(today)}", "critical", f"The balance sheet does not balance (difference {money(abs(d))})",
               "Assets are not equal to liabilities plus equity.", abs(d), "Check for unposted or one-sided journal entries.")


def net_loss(res, today):
    np_ = kpi(res, "Net profit")
    if np_ is not None and np_ < 0:
        yield (f"loss:{today.year}-{today.month}", "warning", f"The business is making a loss this period ({money(np_)})",
               f"Revenue {money(n(kpi(res, 'Revenue')))}, gross profit {money(n(kpi(res, 'Gross profit')))}, operating expenses {money(n(kpi(res, 'Operating expenses')))}.",
               abs(np_), "Compare with last period and see which expense accounts rose.")
    for r in table(res, "Summary"):
        if "expense" in str(r.get("line", "")).lower() and n(r.get("pct")) >= 25 and n(r.get("previous")) >= 1000:
            yield (f"opex:{today.year}-{today.month}", "info", f"Operating expenses rose {r['pct']:.0f}% on the previous period",
                   f"{money(r['current'])} against {money(r['previous'])}.", n(r.get("change")), "Open the by-account table to see which accounts grew.")


def odd_journals(res, today):
    seen = set()
    for r in table(res, "Unusual journal lines"):
        if "entry" not in r or r["entry"] in seen or len(seen) >= 3:
            continue
        seen.add(r["entry"])
        yield (f"je:{r['entry']}", "info", f"Unusually large journal entry {r['entry']}",
               f"{money(r['amount'])} on account {r['account']} where the usual amount is about {money(r['typical_amount'])}. Memo: {r.get('memo') or '-'}.",
               abs(n(r.get("amount"))), "Have someone confirm the entry is genuine.")


# ------------------------------------------------------------------ BANKING
def stale_bank_items(res, today):
    old = n(kpi(res, "Older than 90 days"))
    if old:
        yield (f"recon:{wk(today)}", "warning", f"{plural(int(old), 'bank item')} unreconciled for more than 90 days",
               f"{int(n(kpi(res, 'Unreconciled items')))} items are open in total; the oldest is {int(n(kpi(res, 'Oldest item (days)')))} days old.",
               None, "Reconcile them; old open items hide errors and fraud.")


def cheques_maturing(res, today):
    v = n(kpi(res, "Maturing in 7 days"))
    if v:
        yield (f"cheques:{wk(today)}", "info", f"Post-dated cheques worth {money(v)} mature within a week",
               f"Net effect of all post-dated cheques on cash: {money(n(kpi(res, 'Net cash effect')))}.", v, "Make sure they are deposited or funded on the due date.")


def silent_customers(res, today):
    k = n(kpi(res, "No payment in 90+ days"))
    if k:
        yield (f"nopay:{wk(today)}", "warning", f"{plural(int(k), 'customer')} with overdue invoices have not paid anything in 90+ days",
               f"{money(n(kpi(res, 'Total overdue')))} is overdue in total, {money(n(kpi(res, 'Over 90 days')))} of it over 90 days.",
               n(kpi(res, "Over 90 days")) or None, "Start with the collections worklist; the top rows are ranked by priority.")


def payment_run(res, today):
    late, save = n(kpi(res, "Overdue in proposal")), n(kpi(res, "Early-payment savings"))
    if late:
        yield (f"run_late:{wk(today)}", "info", f"The proposed payment run includes {money(late)} that is already overdue",
               "These supplier bills are already late.", late, "Approve them first when cash allows.")
    if save >= 100:
        yield (f"run_save:{wk(today)}", "info", f"Paying early could save {money(save)} in discounts",
               "Some suppliers offer a discount for early payment.", save, "Open the payment run to see which ones.")


# ------------------------------------------------------------------ PURCHASING
def price_jumps(res, today):
    for r in table(res, "Unusual purchase prices")[:3]:
        if n(r.get("deviation_pct")) > 25:
            yield (f"price:{r['doc']}:{r['item_code']}", "warning", f"Supplier price for {r['item_code']} looks high",
                   f"Invoice {r['doc']} from {r['card_code']} is {r['deviation_pct']:.0f}% above the usual price ({r['typical_price']:.2f}, based on {r['history_size']} earlier purchases).",
                   None, "Ask the supplier to explain or correct the invoice before paying it.")


def duplicates(res, today):
    for r in [r for r in table(res, "Possible duplicates") if r.get("card_code") and r.get("reference")][:3]:
        yield (f"dupinv:{r.get('card_code')}:{r.get('reference')}", "warning", "Possible duplicate supplier invoice",
               f"Supplier {r.get('card_code')}, reference {r.get('reference')}: {r.get('reason')}.", None, "Check before paying so the same bill is not paid twice.")


def supplier_delivery(res, today):
    rate = kpi(res, "On-time rate")
    if rate is not None and rate < 80 and n(kpi(res, "Receipts linked to orders")) >= 10:
        bad = sorted((r for r in table(res, "By supplier") if n(r.get("rate")) < 80 and n(r.get("n")) >= 3), key=lambda r: r["rate"])[:3]
        yield (f"supdel:{wk(today)}", "warning", f"Suppliers delivered on time only {rate:.0f}% of the time",
               "Worst: " + ", ".join(f"{r['name']} {r['rate']:.0f}%" for r in bad) if bad else "Receipts arrive later than the promised date.",
               None, "Raise it with the worst suppliers or add safety stock for their items.")


def late_purchase_orders(res, today):
    late = n(kpi(res, "Overdue"))
    if late:
        yield (f"po_late:{wk(today)}", "warning", f"{plural(int(late), 'purchase order')} are past their delivery date",
               f"The oldest is {int(n(kpi(res, 'Oldest overdue (days)')))} days late; {money(n(kpi(res, 'Open value')))} is open in total.", None,
               "Chase the suppliers; check whether production or sales orders are waiting for these items.")


def received_not_invoiced(res, today):
    old_rows = [r for r in table(res, "Open receipts") if n(r.get("age")) > 30]
    if old_rows:
        val = sum(n(r.get("value")) for r in old_rows)
        yield (f"grni:{wk(today)}", "warning", f"{plural(len(old_rows), 'goods receipt')} older than 30 days still have no supplier invoice",
               f"Worth {money(val)} ({money(n(kpi(res, 'Accrual (net of VAT)')))} accrued in total, net of VAT).", val or None,
               "Ask the suppliers for their invoices so costs and payables are complete.")


def stale_requests(res, today):
    old = sum(1 for r in table(res, "Open purchase requests") if n(r.get("age")) > 14)
    if old:
        yield (f"preq:{wk(today)}", "info", f"{plural(old, 'purchase request')} waiting more than 14 days",
               f"The oldest has waited {int(n(kpi(res, 'Oldest (days)')))} days.", None, "Convert them to orders or close them.")


def price_spread(res, today):
    s = n(kpi(res, "Potential saving"))
    if s >= 500:
        yield (f"spread:{today.year}-{today.month}", "info", f"Buying at the lowest price you already paid would save about {money(s)}",
               f"{int(n(kpi(res, 'Items with price spread')))} items were bought at different prices.", s, "Open the report and negotiate the highest-paid items.")


# ------------------------------------------------------------------ INVENTORY
def stock_runout(res, today):
    risky = [r for r in table(res, "Days of cover") if r.get("status") == "Stockout risk"]
    for r in sorted(risky, key=lambda r: r.get("cover_incl") if r.get("cover_incl") is not None else 0)[:3]:
        c = r.get("cover_incl")
        when = "has run out" if (c is not None and c <= 0) else f"will run out in about {c:.0f} days even with open orders"
        yield (f"cover:{r['item']}", "critical" if (c is not None and c <= 3) else "warning", f"{r['name']} {when}",
               f"Average demand is {r['daily']:.1f} per day; available now {r['available']:.0f}.", None, "Order it now or move stock between warehouses.")


def below_minimum(res, today):
    k = n(kpi(res, "Not covered by open orders"))
    if k:
        yield (f"belowmin:{wk(today)}", "warning", f"{plural(int(k), 'item')} below minimum stock with nothing on order",
               f"Restoring the minimum would cost about {money(n(kpi(res, 'Value to restore minimum')))}.", n(kpi(res, "Value to restore minimum")) or None,
               "Open the reorder plan for suggested quantities.")


def expiring_batches(res, today):
    exp, soon = n(kpi(res, "Expired stock value")), n(kpi(res, "Expiring in 30 days"))
    if exp > 0:
        yield (f"expired:{wk(today)}", "critical", f"Expired stock worth {money(exp)} is still on your books",
               "It must not be sold; it should be written off or returned.", exp, "Quarantine and write off or return to the supplier.")
    if soon > 0:
        yield (f"expiring:{wk(today)}", "warning", f"Stock worth {money(soon)} expires within 30 days",
               "Sell it first, discount it, or return it.", soon, "Use first-expiry-first-out and promote these batches.")


def dead_stock(res, today):
    v, dead = n(kpi(res, "Slow + dead stock value")), n(kpi(res, "Dead stock (no sale in look-back)"))
    if v >= 1000:
        yield (f"dead:{today.year}-{today.month}", "info", f"{money(v)} of stock is slow-moving or dead",
               f"{money(dead)} of it has not sold at all in the look-back period.", v, "Discount, bundle or write down the oldest items.")


def overstock(res, today):
    v = n(kpi(res, "Value of excess"))
    if v >= 1000:
        yield (f"overstock:{today.year}-{today.month}", "info", f"{money(v)} of stock is above the maximum level",
               f"{int(n(kpi(res, 'Items over maximum')))} items exceed their maximum.", v, "Stop reordering these and run a promotion.")


def negative_stock(res, today):
    k = n(kpi(res, "Negative stock"))
    if k:
        yield (f"negstock:{wk(today)}", "critical", f"{plural(int(k), 'item')} show negative stock",
               "SAP shows less than zero on hand, which means receipts were not posted or issues were posted twice.", None,
               "Correct the stock before relying on costing or availability.")


# ------------------------------------------------------------------ CONTROLS
def self_approvals(res, today):
    k = n(kpi(res, "Approved by their own creator"))
    if k:
        yield (f"selfappr:{wk(today)}", "warning", f"{plural(int(k), 'request')} approved by the person who created them",
               "The approval control may have been bypassed.", None, "Review the list and fix the approval procedure.")


def after_hours(res, today):
    k, v = n(kpi(res, "Flagged")), n(kpi(res, "Value flagged"))
    if k >= 5:
        yield (f"afterhrs:{wk(today)}", "info", f"{plural(int(k), 'document')} posted outside business hours or on weekends",
               f"Together worth {money(v)}.", v or None, "Look at the by-user table; confirm there was a reason.")


def credit_note_users(res, today):
    for r in [r for r in table(res, "By user") if r.get("flag")][:2]:
        yield (f"cn_user:{r['user']}:{today.year}-{today.month}", "warning", f"{r['user']} issues unusually many credit notes",
               f"{int(r['credits'])} credit memos worth {money(r['credit_value'])}, {r['ratio']:.1f}% of what they invoiced.", r["credit_value"], "Check a sample of their credit notes.")


def sensitive_master_changes(res, today):
    k = n(kpi(res, "Bank / tax ID changes"))
    if k:
        yield (f"bankchg:{wk(today)}", "warning", f"{plural(int(k), 'change')} to bank details or tax IDs of business partners",
               "Changing a supplier's bank account is the most common route for payment fraud.", None, "Confirm each change with the supplier by phone.")


def shared_bank_accounts(res, today):
    k = n(kpi(res, "Sharing a bank account"))
    if k:
        yield (f"sharedbank:{wk(today)}", "critical", (f"{plural(int(k), 'supplier')} {'shares' if k == 1 else 'share'} a bank account with another supplier"),
               "Different supplier records pointing at the same bank account can mean a fake or duplicate supplier.", None, "Investigate before the next payment run.")


def over_limit_sales(res, today):
    k = n(kpi(res, "Sold to them in period"))
    if k:
        yield (f"overlimit:{wk(today)}", "warning", f"Sales of {money(k)} were made to customers who were over their credit limit",
               f"{int(n(kpi(res, 'Customers over credit limit')))} customers are over their limit.", k, "Review who authorised these sales.")


def round_invoices(res, today):
    k, v = n(kpi(res, "Round amounts")), n(kpi(res, "Value flagged"))
    if k >= 5:
        yield (f"round:{wk(today)}", "info", f"{plural(int(k), 'supplier invoice')} have suspiciously round amounts",
               f"Worth {money(v)} together.", v or None, "Check them against purchase orders and receipts.")


# ------------------------------------------------------------------ OPERATIONS, PROJECTS, CRM, DATA
def blocked_production(res, today):
    k = n(kpi(res, "Orders that cannot start"))
    if k:
        yield (f"prod_block:{wk(today)}", "warning", f"{plural(int(k), 'production order')} cannot start for lack of components",
               f"{int(n(kpi(res, 'Overdue and blocked')))} of them are already overdue.", None, "Order the short components (see the Short components table).")


def late_production(res, today):
    k = n(kpi(res, "Overdue"))
    if k:
        yield (f"prod_late:{wk(today)}", "info", f"{plural(int(k), 'production order')} past their due date",
               f"{int(n(kpi(res, 'Released')))} are released in total.", None, "Reschedule or expedite.")


def projects_over(res, today):
    for r in [r for r in table(res, "Projects") if r.get("flag")][:3]:
        yield (f"proj:{r.get('code')}:{wk(today)}", "warning", f"Project {r['name']} is over its cost budget",
               f"Cost to date {money(r['cost'])} against a budget of {money(n(r.get('budget')))}; margin {n(r.get('margin_pct')):.0f}%.",
               max(0, n(r["cost"]) - n(r.get("budget"))) or None, "Review costs with the project manager.")


def contracts_ending(res, today):
    soon = [r for r in table(res, "Contracts") if 0 <= n(r.get("days")) <= 30]
    if soon:
        names = ", ".join(sorted({r["name"] for r in soon}))[:120]
        yield (f"contracts:{wk(today)}", "info", (f"{plural(len(soon), 'service contract')} {'ends' if len(soon) == 1 else 'end'} within 30 days"), f"Customers: {names}.",
               None, "Contact them about renewal before the contract lapses.")


def overdue_followups(res, today):
    k = n(kpi(res, "Overdue"))
    if k >= 3:
        yield (f"crm_over:{wk(today)}", "info", f"{plural(int(k), 'CRM activity', 'CRM activities')} are overdue", "Follow-ups that were due have not been completed.",
               None, "Assign or close them so no customer is forgotten.")


def stale_service_calls(res, today):
    old = [r for r in table(res, "Open calls") if n(r.get("age")) > 14]
    if old:
        yield (f"calls:{wk(today)}", "warning", f"{plural(len(old), 'service call')} open for more than 14 days",
               f"The oldest is {int(max(n(r['age']) for r in old))} days old.", None, "Resolve or escalate them.")


def data_quality(res, today):
    k = n(kpi(res, "Issues found"))
    if k >= 5:
        kinds = {}
        for r in table(res, "Issues"):
            kinds[r.get("problem")] = kinds.get(r.get("problem"), 0) + 1
        top = ", ".join(f"{p} ({c})" for p, c in sorted(kinds.items(), key=lambda x: -x[1])[:3])
        yield (f"dq:{today.year}-{today.month}", "info", f"{int(k)} problems found in master data", f"Most common: {top}.", None,
               "Fix them; bad master data causes wrong invoices and reports.")


# (report id, parameters, rule, category label)
RULES = [
    ("sales.lost_customers", {"days": "60", "top": "5"}, lapsed, "Sales"),
    ("sales.below_cost", {"period": "this_month"}, below_cost, "Sales"),
    ("sales.vs_budget", {}, off_budget, "Sales"),
    ("sales.order_backlog", {}, sales_overdue_orders, "Sales"),
    ("sales.unbilled_deliveries", {}, unbilled, "Sales"),
    ("sales.delivery_performance", {"period": "last_90_days"}, late_deliveries, "Sales"),
    ("sales.otif", {"period": "last_90_days"}, otif, "Sales"),
    ("sales.top_movers", {}, declining_items, "Sales"),
    ("sales.returns_analysis", {"period": "last_90_days"}, returns, "Sales"),
    ("sales.discounts", {"period": "last_90_days"}, heavy_discounts, "Sales"),
    ("sales.pareto_customers", {"period": "last_12_months"}, customer_concentration, "Sales"),
    ("sales.margin_by_customer", {"period": "last_90_days"}, loss_making_customers, "Sales"),
    ("finance.receivables_ageing", {}, old_debts, "Finance"),
    ("finance.credit_exposure", {}, credit_limit, "Finance"),
    ("finance.payables_ageing", {}, old_payables, "Finance"),
    ("finance.overdue_bills", {}, overdue_bills, "Finance"),
    ("finance.cash_forecast", {}, cash_runs_short, "Finance"),
    ("finance.trial_balance", {}, books_dont_balance, "Finance"),
    ("finance.balance_sheet", {}, balance_sheet_check, "Finance"),
    ("finance.profit_and_loss", {"period": "this_month"}, net_loss, "Finance"),
    ("finance.unusual_journals", {"period": "last_30_days"}, odd_journals, "Finance"),
    ("banking.unreconciled", {}, stale_bank_items, "Banking"),
    ("banking.postdated_cheques", {}, cheques_maturing, "Banking"),
    ("banking.collections", {}, silent_customers, "Banking"),
    ("banking.payment_run", {}, payment_run, "Banking"),
    ("purchasing.price_anomalies", {"period": "last_90_days"}, price_jumps, "Purchasing"),
    ("purchasing.duplicate_invoices", {}, duplicates, "Purchasing"),
    ("purchasing.supplier_delivery", {"period": "last_90_days"}, supplier_delivery, "Purchasing"),
    ("purchasing.open_po_backlog", {}, late_purchase_orders, "Purchasing"),
    ("purchasing.grni", {}, received_not_invoiced, "Purchasing"),
    ("purchasing.open_requests", {}, stale_requests, "Purchasing"),
    ("purchasing.price_variance", {"period": "last_90_days"}, price_spread, "Purchasing"),
    ("inventory.stock_cover", {}, stock_runout, "Inventory"),
    ("inventory.below_minimum", {}, below_minimum, "Inventory"),
    ("inventory.batch_expiry", {}, expiring_batches, "Inventory"),
    ("inventory.slow_moving", {}, dead_stock, "Inventory"),
    ("inventory.overstock", {}, overstock, "Inventory"),
    ("inventory.stockouts", {}, negative_stock, "Inventory"),
    ("controls.self_approval", {"period": "last_30_days"}, self_approvals, "Controls"),
    ("controls.after_hours", {"period": "last_30_days"}, after_hours, "Controls"),
    ("controls.credit_notes_by_user", {"period": "last_90_days"}, credit_note_users, "Controls"),
    ("controls.master_changes", {"period": "last_30_days"}, sensitive_master_changes, "Controls"),
    ("controls.duplicate_suppliers", {}, shared_bank_accounts, "Controls"),
    ("controls.price_and_credit_overrides", {"period": "last_30_days"}, over_limit_sales, "Controls"),
    ("controls.round_and_threshold", {"period": "last_90_days"}, round_invoices, "Controls"),
    ("operations.component_shortages", {}, blocked_production, "Operations"),
    ("operations.production_orders", {}, late_production, "Operations"),
    ("projects.profitability", {}, projects_over, "Operations"),
    ("crm.contracts_expiring", {}, contracts_ending, "Customers"),
    ("crm.activities", {}, overdue_followups, "Customers"),
    ("crm.service_calls", {}, stale_service_calls, "Customers"),
    ("master.data_quality", {}, data_quality, "Data quality"),
]
