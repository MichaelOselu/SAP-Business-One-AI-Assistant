"""CRM, service, production and master-data reports."""
from collections import defaultdict
from datetime import timedelta

from app.reports.engine import (
    Out, Param, div, group, num, parse_date, pct, r2, report, top_chart,
)

P_TOP = Param("top", "Rows to show", "int", 50, minimum=5, maximum=500)


@report("crm.pipeline", "Sales pipeline", "crm",
        "Open sales opportunities by stage and salesperson: count, potential and weighted value.",
        params=[P_TOP], tags=("opportunities", "pipeline", "crm", "forecast", "leads", "weighted"))
async def pipeline(ctx, out: Out):
    rows = await ctx.rows("SalesOpportunities", tag="sales opportunities")
    opn = [r for r in rows if str(r.get("Status", "sos_Open")).lower() in ("sos_open", "open", "o")]
    pot = lambda r: num(r.get("MaxLocalTotal") or r.get("PotentialAmount") or r.get("MaxSumLC"))
    wtd = lambda r: num(r.get("WeightedSumLC")) or pot(r) * num(r.get("ClosingPercentage")) / 100
    out.kpi("Open opportunities", len(opn), "int")
    out.kpi("Potential value", r2(sum(pot(r) for r in opn)), "money")
    out.kpi("Weighted value", r2(sum(wtd(r) for r in opn)), "money")
    won = [r for r in rows if any(w in str(r.get("Status", "")).lower() for w in ("sold", "won"))]
    lost = [r for r in rows if any(w in str(r.get("Status", "")).lower() for w in ("missed", "lost"))]
    out.kpi("Win rate", pct(len(won), len(won) + len(lost)), "pct", hint=f"{len(won)} won / {len(lost)} lost")
    stages = group(opn, lambda r: str(r.get("CurrentStageNo") or r.get("CurrentStageName") or "-"))
    srows = [{"stage": k, "count": len(v), "potential": r2(sum(pot(r) for r in v)), "weighted": r2(sum(wtd(r) for r in v))} for k, v in stages.items()]
    srows.sort(key=lambda r: r["stage"])
    out.chart("bar", "Potential vs weighted by stage", [r["stage"] for r in srows],
              {"Potential": [r["potential"] for r in srows], "Weighted": [r["weighted"] for r in srows]})
    out.table("By stage", [("stage", "Stage", "text"), ("count", "Opportunities", "int"), ("potential", "Potential", "money"), ("weighted", "Weighted", "money")], srows)
    det = sorted(opn, key=lambda r: -pot(r))[:ctx.p["top"]]
    out.table("Open opportunities", [("name", "Opportunity", "text"), ("customer", "Customer", "text"), ("close", "Expected close", "date"),
                                     ("stage", "Stage", "text"), ("potential", "Potential", "money"), ("pct", "Chance %", "num")],
              [{"name": r.get("OpportunityName") or r.get("SequentialNo"), "customer": r.get("CardCode"), "close": r.get("ClosingDate"),
                "stage": r.get("CurrentStageNo"), "potential": r2(pot(r)), "pct": num(r.get("ClosingPercentage"))} for r in det])



@report("crm.activities", "Activities & follow-ups", "crm",
        "Calls, meetings and tasks: open versus done, overdue follow-ups, workload per user.",
        params=[P_TOP], period="last_30_days", tags=("activities", "tasks", "meetings", "calls", "follow-up", "crm"))
async def activities(ctx, out: Out):
    rows = await ctx.rows("Activities", tag="activities")
    inrange = [r for r in rows if (d := parse_date(r.get("StartDate") or r.get("ActivityDate"))) and ctx.start <= d <= ctx.end]
    done = [r for r in inrange if str(r.get("Closed")).lower() in ("tyes", "yes", "true")]
    openx = [r for r in inrange if r not in done]
    late = [r for r in openx if (d := parse_date(r.get("EndDueDate") or r.get("StartDate"))) and d < ctx.today]
    out.kpi("Activities", len(inrange), "int")
    out.kpi("Completed", len(done), "int", hint=f"{pct(len(done), len(inrange)) or 0}%")
    out.kpi("Open", len(openx), "int")
    out.kpi("Overdue", len(late), "int")
    byu = group(inrange, lambda r: str(r.get("HandledBy") or r.get("HandledByEmployee") or "(unassigned)"))
    urows = sorted(({"user": k, "total": len(v), "open": sum(1 for r in v if r in openx)} for k, v in byu.items()), key=lambda r: -r["total"])
    top_chart(out, "Activities per user", urows, "user", "total")
    out.table("Workload", [("user", "Handled by", "text"), ("total", "Activities", "int"), ("open", "Open", "int")], urows)
    out.table("Overdue follow-ups", [("id", "No.", "text"), ("type", "Type", "text"), ("customer", "Business partner", "text"), ("due", "Due", "date"), ("subject", "Subject", "text")],
              [{"id": r.get("ActivityCode"), "type": r.get("Activity"), "customer": r.get("CardCode"), "due": r.get("EndDueDate") or r.get("StartDate"),
                "subject": r.get("Subject") or r.get("Details")} for r in late[:ctx.p["top"]]])



