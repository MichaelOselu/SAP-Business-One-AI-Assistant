"""Sales totals by customer, item or month (credit memos netted off)."""
from collections import defaultdict
from datetime import date

from app.integrations import odata

GROUPS = ("customer", "item", "month")


def _cancelled(doc) -> bool:
    return str(doc.get("Cancelled", "")).lower() in {"tyes", "yes"}


def summarize_sales(invoices, credit_memos, group_by: str, top: int = 10) -> dict:
    totals: dict[str, dict] = defaultdict(lambda: {"name": None, "net_sales": 0.0, "documents": 0, "quantity": 0.0})
    grand, doc_count = 0.0, 0

    for sign, docs in ((1.0, invoices), (-1.0, credit_memos)):
        for d in docs:
            if _cancelled(d):
                continue
            doc_count += 1

            if group_by == "item":
                for ln in d.get("DocumentLines") or []:
                    code = ln.get("ItemCode")
                    if not code:
                        continue
                    amount = sign * float(ln.get("LineTotal") or 0)
                    row = totals[code]
                    row["name"] = ln.get("ItemDescription")
                    row["net_sales"] += amount
                    row["quantity"] += sign * float(ln.get("Quantity") or 0)
                    row["documents"] += 1
                    grand += amount
                continue

            amount = sign * (float(d.get("DocTotal") or 0) - float(d.get("VatSum") or 0))

            if group_by == "customer":
                key, name = d.get("CardCode"), d.get("CardName")
            else:
                key, name = str(d.get("DocDate") or "")[:7], None

            if not key:
                continue

            row = totals[key]
            row["name"] = name
            row["net_sales"] += amount
            row["documents"] += 1
            grand += amount

    rows = [
        {"key": k, **{**v, "net_sales": round(v["net_sales"], 2), "quantity": round(v["quantity"], 4)}}
        for k, v in totals.items()
    ]

    if group_by == "month":
        rows.sort(key=lambda r: r["key"])
    else:
        rows.sort(key=lambda r: r["net_sales"], reverse=True)
        rows = rows[:top]

    return {
        "group_by": group_by,
        "documents_counted": doc_count,
        "total_net_sales": round(grand, 2),
        "rows": rows,
        "note": "Net of VAT (customer/month) or line totals (item); credit memos subtracted; "
                "amounts are in local currency as stored in SAP.",
    }


async def sales_summary(sap, start: date, end: date, group_by: str = "customer", top: int = 10) -> dict:
    if start > end:
        raise odata.QueryError("start_date cannot be later than end_date.")

    select = (
        "DocEntry,DocDate,Cancelled,DocumentLines" if group_by == "item"
        else "DocEntry,DocDate,CardCode,CardName,DocTotal,VatSum,Cancelled"
    )
    params = {
        "$select": select,
        "$filter": " and ".join([*odata.date_range("DocDate", start, end), "Cancelled eq 'tNO'"]),
    }

    invoices = await sap.get_all("Invoices", params=params)
    credits = await sap.get_all("CreditNotes", params=params)

    result = summarize_sales(invoices, credits, group_by, top)
    result["period"] = {"start": start.isoformat(), "end": end.isoformat()}
    return result
