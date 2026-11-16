"""Receivables / payables ageing and 360-degree views.

Pure aggregation lives in bucket_documents() so it can be unit-tested
without SAP. The async functions only fetch and delegate.
"""
from collections import defaultdict
from datetime import date

from app.integrations import odata
from app.integrations.odata import QueryError
from app.services import query_service

BUCKETS = ("current", "1-30", "31-60", "61-90", "90+")

_OPEN_NOT_CANCELLED = "DocumentStatus eq 'bost_Open' and Cancelled eq 'tNO'"
_AGING_SELECT = (
    "DocEntry,DocNum,DocDate,DocDueDate,CardCode,CardName,"
    "DocTotal,PaidToDate,DocCurrency"
)


def bucket_for(days_overdue: int) -> str:
    if days_overdue <= 0:
        return "current"
    if days_overdue <= 30:
        return "1-30"
    if days_overdue <= 60:
        return "31-60"
    if days_overdue <= 90:
        return "61-90"
    return "90+"


def _to_date(text) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except (ValueError, TypeError):
        return None


def bucket_documents(
    invoices: list[dict],
    credit_memos: list[dict],
    as_of: date,
) -> dict:
    """Age open documents. Credit memos count as negative amounts."""
    partners: dict[str, dict] = defaultdict(
        lambda: {"card_name": None, "total": 0.0, "buckets": {b: 0.0 for b in BUCKETS}, "documents": 0}
    )
    totals = {b: 0.0 for b in BUCKETS}
    grand = 0.0
    skipped = 0

    for sign, docs in ((1, invoices), (-1, credit_memos)):
        for d in docs:
            code = d.get("CardCode")
            due = _to_date(d.get("DocDueDate")) or _to_date(d.get("DocDate"))

            if not code or due is None:
                skipped += 1
                continue

            outstanding = (float(d.get("DocTotal") or 0) - float(d.get("PaidToDate") or 0)) * sign

            if outstanding == 0:
                continue

            bucket = bucket_for((as_of - due).days)

            p = partners[code]
            p["card_name"] = d.get("CardName")
            p["total"] += outstanding
            p["buckets"][bucket] += outstanding
            p["documents"] += 1
            totals[bucket] += outstanding
            grand += outstanding

    rows = sorted(
        ({"card_code": c, **v} for c, v in partners.items()),
        key=lambda r: r["total"],
        reverse=True,
    )

    for r in rows:
        r["total"] = round(r["total"], 2)
        r["buckets"] = {k: round(v, 2) for k, v in r["buckets"].items()}

    return {
        "as_of": as_of.isoformat(),
        "total_outstanding": round(grand, 2),
        "buckets": {k: round(v, 2) for k, v in totals.items()},
        "partners": rows,
        "documents_skipped": skipped,
        "note": "Amounts are in local currency (DocTotal - PaidToDate). "
                "Credit memos are netted as negatives.",
    }


async def _aging(sap, doc_entity, credit_entity, card_code, as_of) -> dict:
    flt = _OPEN_NOT_CANCELLED

    if card_code:
        flt += f" and CardCode eq {odata.quote(card_code)}"

    params = {"$select": _AGING_SELECT, "$filter": flt}

    invoices = await sap.get_all(doc_entity, params=params)
    credits = await sap.get_all(credit_entity, params=params)

    result = bucket_documents(invoices, credits, as_of)
    result["invoices_read"] = len(invoices)
    result["credit_memos_read"] = len(credits)
    return result


async def receivables_aging(sap, as_of: date | None = None, card_code: str | None = None) -> dict:
    return await _aging(sap, "Invoices", "CreditNotes", card_code, as_of or date.today())


async def payables_aging(sap, as_of: date | None = None, card_code: str | None = None) -> dict:
    return await _aging(sap, "PurchaseInvoices", "PurchaseCreditNotes", card_code, as_of or date.today())


# ----------------------------------------------------------------------
# 360 views
# ----------------------------------------------------------------------
async def business_partner_360(sap, card_code: str, recent: int = 5) -> dict:
    profile = await query_service.get_record(
        sap, "business-partners", card_code,
        select="CardCode,CardName,CardType,GroupCode,Phone1,EmailAddress,Currency,"
               "Valid,CurrentAccountBalance,PayTermsGrpCode,CreditLimit",
    )

    card_type = profile.get("CardType")
    is_customer = card_type == "cCustomer"
    is_supplier = card_type == "cSupplier"

    if not (is_customer or is_supplier):
        raise QueryError(
            f"Business partner {card_code!r} is a lead (CardType={card_type}); "
            "360 view supports customers and suppliers."
        )

    docs = "sales-invoices" if is_customer else "purchase-invoices"
    orders = "sales-orders" if is_customer else "purchase-orders"
    flt = [f"CardCode eq {odata.quote(card_code)}"]

    aging = await (receivables_aging if is_customer else payables_aging)(sap, card_code=card_code)
    open_orders = await query_service.count_records(
        sap, orders, filters=flt, status="open", include_cancelled=False
    )
    recent_docs = await query_service.list_records(
        sap, docs, top=recent, filters=flt, orderby="DocDate desc,DocEntry desc"
    )

    return {
        "profile": profile,
        "role": "customer" if is_customer else "supplier",
        ("receivables" if is_customer else "payables"): {
            "total_outstanding": aging["total_outstanding"],
            "buckets": aging["buckets"],
        },
        "open_orders": open_orders["count"],
        "recent_invoices": recent_docs["records"],
    }


async def item_360(sap, item_code: str) -> dict:
    item = await query_service.get_record(
        sap, "items", item_code,
        select="ItemCode,ItemName,ItemsGroupCode,InventoryItem,SalesItem,PurchaseItem,Valid,"
               "QuantityOnStock,QuantityOrderedFromVendors,QuantityOrderedByCustomers,"
               "ItemWarehouseInfoCollection",
    )

    warehouses = []

    for w in item.get("ItemWarehouseInfoCollection", []) or []:
        in_stock = float(w.get("InStock") or 0)
        committed = float(w.get("Committed") or 0)
        ordered = float(w.get("Ordered") or 0)

        warehouses.append({
            "WarehouseCode": w.get("WarehouseCode"),
            "InStock": in_stock,
            "Committed": committed,
            "Ordered": ordered,
            "Available": in_stock + ordered - committed,
            "MinimalStock": w.get("MinimalStock"),
            "MaximalStock": w.get("MaximalStock"),
        })

    on_hand = float(item.get("QuantityOnStock") or 0)
    on_order = float(item.get("QuantityOrderedFromVendors") or 0)
    committed = float(item.get("QuantityOrderedByCustomers") or 0)

    return {
        "item": {k: v for k, v in item.items() if k != "ItemWarehouseInfoCollection"},
        "totals": {
            "on_hand": on_hand,
            "on_order_from_vendors": on_order,
            "committed_to_customers": committed,
            "available": on_hand + on_order - committed,
        },
        "warehouses": warehouses,
    }
