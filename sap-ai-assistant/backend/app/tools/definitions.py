"""Every capability the assistant has, as tools.

Read tools return data from SAP. Proposal tools only record a proposal for a
human to approve; nothing here can create or change a SAP document.
"""
from datetime import date

from app.core import security
from app.integrations.catalog import CATALOG
from app.services import (
    aggregate_service, aging_service, anomaly_service, demand_service, execution_service,
    inventory_service, query_service, report_service, sales_service,
)
from app.services import documents
from app.tools.registry import Tool, ToolContext, ToolError, ToolRegistry

SLUGS = sorted(CATALOG)

_STR = {"type": "string"}


def _date(value: str | None, label: str) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ToolError(f"{label} must be a date like 2026-01-31.") from exc


def _obj(properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


# ----------------------------------------------------------------------
# Read tools
# ----------------------------------------------------------------------
async def list_entities(ctx: ToolContext, group: str | None = None):
    rows = [
        {"slug": e.slug, "group": e.group, "description": e.description,
         "key": e.key_type, "date_field": e.date_field, "searchable": bool(e.search_fields)}
        for e in CATALOG.values() if group is None or e.group == group
    ]
    return {"count": len(rows), "entities": rows}


async def query_records(ctx, entity, filters=None, search=None, status=None, include_cancelled=True,
                        start_date=None, end_date=None, select=None, orderby=None, top=20, include_lines=False):
    return await query_service.list_records(
        ctx.sap, entity, top=min(top, 50), skip=0, select=select, filters=filters, search=search,
        orderby=orderby, status=status, include_cancelled=include_cancelled, include_lines=include_lines,
        start_date=_date(start_date, "start_date"), end_date=_date(end_date, "end_date"),
    )


async def count_records(ctx, entity, filters=None, search=None, status=None, include_cancelled=True,
                        start_date=None, end_date=None):
    return await query_service.count_records(
        ctx.sap, entity, filters=filters, search=search, status=status, include_cancelled=include_cancelled,
        start_date=_date(start_date, "start_date"), end_date=_date(end_date, "end_date"),
    )


async def get_record(ctx, entity, key, select=None):
    return await query_service.get_record(ctx.sap, entity, key, select=select)


async def describe_entity(ctx, entity):
    return await aggregate_service.describe_entity(ctx.sap, entity)


async def aggregate_records(ctx, entity, metric="sum", field=None, group_by=None, bucket=None,
                            use_lines=False, filters=None, search=None, status=None,
                            include_cancelled=True, start_date=None, end_date=None, top=20,
                            order="desc"):
    return await aggregate_service.aggregate(
        ctx.sap, entity, metric=metric, field=field, group_by=group_by, bucket=bucket, use_lines=use_lines,
        filters=filters, search=search, status=status, include_cancelled=include_cancelled,
        start_date=_date(start_date, "start_date"), end_date=_date(end_date, "end_date"),
        top=top, descending=(order != "asc"),
    )


CHART_TYPES = ("bar", "hbar", "line", "area", "pie", "doughnut")
MAX_POINTS, MAX_SERIES = 40, 4


async def create_chart(ctx, chart_type, title, labels, series, unit=None, x_label=None, y_label=None):
    """Validate and normalise a chart; the browser draws it. Values are checked against
    retrieved SAP data by the orchestrator before this runs."""
    if not labels:
        raise ToolError("labels must not be empty.")
    if len(labels) > MAX_POINTS:
        raise ToolError(f"At most {MAX_POINTS} labels; group or take the top N first.")
    if not series or len(series) > MAX_SERIES:
        raise ToolError(f"Provide 1 to {MAX_SERIES} series.")
    for s in series:
        if len(s["values"]) != len(labels):
            raise ToolError(f"Series '{s['name']}' has {len(s['values'])} values but there are {len(labels)} labels.")
    if chart_type in ("pie", "doughnut"):
        if len(series) != 1:
            raise ToolError("Pie/doughnut charts take exactly one series.")
        if any(v < 0 for v in series[0]["values"]):
            raise ToolError("Pie/doughnut charts cannot show negative values; use a bar chart.")
        if len(labels) > 10:
            raise ToolError("A pie needs at most 10 slices; use a bar chart or group the small ones.")
    return {
        "chart": {"type": chart_type, "title": title, "labels": [str(x) for x in labels],
                  "series": [{"name": s["name"], "values": s["values"]} for s in series],
                  "unit": unit, "x_label": x_label, "y_label": y_label},
        "note": "Chart created and shown to the user.",
    }


def _trim_partners(result: dict, top: int) -> dict:
    partners = result.get("partners", [])
    result["partners_total"] = len(partners)
    result["partners"] = partners[:top]
    return result


async def receivables_aging(ctx, as_of=None, card_code=None, top_partners=15):
    res = await aging_service.receivables_aging(ctx.sap, _date(as_of, "as_of"), card_code)
    return _trim_partners(res, top_partners)


async def payables_aging(ctx, as_of=None, card_code=None, top_partners=15):
    res = await aging_service.payables_aging(ctx.sap, _date(as_of, "as_of"), card_code)
    return _trim_partners(res, top_partners)


async def business_partner_360(ctx, card_code):
    return await aging_service.business_partner_360(ctx.sap, card_code)


async def item_360(ctx, item_code):
    return await aging_service.item_360(ctx.sap, item_code)


async def stock_alerts(ctx, mode="below_minimum", warehouse_code=None, limit=25):
    return await inventory_service.stock_alerts(ctx.sap, mode, warehouse_code, limit)


async def sales_summary(ctx, start_date, end_date, group_by="customer", top=10):
    return await sales_service.sales_summary(
        ctx.sap, _date(start_date, "start_date"), _date(end_date, "end_date"), group_by, top
    )


async def list_reports(ctx, query=None, category=None):
    from app.reports.engine import catalog
    items = catalog(category, query)
    return {"total": len(items), "showing": min(len(items), 12),
            "reports": [{"id": r["id"], "title": r["title"], "category": r["category"], "description": r["description"],
                         "options": [p["key"] for p in r["params"]], "dated": bool(r["period"])} for r in items[:12]],
            "note": "Run one with run_report. Dated reports accept period (e.g. this_month, last_quarter, this_year) or start/end."}


async def run_report(ctx, report_id, period=None, start=None, end=None, options=None):
    from app.reports.engine import ReportError
    raw = {"period": period, "start": start, "end": end}
    for item in options or []:
        k, sep, v = str(item).partition("=")
        if sep:
            raw[k.strip()] = v.strip()
    try:
        r = await report_service.execute(ctx.sap, ctx.store, ctx.user, report_id, raw, row_limit=15)
    except ReportError as exc:
        raise ToolError(str(exc)) from exc
    return {
        "report": r["title"], "id": r["id"], "period": r["period"] and r["period"]["label"], "params": r["params"],
        "kpis": [{"label": k["label"], "value": k["value"], "format": k["format"], "change_pct": k["change_pct"]} for k in r["kpis"]],
        "tables": [{"title": t["title"], "columns": [c["label"] for c in t["columns"]], "total_rows": t["row_count"],
                    "rows": [[row.get(c["key"]) for c in t["columns"]] for row in t["rows"][:14]], "total": t.get("total")}
                   for t in r["tables"][:4]],
        # the numbers behind the charts (the picture itself is drawn in the browser), so they can be quoted and re-charted
        "chart_data": [{"title": c["title"], "labels": c["labels"], "series": {s_["name"]: s_["values"] for s_ in c["series"]}}
                       for c in r["charts"][:3] if c["type"] in ("bar", "line", "area") and len(c["labels"]) <= 14 and len(c["series"]) <= 4],
        "notes": r["notes"][:3], "warnings": r["warnings"],
        "charts": r["charts"][:3],             # drawn by the browser; the orchestrator removes them before the model sees the result
        "full_report": "The user can open the full report, with every table and Excel export, in the Reports screen.",
    }


async def forecast_item_demand(ctx, item_code, history_days=None):
    return await demand_service.forecast_item(ctx.sap, item_code, history_days)


async def reorder_recommendations(ctx, lead_time_days=None, cover_days=None, service_level=None,
                                  limit=15, include_non_urgent=False):
    return await demand_service.reorder_recommendations(
        ctx.sap, lead_time_days=lead_time_days, cover_days=cover_days, service_level=service_level,
        only_actionable=not include_non_urgent, limit=limit,
    )


async def detect_price_anomalies(ctx, days=365, item_code=None, z_threshold=3.5):
    return await anomaly_service.purchase_price_anomalies(
        ctx.sap, days=days, item_code=item_code, z_threshold=z_threshold
    )


async def detect_duplicate_supplier_invoices(ctx, days=180):
    return await anomaly_service.duplicate_supplier_invoices(ctx.sap, days=days)


async def detect_unusual_journal_entries(ctx, days=90, z_threshold=4.0):
    return await anomaly_service.unusual_journal_entries(ctx.sap, days=days, z_threshold=z_threshold)


# ----------------------------------------------------------------------
# Proposal tools (record only)
# ----------------------------------------------------------------------
async def _propose(ctx, kind, payload, rationale):
    payload = {k: v for k, v in payload.items() if v is not None}
    try:
        return await execution_service.create_proposal(ctx, kind, payload, rationale)
    except execution_service.ProposalError as exc:
        raise ToolError(str(exc)) from exc


async def proposal_status(ctx, proposal_id=None, search=None, status=None, limit=10):
    """Status of proposals, including the SAP document number once posted (so it can be found in SAP)."""
    from app.services import execution_service as ex
    owner = None if any(security.has_permission(ctx.user["role"], p) for p in security.ALL_APPROVE) else ctx.user["username"]
    if proposal_id:
        rows = await ctx.store.list_proposals(search=proposal_id, created_by=owner, limit=5)
    else:
        rows = await ctx.store.list_proposals(status=status, created_by=owner, search=search, limit=int(limit))
    out = []
    for r in rows:
        sap = ex.sap_block(r) or {}
        out.append({"proposal_id": r["id"], "label": ex.docs.label_of(r["kind"], r["payload"]), "status": r["status"],
                    "created_by": r["created_by"], "approved_or_rejected_by": r["decided_by"],
                    "sap_document_number": sap.get("number"), "sap_doc_entry": sap.get("doc_entry"),
                    "sap_reference": sap.get("text"), "posted_at": r.get("executed_at"),
                    "error": (r.get("sap_result") or {}).get("error"), "decision_note": r["decision_note"]})
    return {"count": len(out), "proposals": out}


async def propose_document(ctx, document_type, rationale, **fields):
    return await _propose(ctx, document_type, fields, rationale)


async def propose_stock_transfer(ctx, from_warehouse, to_warehouse, lines, rationale, comments=None, as_draft=None):
    return await _propose(ctx, "stock_transfer", {"from_warehouse": from_warehouse, "to_warehouse": to_warehouse,
                                                  "lines": lines, "comments": comments, "as_draft": as_draft}, rationale)


async def propose_payment(ctx, direction, rationale, **fields):
    return await _propose(ctx, "incoming_payment" if direction == "incoming" else "outgoing_payment", fields, rationale)


async def propose_journal_entry(ctx, lines, rationale, **fields):
    return await _propose(ctx, "journal_entry", {"lines": lines, **fields}, rationale)


async def propose_master_data(ctx, record_type, rationale, **fields):
    return await _propose(ctx, record_type, fields, rationale)


async def propose_document_action(ctx, action, rationale, **fields):
    return await _propose(ctx, documents.ACTION, {"action": action, **fields}, rationale)


# ----------------------------------------------------------------------
# Schemas
# ----------------------------------------------------------------------
_FILTERS = {
    "type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 120},
    "description": "Conditions like 'DocTotal gt 1000' or 'CardCode eq C20000'. "
                   "Operators: eq ne gt ge lt le contains startswith.",
}
_COMMON_QUERY = {
    "entity": {"type": "string", "maxLength": 64, "description": "Entity slug from the list in your instructions, e.g. sales-orders."},
    "filters": _FILTERS,
    "search": {"type": "string", "maxLength": 100, "description": "Free-text match on code/name fields."},
    "status": {"type": "string", "enum": ["open", "closed"], "description": "Documents only."},
    "include_cancelled": {"type": "boolean"},
    "start_date": {"type": "string", "description": "YYYY-MM-DD, on the entity's date field."},
    "end_date": {"type": "string", "description": "YYYY-MM-DD"},
}
_DOC_LINE = _obj({
    "item_code": {"type": "string", "maxLength": 50},
    "quantity": {"type": "number", "minimum": 0},
    "unit_price": {"type": "number", "minimum": 0},
    "discount_percent": {"type": "number", "minimum": 0, "maximum": 100},
    "warehouse_code": {"type": "string", "maxLength": 8},
    "account_code": _STR, "description": {"type": "string", "maxLength": 100}, "line_total": {"type": "number", "minimum": 0},
    "base_line": {"type": "integer", "minimum": 0},
})
_TRANSFER_LINE = _obj({
    "item_code": {"type": "string", "maxLength": 50},
    "quantity": {"type": "number", "minimum": 0},
}, ["item_code", "quantity"])
_JE_LINE = _obj({
    "account_code": _STR, "debit": {"type": "number", "minimum": 0}, "credit": {"type": "number", "minimum": 0},
    "partner_code": _STR, "description": {"type": "string", "maxLength": 50},
}, ["account_code"])
_RATIONALE = {"type": "string", "minLength": 10, "maxLength": 1000,
              "description": "The user's request or the evidence."}
_DOC_TYPES = list(documents.DOC_TYPES)


def build_registry() -> ToolRegistry:
    r = ToolRegistry()
    A = security.ANALYTICS

    def add(name, description, schema, handler, permission=security.READ, kind="read"):
        r.register(Tool(name, description, schema, handler, permission, kind))

    add("list_entities", "List the SAP entities (slugs) that can be queried, with their key type and date field.",
        _obj({"group": {"type": "string"}}), list_entities)

    add("query_records",
        "List records of any SAP entity with filters. Use for open orders, documents in a period, customers, items, etc. "
        "Returns at most 50 rows; use count_records for totals.",
        _obj({**_COMMON_QUERY,
              "select": {"type": "string", "description": "Comma-separated field names (optional)."},
              "orderby": {"type": "string", "description": "e.g. 'DocDate desc'"},
              "top": {"type": "integer", "minimum": 1, "maximum": 50},
              "include_lines": {"type": "boolean", "description": "Include DocumentLines (documents only)."}},
             ["entity"]), query_records)

    add("count_records", "Count records matching the same filters as query_records. Exact, uses SAP's $count.",
        _obj(_COMMON_QUERY, ["entity"]), count_records)

    add("describe_entity",
        "Show the real field names (with example values) of an entity, read from a live SAP record. "
        "Use it when you are unsure which field to filter, group or sum on.",
        _obj({"entity": _COMMON_QUERY["entity"]}, ["entity"]), describe_entity)

    add("aggregate_records",
        "sum/avg/min/max/count of any numeric field on any entity, optionally grouped by a field (and by "
        "day/month/quarter/year for a date field); same filters as query_records. use_lines=true aggregates document "
        "LINES (Quantity, LineTotal per ItemCode). E.g. purchase-orders: sum DocTotal group_by CardName. "
        "The server does the maths; cite its numbers.",
        _obj({**_COMMON_QUERY,
              "metric": {"type": "string", "enum": list(aggregate_service.METRICS)},
              "field": {"type": "string", "maxLength": 64, "description": "Numeric field, e.g. DocTotal, Quantity, LineTotal."},
              "group_by": {"type": "string", "maxLength": 64, "description": "e.g. CardName, ItemCode, DocDate, Warehouse."},
              "bucket": {"type": "string", "enum": list(aggregate_service.BUCKETS), "description": "When group_by is a date."},
              "use_lines": {"type": "boolean"},
              "top": {"type": "integer", "minimum": 1, "maximum": 50},
              "order": {"type": "string", "enum": ["desc", "asc"]}},
             ["entity", "metric"]), aggregate_records)

    add("list_reports",
        "Find ready-made business reports (sales, purchasing, inventory, finance, CRM, executive). "
        "Use for any 'report', 'dashboard', 'analysis' or KPI request; then run_report.",
        _obj({"query": {"type": "string", "description": "keywords, e.g. 'margin customer'"},
              "category": {"type": "string", "enum": ["executive", "sales", "purchasing", "inventory", "finance", "crm", "operations", "master", "custom"]}}),
        list_reports, A)

    add("run_report",
        "Run a ready-made report by id (see list_reports): KPIs, charts and tables computed from SAP. "
        "Charts are shown to the user automatically.",
        _obj({"report_id": _STR, "period": {"type": "string", "description": "today, last_7_days, last_30_days, this_month, last_month, this_quarter, last_quarter, this_year, last_year, last_12_months"},
              "start": _STR, "end": _STR,
              "options": {"type": "array", "items": {"type": "string"}, "description": "report options as key=value"}},
             ["report_id"]), run_report, A)

    add("create_chart",
        "Show a chart to the user. Call it AFTER retrieving the data, with the exact retrieved figures "
        "(the server rejects values that are not in the data you retrieved). One chart per call.",
        _obj({"chart_type": {"type": "string", "enum": list(CHART_TYPES)},
              "title": {"type": "string", "minLength": 3, "maxLength": 120},
              "labels": {"type": "array", "maxItems": MAX_POINTS, "items": {"type": "string", "maxLength": 60}},
              "series": {"type": "array", "minItems": 1, "maxItems": MAX_SERIES, "items": _obj({
                  "name": {"type": "string", "maxLength": 60},
                  "values": {"type": "array", "maxItems": MAX_POINTS, "items": {"type": "number"}}},
                  ["name", "values"])},
              "unit": {"type": "string", "maxLength": 12, "description": "Currency or unit, e.g. USD, KES, units."},
              "x_label": {"type": "string", "maxLength": 60}, "y_label": {"type": "string", "maxLength": 60}},
             ["chart_type", "title", "labels", "series"]), create_chart, security.READ, "chart")

    add("get_record", "Fetch one record by key (DocEntry for documents, CardCode, ItemCode, WarehouseCode...).",
        _obj({"entity": _COMMON_QUERY["entity"], "key": _STR, "select": _STR}, ["entity", "key"]), get_record)

    add("receivables_aging",
        "Open customer invoices aged by days overdue (current, 1-30, 31-60, 61-90, 90+), per customer. "
        "Use for 'who owes us money / overdue balances'.",
        _obj({"as_of": _STR, "card_code": _STR, "top_partners": {"type": "integer", "minimum": 1, "maximum": 50}}),
        receivables_aging, A)

    add("payables_aging", "Open supplier invoices aged by days overdue, per supplier.",
        _obj({"as_of": _STR, "card_code": _STR, "top_partners": {"type": "integer", "minimum": 1, "maximum": 50}}),
        payables_aging, A)

    add("business_partner_360", "Profile, outstanding balance ageing, open orders and recent invoices of one customer or supplier.",
        _obj({"card_code": _STR}, ["card_code"]), business_partner_360, A)

    add("item_360", "Stock position of one item: on hand, on order, committed, available, per warehouse.",
        _obj({"item_code": _STR}, ["item_code"]), item_360, A)

    add("stock_alerts", "Items out of stock ('zero') or below their minimum stock level ('below_minimum'), per warehouse.",
        _obj({"mode": {"type": "string", "enum": ["zero", "below_minimum"]}, "warehouse_code": _STR,
              "limit": {"type": "integer", "minimum": 1, "maximum": 100}}), stock_alerts, A)

    add("sales_summary", "Net sales in a period grouped by customer, item or month (credit memos subtracted).",
        _obj({"start_date": _STR, "end_date": _STR,
              "group_by": {"type": "string", "enum": list(sales_service.GROUPS)},
              "top": {"type": "integer", "minimum": 1, "maximum": 50}}, ["start_date", "end_date"]),
        sales_summary, A)

    add("forecast_item_demand",
        "Weekly demand forecast for one item, with the method chosen by backtesting and its accuracy (MAE/RMSE/MAPE).",
        _obj({"item_code": _STR, "history_days": {"type": "integer", "minimum": 56, "maximum": 1095}}, ["item_code"]),
        forecast_item_demand, A)

    add("reorder_recommendations",
        "Which items should be reordered and how much, from forecast demand, stock, open purchase orders and lead time. "
        "Most urgent first.",
        _obj({"lead_time_days": {"type": "integer", "minimum": 1, "maximum": 365},
              "cover_days": {"type": "integer", "minimum": 1, "maximum": 365},
              "service_level": {"type": "number", "minimum": 0.5, "maximum": 0.999},
              "limit": {"type": "integer", "minimum": 1, "maximum": 50},
              "include_non_urgent": {"type": "boolean"}}), reorder_recommendations, A)

    add("detect_price_anomalies", "Unusual purchase prices compared with an item's own history (supplier invoices).",
        _obj({"days": {"type": "integer", "minimum": 30, "maximum": 1095}, "item_code": _STR,
              "z_threshold": {"type": "number", "minimum": 2, "maximum": 10}}), detect_price_anomalies, A)

    add("detect_duplicate_supplier_invoices", "Possible duplicate supplier invoices (same reference, or same total close in time).",
        _obj({"days": {"type": "integer", "minimum": 7, "maximum": 730}}), detect_duplicate_supplier_invoices, A)

    add("detect_unusual_journal_entries", "Journal entry lines with an amount far outside the normal range for their account.",
        _obj({"days": {"type": "integer", "minimum": 7, "maximum": 365},
              "z_threshold": {"type": "number", "minimum": 2, "maximum": 10}}), detect_unusual_journal_entries, A)

    P, PR = security.PROPOSE_ANY, "proposal"
    add("proposal_status",
        "Outcome of prepared proposals: pending, rejected, failed (reason) or executed (SAP document number/DocEntry). "
        "Search by proposal id or SAP number.",
        _obj({"proposal_id": _STR, "search": _STR,
              "status": {"type": "string", "enum": ["pending", "approved", "executed", "failed", "rejected"]},
              "limit": {"type": "integer", "minimum": 1, "maximum": 25}}), proposal_status, P)

    add("propose_document",
        "PROPOSE a sales/purchasing/inventory document (quotation, order, delivery, invoice, return, credit memo, "
        "down payment, purchase request, goods receipt/issue) for approval; nothing is created until approved. "
        "copy_from {document_type, doc_num} continues a flow (lines optional = all open lines; line base_line = "
        "LineNum there). service=true: lines use account_code, description, line_total.",
        _obj({"document_type": {"type": "string", "enum": _DOC_TYPES},
              "partner_code": {"type": "string", "description": "CardCode; none for purchase_request/goods receipt/issue."},
              "lines": {"type": "array", "maxItems": 50, "items": _DOC_LINE},
              "copy_from": _obj({"document_type": {"type": "string", "enum": _DOC_TYPES}, "doc_num": {"type": "integer"}},
                                ["document_type", "doc_num"]),
              "doc_date": {"type": "string", "description": "YYYY-MM-DD, default today"},
              "due_date": {"type": "string", "description": "YYYY-MM-DD delivery/due/valid-until"},
              "reference": {"type": "string", "maxLength": 100},
              "currency": {"type": "string", "maxLength": 3}, "service": {"type": "boolean"},
              "as_draft": {"type": "boolean", "description": "SAP draft instead of posting."},
              "comments": {"type": "string", "maxLength": 200}, "rationale": _RATIONALE},
             ["document_type", "rationale"]),
        propose_document, P, PR)

    add("propose_stock_transfer",
        "Prepare an inventory transfer PROPOSAL between two warehouses for human approval. Does NOT move stock.",
        _obj({"from_warehouse": _STR, "to_warehouse": _STR,
              "lines": {"type": "array", "minItems": 1, "maxItems": 50, "items": _TRANSFER_LINE},
              "as_draft": {"type": "boolean"}, "comments": {"type": "string", "maxLength": 200},
              "rationale": _RATIONALE}, ["from_warehouse", "to_warehouse", "lines", "rationale"]),
        propose_stock_transfer, P, PR)

    add("propose_payment",
        "PROPOSE an incoming (customer) or outgoing (supplier) payment, settling invoices by DocNum "
        "(no amount = full open balance).",
        _obj({"direction": {"type": "string", "enum": ["incoming", "outgoing"]}, "partner_code": _STR,
              "account_code": {"type": "string", "description": "Bank/cash G/L account."},
              "method": {"type": "string", "enum": ["bank_transfer", "cash"]},
              "invoices": {"type": "array", "maxItems": 50,
                           "items": _obj({"doc_num": {"type": "integer"}, "amount": {"type": "number", "minimum": 0}}, ["doc_num"])},
              "amount": {"type": "number", "minimum": 0, "description": "Payment on account only."},
              "doc_date": {"type": "string"}, "reference": {"type": "string", "maxLength": 100},
              "comments": {"type": "string", "maxLength": 200}, "rationale": _RATIONALE},
             ["direction", "partner_code", "account_code", "rationale"]),
        propose_payment, P, PR)

    add("propose_journal_entry",
        "PROPOSE a manual journal entry; debits must equal credits.",
        _obj({"lines": {"type": "array", "minItems": 2, "maxItems": 50, "items": _JE_LINE},
              "doc_date": {"type": "string"}, "memo": {"type": "string", "maxLength": 50},
              "reference": {"type": "string", "maxLength": 100}, "rationale": _RATIONALE},
             ["lines", "rationale"]),
        propose_journal_entry, P, PR)

    add("propose_master_data",
        "PROPOSE a new business partner or item master record.",
        _obj({"record_type": {"type": "string", "enum": ["business_partner", "item"]},
              "card_code": _STR, "card_name": _STR, "card_type": {"type": "string", "enum": ["customer", "supplier", "lead"]},
              "group_code": {"type": "integer"}, "currency": {"type": "string", "maxLength": 3}, "phone": _STR,
              "email": _STR, "payment_terms_code": {"type": "integer"}, "federal_tax_id": _STR,
              "item_code": _STR, "item_name": _STR, "item_group_code": {"type": "integer"},
              "inventory_item": {"type": "boolean"}, "sales_item": {"type": "boolean"}, "purchase_item": {"type": "boolean"},
              "default_warehouse": _STR, "rationale": _RATIONALE}, ["record_type", "rationale"]),
        propose_master_data, P, PR)

    add("propose_document_action",
        "PROPOSE closing/cancelling a document (by DocNum) or posting an SAP draft (doc_entry).",
        _obj({"action": {"type": "string", "enum": list(documents.ACTIONS)},
              "document_type": {"type": "string", "enum": [*_DOC_TYPES, "incoming_payment", "outgoing_payment"]},
              "doc_num": {"type": "integer"}, "doc_entry": {"type": "integer", "description": "Draft's DocEntry."},
              "reason": {"type": "string", "maxLength": 200}, "rationale": _RATIONALE}, ["action", "rationale"]),
        propose_document_action, P, PR)

    return r


registry = build_registry()
