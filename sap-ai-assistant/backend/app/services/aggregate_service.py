"""Flexible totals on ANY catalog entity: sum / average / min / max / count, optionally grouped.

This is what lets the assistant answer questions nobody wrote a dedicated tool for
("total purchase orders per supplier this year", "average sales order value by month",
"quantity sold per item"). The maths is done here, in Python, not by the model.
"""
from collections import defaultdict
from datetime import date

from app.core.config import settings
from app.integrations import odata
from app.integrations.odata import QueryError
from app.services import query_service

METRICS = ("sum", "avg", "min", "max", "count")
BUCKETS = ("day", "month", "quarter", "year")
LINE_HEADER_FIELDS = ("DocEntry", "DocNum", "DocDate", "CardCode", "CardName", "DocCurrency")


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def bucket_label(value, bucket: str | None) -> str:
    text = str(value) if value is not None else ""
    if not bucket or not text:
        return text or "(blank)"
    day = text[:10]
    if bucket == "day":
        return day
    if bucket == "month":
        return day[:7]
    if bucket == "year":
        return day[:4]
    try:   # quarter
        return f"{day[:4]}-Q{(int(day[5:7]) - 1) // 3 + 1}"
    except ValueError:
        return day


def flatten_lines(docs: list[dict]) -> list[dict]:
    out = []
    for d in docs:
        head = {k: d.get(k) for k in LINE_HEADER_FIELDS if k in d}
        for ln in d.get("DocumentLines") or []:
            out.append({**head, **{k: v for k, v in ln.items() if not isinstance(v, (dict, list))}})
    return out


def compute(rows: list[dict], *, metric: str, field: str | None, group_by: str | None,
            bucket: str | None, top: int, descending: bool) -> dict:
    groups: dict[str, list] = defaultdict(list)
    skipped = 0

    for r in rows:
        key = "(all)"
        if group_by:
            key = bucket_label(r.get(group_by), bucket) if bucket else str(r.get(group_by) if r.get(group_by) not in (None, "") else "(blank)")
        if metric == "count":
            groups[key].append(1.0)
            continue
        v = _num(r.get(field))
        if v is None:
            skipped += 1
            continue
        groups[key].append(v)

    def reduce(values):
        if metric == "count":
            return float(len(values))
        if not values:
            return 0.0
        return {"sum": sum(values), "avg": sum(values) / len(values),
                "min": min(values), "max": max(values)}[metric]

    items = [{"group": k, "value": round(reduce(v), 4), "rows": len(v)} for k, v in groups.items()]
    if bucket:
        items.sort(key=lambda x: x["group"])                 # time order
        if len(items) > top:
            items = items[-top:]
    else:
        items.sort(key=lambda x: x["value"], reverse=descending)
    shown = items[:top] if not bucket else items

    all_values = [x for v in groups.values() for x in v]
    overall = round(reduce(all_values), 4) if all_values or metric == "count" else None
    return {"groups": shown, "group_count": len(items), "overall": overall, "rows_without_value": skipped}


async def aggregate(sap, entity: str, *, metric: str = "sum", field: str | None = None,
                    group_by: str | None = None, bucket: str | None = None, use_lines: bool = False,
                    filters=None, search=None, status=None, include_cancelled=True,
                    start_date: date | None = None, end_date: date | None = None,
                    top: int = 20, descending: bool = True) -> dict:
    if metric not in METRICS:
        raise QueryError(f"metric must be one of {', '.join(METRICS)}.")
    if metric != "count" and not field:
        raise QueryError("'field' is required unless metric is 'count'.")
    if bucket and bucket not in BUCKETS:
        raise QueryError(f"bucket must be one of {', '.join(BUCKETS)}.")
    if bucket and not group_by:
        raise QueryError("bucket needs group_by to be a date field, e.g. DocDate.")

    ent = query_service.resolve(entity)
    if use_lines and not ent.is_document:
        raise QueryError(f"'{ent.slug}' has no document lines; leave use_lines false.")

    for name in (field, group_by):
        if name:
            odata.ident(name)

    if use_lines:
        select_arg = ",".join(LINE_HEADER_FIELDS)
    else:
        cols = [c for c in (field, group_by) if c]
        select_arg = ",".join(dict.fromkeys(cols)) or None

    cap = settings.AGGREGATE_MAX_RECORDS
    docs = await query_service.fetch_all(
        sap, entity, max_records=cap + 1,
        select=select_arg, include_lines=use_lines, filters=filters, search=search, status=status,
        include_cancelled=include_cancelled, start_date=start_date, end_date=end_date,
    )
    truncated = len(docs) > cap
    docs = docs[:cap]
    rows = flatten_lines(docs) if use_lines else docs

    result = compute(rows, metric=metric, field=field, group_by=group_by, bucket=bucket,
                     top=max(1, min(top, 50)), descending=descending)
    return {
        "entity": ent.slug, "metric": metric, "field": field, "group_by": group_by, "bucket": bucket,
        "use_lines": use_lines, "documents_read": len(docs), "rows_aggregated": len(rows),
        "truncated": truncated,
        "note": (f"Only the first {cap} records were read; totals are partial." if truncated else None),
        **result,
    }


async def describe_entity(sap, entity: str, sample_size: int = 1) -> dict:
    """Field names (and an example value) of an entity, read from a live record."""
    ent = query_service.resolve(entity)
    res = await sap.get(ent.entity, params={"$top": max(1, min(sample_size, 3))})
    rows = res.get("value", [])
    if not rows:
        return {"entity": ent.slug, "fields": [], "note": "The entity exists but has no records to sample."}
    sample = rows[0]
    fields = []
    for k, v in sample.items():
        if k.startswith("odata.") or k.startswith("@odata"):
            continue
        kind = "list" if isinstance(v, list) else "object" if isinstance(v, dict) else type(v).__name__
        fields.append({"name": k, "type": kind,
                       "example": None if isinstance(v, (list, dict)) else (str(v)[:40] if v is not None else None)})
    return {"entity": ent.slug, "sap_entity": ent.entity, "is_document": ent.is_document,
            "date_field": ent.date_field, "fields": fields[:120]}
