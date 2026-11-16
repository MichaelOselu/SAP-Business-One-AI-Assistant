"""Project profitability, production variance and shortages, batch expiry / ageing / traceability."""
from collections import defaultdict
from datetime import timedelta

from app.reports.engine import HEADER_FIELDS, Out, Param, group, num, parse_date, pct, r2, report, top_chart
from app.reports.finance import chart_of_accounts
from app.reports.profit import names
from app.reports.sales import P_TOP


# ----------------------------------------------------------------------
@report("projects.profitability", "Project profitability: budget vs actual vs billed", "projects",
        "For each project: what you billed, what it cost (expense postings tagged to the project), the margin and how much of the cost budget is used.",
        params=[Param("project", "Project code (empty = all)", "text"), Param("years", "Look back (years)", "int", 3, minimum=1, maximum=10), P_TOP],
        tags=("project", "project profitability", "budget", "job costing", "billed", "cost", "wip", "project margin"))
async def project_profitability(ctx, out: Out):
    only = (ctx.p.get("project") or "").strip()
    start = ctx.today - timedelta(days=365 * ctx.p["years"])
    amount = await ctx.line_amount_fn()
    billed = defaultdict(float)
    for entity, sign in (("Invoices", 1), ("CreditNotes", -1)):
        for d in await ctx.docs(entity, start=start, end=ctx.today, lines=True, select=HEADER_FIELDS + ",Project", tag=entity):
            for ln in d.get("DocumentLines") or []:
                p = ln.get("ProjectCode") or d.get("Project")
                if p:
                    billed[str(p)] += sign * amount(d, ln)
    acc = await chart_of_accounts(ctx)
    entries = await ctx.docs("JournalEntries", start=start, end=ctx.today, date_field="ReferenceDate", include_cancelled=True,
                             select="JdtNum,ReferenceDate,Memo,JournalEntryLines", tag="journal entries")
    cost = defaultdict(float)
    for e in entries:
        for ln in e.get("JournalEntryLines") or []:
            p = ln.get("ProjectCode")
            if p and str(acc.get(ln.get("AccountCode"), {}).get("AccountType")) == "at_Expenses":
                cost[str(p)] += num(ln.get("Debit")) - num(ln.get("Credit"))
    budget = defaultdict(float)
    for b in ctx.extra.get("budgets", []):
        if b.get("kind") == "project" and b.get("dimension") == "project":
            budget[str(b["key"])] += float(b["amount"])
    nm = await names(ctx, "Projects", "Code", "Name")
    codes = sorted(set(billed) | set(cost) | set(budget))
    if only:
        codes = [c for c in codes if c == only]
    rows = []
    for c in codes:
        b, k, bud = billed.get(c, 0.0), cost.get(c, 0.0), budget.get(c, 0.0)
        rows.append({"name": nm.get(c) or c, "code": c, "billed": r2(b), "cost": r2(k), "margin": r2(b - k), "margin_pct": pct(b - k, b), "budget": r2(bud) if bud else None,
                     "used": pct(k, bud) if bud else None, "left": r2(bud - k) if bud else None,
                     "flag": "Over cost budget" if bud and k > bud else ("Costs exceed billing" if k > b > 0 else ("Cost but nothing billed" if k > 0 and b <= 0 else ""))})
    rows.sort(key=lambda r: -r["billed"])
    tb, tc = sum(r["billed"] for r in rows), sum(r["cost"] for r in rows)
    out.kpi("Projects", len(rows), "int")
    out.kpi("Billed", r2(tb), "money")
    out.kpi("Cost to date", r2(tc), "money")
    out.kpi("Margin", pct(tb - tc, tb), "pct")
    out.kpi("Over cost budget", sum(1 for r in rows if r["flag"] == "Over cost budget"), "int")
    top_chart(out, "Billed by project", rows, "name", "billed", n=10)
    out.chart("bar", "Billed vs cost (top 10 projects)", [r["name"] for r in rows[:10]], {"Billed": [r["billed"] for r in rows[:10]], "Cost": [r["cost"] for r in rows[:10]]})
    out.table("Projects", [("name", "Project", "text"), ("code", "Code", "text"), ("billed", "Billed", "money"), ("cost", "Cost", "money"), ("margin", "Margin", "money"), ("margin_pct", "Margin %", "pct"),
                           ("budget", "Cost budget", "money"), ("used", "Budget used %", "pct"), ("left", "Budget left", "money"), ("flag", "Note", "text")], rows[: ctx.p["top"] * 2],
              total={"name": "Total", "billed": r2(tb), "cost": r2(tc), "margin": r2(tb - tc), "margin_pct": pct(tb - tc, tb)})
    out.note("Billed = A/R invoices less credit memos carrying the project. Cost = expense-account journal postings carrying the project (so purchases, payroll and stock issues count only if SAP posts them to the project). "
             "Cost budgets are entered under Reports > Budgets (Project cost).")
    if not billed and not cost:
        out.note("No invoices or expense postings carry a project code in this period. Assign projects in SAP documents for this report to be meaningful.")


