"""Build-your-own reports: a pivot over any entity and a document register."""

from app.reports.engine import Out, Param, ReportError, auto_table, report
from app.services import aggregate_service, documents
from app.integrations.odata import QueryError


@report("custom.pivot", "Custom pivot", "custom",
        "Sum, average, count, min or max of any field on any SAP entity, grouped by any field or by month/quarter/year. The self-service builder.",
        params=[Param("entity", "Entity (e.g. sales-invoices, purchase-orders, items)", "text", "sales-invoices", required=True),
                Param("metric", "Measure", "choice", "sum", (("sum", "Sum"), ("avg", "Average"), ("count", "Count"), ("min", "Minimum"), ("max", "Maximum"))),
                Param("field", "Field to measure (e.g. DocTotal)", "text", "DocTotal"),
                Param("group_by", "Group by field (e.g. CardName, DocDate)", "text", "CardName"),
                Param("bucket", "Date grouping", "choice", "", (("", "None"), ("day", "Day"), ("month", "Month"), ("quarter", "Quarter"), ("year", "Year"))),
                Param("lines", "Use document lines", "bool", False),
                Param("top", "Groups to show", "int", 25, minimum=1, maximum=50)],
        period="this_year", tags=("pivot", "custom", "builder", "any", "ad hoc", "self-service", "group by"))
async def pivot(ctx, out: Out):
    p = ctx.p
    try:
        r = await aggregate_service.aggregate(
            ctx.sap, p["entity"], metric=p["metric"], field=p["field"] if p["metric"] != "count" else None,
            group_by=p["group_by"] or None, bucket=p["bucket"] or None, use_lines=bool(p["lines"]),
            start_date=ctx.start, end_date=ctx.end, top=p["top"], include_cancelled=False)
    except QueryError as exc:
        raise ReportError(str(exc)) from exc
    ctx.sources.add(r["entity"])
    ctx.rows_read += r["documents_read"]
    if r.get("note"):
        ctx.warnings.append(r["note"])
    out.kpi("Records read", r["documents_read"], "int")
    for k in ("total", "overall", "value"):
        if isinstance(r.get(k), (int, float)):
            out.kpi("Overall " + p["metric"], r[k], "num")
            break
    groups = r.get("groups") or r.get("results") or []
    if groups:
        auto_table(out, "Result", groups)
        keys = list(groups[0])
        lab = next((k for k in keys if isinstance(groups[0][k], str)), keys[0])
        val = next((k for k in keys if k != lab and isinstance(groups[0][k], (int, float))), None)
        if val:
            out.chart("bar" if p["bucket"] else "hbar", f"{p['metric']} of {p['field'] or 'records'}", [g.get(lab) for g in groups], {val: [g.get(val) or 0 for g in groups]})
    else:
        auto_table(out, "Result", [])
    out.note("Built on the generic aggregator. Cancelled documents are excluded; amounts are in document currency.")


DOC_CHOICES = tuple((k, t.label) for k, t in documents.DOC_TYPES.items() if t.kind == "marketing")


@report("custom.document_register", "Document register", "custom",
        "A list of any document type in the period with status, partner and total, for audit or export to Excel.",
        params=[Param("document_type", "Document type", "choice", "sales_invoice", DOC_CHOICES),
                Param("status", "Status", "choice", "", (("", "All"), ("open", "Open"), ("closed", "Closed"))),
                Param("partner", "Business partner code", "text", lookup="customer"),
                Param("item", "Only documents containing item", "text", lookup="item"),
                Param("min_total", "Minimum total", "int", None, minimum=0, maximum=10**12)],
        period="this_month", tags=("register", "list", "documents", "audit", "export", "all documents"))
async def document_register(ctx, out: Out):
    dt = documents.DOC_TYPES[ctx.p["document_type"]]
    flt = [f"CardCode eq '{ctx.p['partner'].replace(chr(39), chr(39) * 2)}'"] if ctx.p["partner"] else None
    item = ctx.p["item"]
    docs = await ctx.docs(dt.entity, start=ctx.start, end=ctx.end, status=ctx.p["status"] or None, filters=flt, lines=bool(item), tag=dt.label)
    rows = []
    for d in docs:
        tot = float(d.get("DocTotal") or 0)
        lines = [ln for ln in d.get("DocumentLines") or [] if ln.get("ItemCode") == item] if item else []
        if item and not lines:
            continue
        if ctx.p["partner"] and d.get("CardCode") != ctx.p["partner"]:
            continue
        if ctx.p["min_total"] and tot < ctx.p["min_total"]:
            continue
        row = {"doc": d.get("DocNum"), "date": d.get("DocDate"), "partner": d.get("CardName") or d.get("CardCode"), "code": d.get("CardCode"),
               "total": round(tot, 2), "currency": d.get("DocCurrency"), "status": "Open" if d.get("DocumentStatus") == "bost_Open" else "Closed",
               "reference": d.get("NumAtCard")}
        if item:
            row["qty"] = round(sum(float(ln.get("Quantity") or 0) for ln in lines), 4)
            row["line_total"] = round(sum(float(ln.get("LineTotal") or 0) for ln in lines), 2)
        rows.append(row)
    rows.sort(key=lambda r: str(r["date"]), reverse=True)
    out.kpi("Documents", len(rows), "int")
    out.kpi("Total (mixed currencies not converted)", round(sum(r["total"] for r in rows), 2), "num")
    cols = [("doc", "No.", "text"), ("date", "Date", "date"), ("partner", "Partner", "text"), ("code", "Code", "text"), ("total", "Total", "num"),
            ("currency", "Currency", "text"), ("status", "Status", "text"), ("reference", "Reference", "text")]
    if item:
        cols[5:5] = [("qty", f"Qty of {item}", "num"), ("line_total", f"{item} line total", "num")]
    out.table(dt.label, cols, rows)
