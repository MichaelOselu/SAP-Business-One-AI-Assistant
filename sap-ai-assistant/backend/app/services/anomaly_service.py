"""Fetch procurement / finance documents and run the anomaly detectors."""
from datetime import date, timedelta

from app.analytics import anomaly
from app.integrations import odata


def price_lines_from_docs(docs: list[dict]) -> list[dict]:
    out = []
    for d in docs:
        if str(d.get("Cancelled", "")).lower() in {"tyes", "yes"}:
            continue
        for ln in d.get("DocumentLines") or []:
            price = ln.get("Price") if ln.get("Price") is not None else ln.get("UnitPrice")
            out.append({
                "item_code": ln.get("ItemCode"),
                "price": price,
                "date": d.get("DocDate"),
                "doc": d.get("DocNum") or d.get("DocEntry"),
                "card_code": d.get("CardCode"),
                "currency": ln.get("Currency") or d.get("DocCurrency"),
            })
    return out


def invoice_refs_from_docs(docs: list[dict]) -> list[dict]:
    return [
        {
            "doc": d.get("DocNum") or d.get("DocEntry"),
            "card_code": d.get("CardCode"),
            "total": d.get("DocTotal"),
            "date": d.get("DocDate"),
            "ref": d.get("NumAtCard"),
        }
        for d in docs
        if str(d.get("Cancelled", "")).lower() not in {"tyes", "yes"}
    ]


def journal_lines_from_entries(entries: list[dict]) -> list[dict]:
    out = []
    for e in entries:
        for ln in e.get("JournalEntryLines") or []:
            debit = float(ln.get("Debit") or 0)
            credit = float(ln.get("Credit") or 0)
            out.append({
                "entry": e.get("JdtNum"),
                "account": ln.get("AccountCode"),
                "amount": max(debit, credit),
                "date": e.get("ReferenceDate"),
                "memo": ln.get("LineMemo") or e.get("Memo"),
            })
    return out


def _window(days: int):
    end = date.today()
    return end - timedelta(days=days), end


async def purchase_price_anomalies(sap, *, days=365, z_threshold=3.5, item_code=None, limit=25) -> dict:
    start, end = _window(days)
    flt = [*odata.date_range("DocDate", start, end), "Cancelled eq 'tNO'"]

    docs = await sap.get_all("PurchaseInvoices", params={
        "$select": "DocEntry,DocNum,DocDate,CardCode,DocCurrency,Cancelled,DocumentLines",
        "$filter": " and ".join(flt),
    })

    lines = price_lines_from_docs(docs)

    # Line-level filtering is done client-side: OData any() is not available on all builds.
    if item_code:
        lines = [l for l in lines if l["item_code"] == item_code]

    found = anomaly.price_outliers(lines, z_threshold=z_threshold)

    return {
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "documents_read": len(docs),
        "lines_analysed": len(lines),
        "anomalies_found": len(found),
        "anomalies": found[:limit],
        "method": f"robust z-score (median/MAD) >= {z_threshold} per item and currency, "
                  "or >25% from median when prices were previously identical",
    }


async def duplicate_supplier_invoices(sap, *, days=180, day_window=14, limit=25) -> dict:
    start, end = _window(days)
    flt = [*odata.date_range("DocDate", start, end), "Cancelled eq 'tNO'"]

    docs = await sap.get_all("PurchaseInvoices", params={
        "$select": "DocEntry,DocNum,DocDate,CardCode,DocTotal,NumAtCard,Cancelled",
        "$filter": " and ".join(flt),
    })

    found = anomaly.duplicate_invoices(invoice_refs_from_docs(docs), day_window=day_window)

    return {
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "documents_read": len(docs),
        "possible_duplicates": len(found),
        "results": found[:limit],
    }


async def unusual_journal_entries(sap, *, days=90, z_threshold=4.0, limit=25) -> dict:
    start, end = _window(days)

    entries = await sap.get_all("JournalEntries", params={
        "$select": "JdtNum,ReferenceDate,Memo,JournalEntryLines",
        "$filter": " and ".join(odata.date_range("ReferenceDate", start, end)),
    })

    found = anomaly.unusual_journal_lines(
        journal_lines_from_entries(entries), z_threshold=z_threshold
    )

    return {
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "entries_read": len(entries),
        "anomalies_found": len(found),
        "anomalies": found[:limit],
    }