# ----------------------------------------------------------------------
STATUS = lambda r: str(r.get("ProductionOrderStatus") or "").replace("bopos", "")


@report("operations.production_variance", "Production variance (planned vs actual)", "operations",
        "Per production order: planned vs completed quantity and components issued vs expected, valued at average cost.",
        params=[Param("status", "Orders", "choice", "closed", (("closed", "Closed orders"), ("released", "Released (in progress)"), ("all", "All"))), P_TOP],
        period="last_90_days", tags=("production variance", "manufacturing", "yield", "scrap", "bom", "material usage", "cost variance"))
async def production_variance(ctx, out: Out):
    orders = await ctx.rows("ProductionOrders", tag="production orders")
    items = await ctx.lookup("Items", "ItemCode", "ItemCode,ItemName,MovingAveragePrice,LastPurchasePrice")
    want = ctx.p["status"] or "closed"
    rows, comp = [], defaultdict(lambda: {"exp": 0.0, "iss": 0.0, "var_cost": 0.0})
    for o in orders:
        d = parse_date(o.get("PostingDate") or o.get("StartDate"))
        if not d or not (ctx.start <= d <= ctx.end):
            continue
        st = STATUS(o)
        if want != "all" and st.lower() != want:
            continue
        if st in ("Cancelled", "Planned"):
            continue
        planned, done = num(o.get("PlannedQuantity")), num(o.get("CompletedQuantity"))
        ratio = (done / planned) if planned else 0.0
        exp_cost = iss_cost = 0.0
        for ln in o.get("ProductionOrderLines") or []:
            code = ln.get("ItemNo")
            unit = num((items.get(code) or {}).get("MovingAveragePrice")) or num((items.get(code) or {}).get("LastPurchasePrice"))
            expected = num(ln.get("PlannedQuantity")) * (ratio if st == "Closed" else 1.0)
            issued = num(ln.get("IssuedQuantity"))
            exp_cost += expected * unit
            iss_cost += issued * unit
            c = comp[code]
            c["exp"] += expected
            c["iss"] += issued
            c["var_cost"] += (issued - expected) * unit
        rows.append({"order": o.get("DocumentNumber") or o.get("AbsoluteEntry"), "item": o.get("ItemNo"), "status": st, "planned": planned, "done": done,
                     "qty_var": pct(done - planned, planned), "expected": r2(exp_cost), "issued": r2(iss_cost), "var": r2(iss_cost - exp_cost), "var_pct": pct(iss_cost - exp_cost, exp_cost)})
    rows.sort(key=lambda r: -abs(r["var"]))
    out.kpi("Orders", len(rows), "int")
    out.kpi("Quantity completed vs planned", pct(sum(r["done"] for r in rows), sum(r["planned"] for r in rows)), "pct")
    out.kpi("Components expected", r2(sum(r["expected"] for r in rows)), "money")
    out.kpi("Components issued", r2(sum(r["issued"] for r in rows)), "money")
    out.kpi("Usage variance", r2(sum(r["var"] for r in rows)), "money", hint="positive = used more than expected")
    crow = sorted(({"item": k, "name": (items.get(k) or {}).get("ItemName") or k, "expected": r2(v["exp"]), "issued": r2(v["iss"]), "var_cost": r2(v["var_cost"])} for k, v in comp.items()),
                  key=lambda r: -abs(r["var_cost"]))
    top_chart(out, "Biggest usage variances by component", crow, "name", "var_cost", n=10)
    out.table("By production order", [("order", "Order", "text"), ("item", "Item", "text"), ("status", "Status", "text"), ("planned", "Planned", "num"), ("done", "Completed", "num"), ("qty_var", "Qty variance %", "pct"),
                                      ("expected", "Expected component cost", "money"), ("issued", "Issued component cost", "money"), ("var", "Variance", "money"), ("var_pct", "Variance %", "pct")], rows[: ctx.p["top"] * 2])
    out.table("By component", [("name", "Component", "text"), ("expected", "Expected qty", "num"), ("issued", "Issued qty", "num"), ("var_cost", "Variance cost", "money")], crow[: ctx.p["top"]])
    out.note("Expected = the order's planned component quantity scaled to the quantity actually completed. Valued at current average cost, not at the cost when issued. "
             "Labour and overhead are not included.")
    if rows and not any(o.get("ProductionOrderLines") for o in orders):
        ctx.warnings.append("The production orders returned no component lines, so only quantity variance is shown.")