@report("crm.service_calls", "Service calls", "crm",
        "Service calls opened in the period: status, priority, age of open calls and resolution time.",
        period="last_90_days", tags=("service", "support", "tickets", "calls", "sla"))
async def service_calls(ctx, out: Out):
    rows = await ctx.rows("ServiceCalls", tag="service calls")
    mine = [r for r in rows if (d := parse_date(r.get("CreationDate"))) and ctx.start <= d <= ctx.end]
    closed = [r for r in mine if parse_date(r.get("ClosingDate"))]
    openx = [r for r in mine if r not in closed]
    res = [(parse_date(r["ClosingDate"]) - parse_date(r["CreationDate"])).days for r in closed]
    out.kpi("Calls opened", len(mine), "int")
    out.kpi("Still open", len(openx), "int")
    out.kpi("Avg days to close", r2(div(sum(res), len(res))), "days")
    byp = group(mine, lambda r: str(r.get("Priority") or "(none)"))
    out.chart("doughnut", "By priority", list(byp), {"Calls": [len(v) for v in byp.values()]})
    out.table("Open calls", [("id", "Call", "text"), ("subject", "Subject", "text"), ("customer", "Customer", "text"), ("priority", "Priority", "text"), ("created", "Opened", "date"), ("age", "Age (days)", "days")],
              sorted(({"id": r.get("DocNum") or r.get("ServiceCallID"), "subject": r.get("Subject"), "customer": r.get("CustomerCode") or r.get("CardCode"),
                       "priority": r.get("Priority"), "created": r.get("CreationDate"), "age": (ctx.today - parse_date(r.get("CreationDate"))).days} for r in openx),
                     key=lambda r: -r["age"]))


@report("crm.contracts_expiring", "Service contracts expiring", "crm",
        "Service contracts that end within the chosen number of days, so renewals are not missed.",
        params=[Param("days", "Ending within (days)", "int", 90, minimum=7, maximum=730)],
        tags=("contracts", "renewals", "service", "expiry"))
async def contracts_expiring(ctx, out: Out):
    rows = await ctx.rows("ServiceContracts", tag="service contracts")
    limit = ctx.today + timedelta(days=ctx.p["days"])
    soon = []
    for r in rows:
        end = parse_date(r.get("EndDate"))
        if end and ctx.today <= end <= limit and str(r.get("Status", "")).lower() not in ("sc_terminated", "terminated"):
            soon.append({"contract": r.get("ContractID"), "customer": r.get("CustomerCode") or r.get("CardCode"), "name": r.get("CustomerName"),
                         "end": end.isoformat(), "days": (end - ctx.today).days})
    soon.sort(key=lambda r: r["days"])
    out.kpi("Contracts ending", len(soon), "int")
    out.table("Contracts", [("contract", "Contract", "text"), ("customer", "Customer", "text"), ("name", "Name", "text"), ("end", "Ends", "date"), ("days", "Days left", "days")], soon)


@report("operations.production_orders", "Production orders", "operations",
        "Production orders by status, planned versus completed quantity and overdue orders.",
        period="last_90_days", tags=("production", "manufacturing", "work orders", "mrp"))
async def production_orders(ctx, out: Out):
    rows = await ctx.rows("ProductionOrders", tag="production orders")
    mine = [r for r in rows if (d := parse_date(r.get("PostingDate") or r.get("StartDate"))) and ctx.start <= d <= ctx.end]
    st = lambda r: str(r.get("ProductionOrderStatus") or "").replace("bopos", "")
    byst = group(mine, st)
    late = [r for r in mine if st(r) in ("Planned", "Released") and (d := parse_date(r.get("DueDate"))) and d < ctx.today]
    out.kpi("Orders", len(mine), "int")
    out.kpi("Released", len(byst.get("Released", [])), "int")
    out.kpi("Overdue", len(late), "int")
    out.kpi("Planned qty", round(sum(num(r.get("PlannedQuantity")) for r in mine), 2), "num")
    out.kpi("Completed qty", round(sum(num(r.get("CompletedQuantity")) for r in mine), 2), "num")
    out.chart("doughnut", "Orders by status", list(byst), {"Orders": [len(v) for v in byst.values()]})
    out.table("Orders", [("no", "Order", "text"), ("item", "Item", "text"), ("status", "Status", "text"), ("due", "Due", "date"), ("planned", "Planned", "num"), ("done", "Completed", "num"), ("late", "Overdue", "text")],
              [{"no": r.get("DocumentNumber") or r.get("AbsoluteEntry"), "item": r.get("ItemNo"), "status": st(r), "due": r.get("DueDate"),
                "planned": num(r.get("PlannedQuantity")), "done": num(r.get("CompletedQuantity")), "late": "Yes" if r in late else ""} for r in mine])


@report("master.data_quality", "Master data quality", "master",
        "Missing or doubtful master data: partners without email/phone/terms, items without group or price, possible duplicate names.",
        params=[P_TOP], tags=("data quality", "master data", "cleanup", "duplicates", "missing", "audit"))
async def data_quality(ctx, out: Out):
    bps = await ctx.rows("BusinessPartners", select="CardCode,CardName,CardType,EmailAddress,Phone1,PayTermsGrpCode,Valid,Frozen,FederalTaxID", tag="business partners")
    items = await ctx.rows("Items", select="ItemCode,ItemName,ItemsGroupCode,InventoryItem,Valid,Frozen,LastPurchasePrice,SalesItem", tag="items")
    live = [b for b in bps if str(b.get("Frozen")).lower() not in ("tyes", "yes")]
    issues = []
    for b in live:
        miss = [n for f, n in (("EmailAddress", "email"), ("Phone1", "phone"), ("FederalTaxID", "tax id")) if not b.get(f)]
        if b.get("PayTermsGrpCode") in (None, "", -1):
            miss.append("payment terms")
        if miss:
            issues.append({"kind": "Partner", "code": b.get("CardCode"), "name": b.get("CardName"), "problem": "Missing " + ", ".join(miss)})
    for i in items:
        miss = []
        if not i.get("ItemName"):
            miss.append("name")
        if miss:
            issues.append({"kind": "Item", "code": i.get("ItemCode"), "name": i.get("ItemName"), "problem": "Missing " + ", ".join(miss)})
    seen = defaultdict(list)
    for b in bps:
        key = "".join(ch for ch in str(b.get("CardName") or "").lower() if ch.isalnum())
        if key:
            seen[("p", key)].append(b.get("CardCode"))
    for i in items:
        key = "".join(ch for ch in str(i.get("ItemName") or "").lower() if ch.isalnum())
        if key:
            seen[("i", key)].append(i.get("ItemCode"))
    for (k, key), codes in seen.items():
        if len(codes) > 1:
            issues.append({"kind": "Partner" if k == "p" else "Item", "code": ", ".join(map(str, codes[:5])), "name": key, "problem": "Possible duplicate (same name)"})
    out.kpi("Partners checked", len(bps), "int")
    out.kpi("Items checked", len(items), "int")
    out.kpi("Issues found", len(issues), "int")
    bk = group(issues, lambda r: r["problem"].split(" (")[0].split(",")[0])
    out.chart("hbar", "Issues by type", list(bk), {"Issues": [len(v) for v in bk.values()]})
    out.table("Issues", [("kind", "Record", "text"), ("code", "Code", "text"), ("name", "Name", "text"), ("problem", "Problem", "text")], issues)


@report("master.new_partners", "New business partners", "master",
        "Customers and suppliers created in the period.",
        period="last_90_days", tags=("new customers", "new suppliers", "onboarding", "master data"))
async def new_partners(ctx, out: Out):
    bps = await ctx.rows("BusinessPartners", select="CardCode,CardName,CardType,CreateDate,Currency", tag="business partners")
    mine = [b for b in bps if (d := parse_date(b.get("CreateDate"))) and ctx.start <= d <= ctx.end]
    mine.sort(key=lambda b: str(b.get("CreateDate")), reverse=True)
    typ = lambda b: {"cCustomer": "Customer", "cSupplier": "Supplier", "cLid": "Lead"}.get(b.get("CardType"), str(b.get("CardType")))
    out.kpi("New partners", len(mine), "int")
    out.kpi("Customers", sum(1 for b in mine if typ(b) == "Customer"), "int")
    out.kpi("Suppliers", sum(1 for b in mine if typ(b) == "Supplier"), "int")
    out.table("Partners", [("code", "Code", "text"), ("name", "Name", "text"), ("type", "Type", "text"), ("created", "Created", "date")],
              [{"code": b.get("CardCode"), "name": b.get("CardName"), "type": typ(b), "created": b.get("CreateDate")} for b in mine])