@report("operations.component_shortages", "Component shortages for production orders", "operations",
        "Open production orders (planned/released): components still to issue vs stock on hand, so you know which orders cannot start.",
        params=[P_TOP], tags=("shortages", "components", "mrp", "production planning", "materials", "bom", "can we build"))
async def component_shortages(ctx, out: Out):
    orders = await ctx.rows("ProductionOrders", tag="production orders")
    items = await ctx.lookup("Items", "ItemCode", "ItemCode,ItemName,ItemWarehouseInfoCollection,QuantityOnStock")
    onhand = {}
    for code, it in items.items():
        whs = it.get("ItemWarehouseInfoCollection") or []
        onhand[code] = sum(num(w.get("InStock")) for w in whs) if whs else num(it.get("QuantityOnStock"))
    need, by_order = defaultdict(float), defaultdict(list)
    open_orders = [o for o in orders if STATUS(o) in ("Planned", "Released")]
    for o in sorted(open_orders, key=lambda o: str(o.get("DueDate") or "")):
        for ln in o.get("ProductionOrderLines") or []:
            rem = num(ln.get("PlannedQuantity")) - num(ln.get("IssuedQuantity"))
            if rem > 0 and ln.get("ItemNo"):
                need[ln["ItemNo"]] += rem
                by_order[o.get("DocumentNumber") or o.get("AbsoluteEntry")].append((ln["ItemNo"], rem))
    short = {c: need[c] - onhand.get(c, 0.0) for c in need if need[c] > onhand.get(c, 0.0) + 1e-9}
    rows = sorted(({"code": c, "name": (items.get(c) or {}).get("ItemName") or c, "need": r2(need[c]), "onhand": r2(onhand.get(c, 0.0)), "short": r2(s),
                    "orders": sum(1 for lst in by_order.values() if any(i == c for i, _ in lst))} for c, s in short.items()), key=lambda r: -r["short"])
    blocked = []
    for o in open_orders:
        no = o.get("DocumentNumber") or o.get("AbsoluteEntry")
        miss = [i for i, rem in by_order.get(no, []) if i in short]
        if by_order.get(no):
            blocked.append({"order": no, "item": o.get("ItemNo"), "status": STATUS(o), "due": o.get("DueDate"), "components": len(by_order[no]), "short": len(miss),
                            "ready": "Yes" if not miss else "No",
                            "late": "Yes" if (parse_date(o.get("DueDate")) or ctx.today) < ctx.today else ""})
    out.kpi("Open production orders", len(open_orders), "int")
    out.kpi("Components short", len(rows), "int")
    out.kpi("Orders that cannot start", sum(1 for b in blocked if b["ready"] == "No"), "int")
    out.kpi("Overdue and blocked", sum(1 for b in blocked if b["ready"] == "No" and b["late"]), "int")
    top_chart(out, "Biggest shortages (quantity)", rows, "name", "short", n=10)
    out.table("Short components", [("name", "Component", "text"), ("code", "Code", "text"), ("need", "Still to issue", "num"), ("onhand", "On hand", "num"), ("short", "Short by", "num"), ("orders", "Orders affected", "int")], rows[: ctx.p["top"] * 2])
    out.table("Orders", [("order", "Order", "text"), ("item", "Item", "text"), ("status", "Status", "text"), ("due", "Due", "date"), ("components", "Components", "int"), ("short", "Short", "int"),
                         ("ready", "Can start", "text"), ("late", "Overdue", "text")], sorted(blocked, key=lambda b: (b["ready"] == "Yes", str(b["due"])))[: ctx.p["top"] * 2])
    out.note("Total stock across all warehouses is compared with the remaining requirement of all open orders together; purchase orders on the way are not counted.")


# ----------------------------------------------------------------------
def _cost(items, code):
    it = items.get(code) or {}
    return num(it.get("MovingAveragePrice")) or num(it.get("LastPurchasePrice"))


async def _batches(ctx, warehouse=None):
    rows = await ctx.sql_rows("BatchStock", select="ItemCode,BatchNumber,WarehouseCode,Quantity,ExpirationDate,AdmissionDate", tag="batch stock")
    items = await ctx.lookup("Items", "ItemCode", "ItemCode,ItemName,MovingAveragePrice,LastPurchasePrice")
    out = []
    for r in rows:
        q = num(r.get("Quantity"))
        if q <= 0 or (warehouse and r.get("WarehouseCode") != warehouse):
            continue
        code = r.get("ItemCode")
        out.append({"item": code, "name": (items.get(code) or {}).get("ItemName") or code, "batch": r.get("BatchNumber"), "warehouse": r.get("WarehouseCode"), "qty": q,
                    "value": r2(q * _cost(items, code)), "expiry": parse_date(r.get("ExpirationDate")), "in": parse_date(r.get("AdmissionDate"))})
    return out


@report("inventory.batch_expiry", "Batch expiry: expired and expiring in 30/60/90 days", "inventory",
        "Stock by batch that has expired or will expire soon, with quantity and value at risk.",
        params=[Param("warehouse", "Warehouse", "text", lookup="warehouse"), P_TOP],
        tags=("expiry", "expiring stock", "batches", "shelf life", "expired", "write off", "fefo"))
async def batch_expiry(ctx, out: Out):
    rows = await _batches(ctx, (ctx.p.get("warehouse") or "").strip() or None)
    bk = (("Expired", lambda d: d < 0), ("0-30 days", lambda d: 0 <= d <= 30), ("31-60 days", lambda d: 30 < d <= 60), ("61-90 days", lambda d: 60 < d <= 90), ("Later", lambda d: d > 90))
    for r in rows:
        r["days"] = (r["expiry"] - ctx.today).days if r["expiry"] else None
        r["bucket"] = next((n for n, f in bk if r["days"] is not None and f(r["days"])), "No expiry date")
    val = lambda name: r2(sum(r["value"] for r in rows if r["bucket"] == name))
    out.kpi("Expired stock value", val("Expired"), "money", hint=f"{sum(1 for r in rows if r['bucket'] == 'Expired')} batches")
    out.kpi("Expiring in 30 days", val("0-30 days"), "money")
    out.kpi("Expiring in 31-60 days", val("31-60 days"), "money")
    out.kpi("Expiring in 61-90 days", val("61-90 days"), "money")
    out.kpi("Batches with stock", len(rows), "int")
    names_ = [n for n, _ in bk]
    out.chart("bar", "Stock value by time to expiry", names_, {"Value": [val(n) for n in names_]})
    risky = sorted((r for r in rows if r["bucket"] in names_[:4]), key=lambda r: r["days"])
    out.table("Batches to act on", [("item", "Item", "text"), ("name", "Name", "text"), ("batch", "Batch", "text"), ("warehouse", "Warehouse", "text"), ("qty", "Quantity", "num"),
                                    ("expiry", "Expires", "date"), ("days", "Days left", "days"), ("value", "Value", "money")],
              [{**{k: r[k] for k in ("item", "name", "batch", "warehouse", "qty", "days", "value")}, "expiry": r["expiry"].isoformat()} for r in risky[: ctx.p["top"] * 4]])
    out.note("Value at average cost. Sell or move the 0-30 day batches first (first-expiry-first-out). Expired stock usually needs a write-off posting.")
    if any(r["bucket"] == "No expiry date" for r in rows):
        out.note(f"{sum(1 for r in rows if r['bucket'] == 'No expiry date')} batches have no expiry date and are not counted above.")


@report("inventory.batch_ageing", "Aged stock by batch", "inventory",
        "How long each batch has been in stock, by age band, with the oldest batches and the value tied up in them.",
        params=[Param("warehouse", "Warehouse", "text", lookup="warehouse"), P_TOP],
        tags=("aged stock", "stock ageing", "batches", "obsolete", "old stock", "slow moving", "batch age"))
async def batch_ageing(ctx, out: Out):
    rows = await _batches(ctx, (ctx.p.get("warehouse") or "").strip() or None)
    bands = (("0-30", 0, 30), ("31-90", 31, 90), ("91-180", 91, 180), ("181-365", 181, 365), ("Over 1 year", 366, 10**6))
    for r in rows:
        r["age"] = (ctx.today - r["in"]).days if r["in"] else None
        r["band"] = next((n for n, lo, hi in bands if r["age"] is not None and lo <= r["age"] <= hi), "Unknown")
    total = sum(r["value"] for r in rows)
    out.kpi("Stock value in batches", r2(total), "money")
    out.kpi("Older than 180 days", r2(sum(r["value"] for r in rows if (r["age"] or 0) > 180)), "money", hint=f"{pct(sum(r['value'] for r in rows if (r['age'] or 0) > 180), total) or 0}% of batch stock")
    out.kpi("Older than 1 year", r2(sum(r["value"] for r in rows if (r["age"] or 0) > 365)), "money")
    out.kpi("Oldest batch (days)", max((r["age"] or 0 for r in rows), default=0), "days")
    n = [b[0] for b in bands]
    out.chart("bar", "Stock value by age band (days)", n, {"Value": [r2(sum(r["value"] for r in rows if r["band"] == x)) for x in n]})
    gi = group(rows, lambda r: r["name"])
    irow = sorted(({"name": k, "batches": len(v), "qty": r2(sum(x["qty"] for x in v)), "value": r2(sum(x["value"] for x in v)), "oldest": max((x["age"] or 0 for x in v), default=0)} for k, v in gi.items()),
                  key=lambda r: -r["value"])
    out.table("By item", [("name", "Item", "text"), ("batches", "Batches", "int"), ("qty", "Quantity", "num"), ("value", "Value", "money"), ("oldest", "Oldest (days)", "days")], irow[: ctx.p["top"] * 2])
    out.table("Oldest batches", [("item", "Item", "text"), ("batch", "Batch", "text"), ("warehouse", "Warehouse", "text"), ("in", "In stock since", "date"), ("age", "Age (days)", "days"), ("qty", "Quantity", "num"), ("value", "Value", "money")],
              [{**{k: r[k] for k in ("item", "batch", "warehouse", "age", "qty", "value")}, "in": r["in"].isoformat() if r["in"] else None}
               for r in sorted(rows, key=lambda r: -(r["age"] or 0))[: ctx.p["top"] * 3]])
    out.note("Age counts from the batch admission date held in SAP.")


# ----------------------------------------------------------------------
LOG_TYPES = {"13": "A/R invoice", "14": "A/R credit memo", "15": "Delivery", "16": "Sales return", "18": "A/P invoice", "19": "A/P credit memo", "20": "Goods receipt PO", "21": "Goods return",
             "59": "Goods receipt", "60": "Goods issue", "67": "Stock transfer", "202": "Production order", "10000071": "Inventory posting"}


@report("inventory.batch_trace", "Batch traceability (where did this batch come from and go?)", "inventory",
        "Every stock movement of one batch: received from which supplier, sold or issued to whom. Built for recalls and quality queries.",
        params=[Param("item", "Item code", "text", lookup="item", required=True), Param("batch", "Batch number", "text", required=True)], tags=("traceability", "recall", "batch", "lot", "quality", "genealogy", "where used"))
async def batch_trace(ctx, out: Out):
    item, batch = ctx.p["item"].strip(), ctx.p["batch"].strip()
    esc = lambda s: s.replace("'", "''")
    found = await ctx.sql_rows("BatchNumberDetails", select="DocEntry,ItemCode,Batch,ExpirationDate", filter=f"ItemCode eq '{esc(item)}' and Batch eq '{esc(batch)}'", tag="batch master")
    found = [f for f in found if f.get("ItemCode") == item and str(f.get("Batch")) == batch]          # re-check: SAP already filtered, this makes it right regardless
    if not found:
        out.note(f"Batch '{batch}' of item '{item}' was not found.")
        return
    abs_entry = num(found[0].get("DocEntry"))
    log = await ctx.sql_rows("StockLog", select="LogEntry,ItemCode,DocEntry,DocNum,DocDate,DocumentType,CardCode,CardName,Quantity,StockLogLines", filter=f"ItemCode eq '{esc(item)}'", tag="stock log")
    rows = []
    for e in (x for x in log if x.get("ItemCode") == item):
        qty = sum(num(x.get("Quantity")) for x in e.get("StockLogLines") or [] if num(x.get("BatchAbsEntry")) == abs_entry)
        if not qty:
            continue
        kind = LOG_TYPES.get(str(e.get("DocumentType")), f"Document type {e.get('DocumentType')}")
        rows.append({"date": e.get("DocDate"), "type": kind, "doc": e.get("DocNum"), "partner": e.get("CardName") or e.get("CardCode"), "code": e.get("CardCode"), "qty": r2(qty)})
    rows.sort(key=lambda r: str(r["date"]))
    out.kpi("Movements", len(rows), "int")
    out.kpi("Received from suppliers", len({r["code"] for r in rows if r["type"] in ("Goods receipt PO", "A/P invoice") and r["code"]}), "int", hint="distinct suppliers")
    out.kpi("Customers supplied", len({r["code"] for r in rows if r["type"] in ("Delivery", "A/R invoice") and r["code"]}), "int", hint="distinct customers")
    out.kpi("Expiry", found[0].get("ExpirationDate") or "none", "text")
    out.table(f"Movements of batch {batch}", [("date", "Date", "date"), ("type", "Movement", "text"), ("doc", "Document", "int"), ("partner", "Customer / supplier", "text"), ("qty", "Quantity", "num")], rows)
    out.note("Built from SAP's inventory transaction log (OITL/ITL1). Compare with SAP's own 'Batch Number Transactions' report the first time you use it: document type codes and quantity signs vary between versions.")
