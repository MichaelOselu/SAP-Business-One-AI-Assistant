"""Generic, validated read access to any entity in the catalog.

Both the HTTP routes and (later) the LLM tools call these functions, so
there is exactly one place where queries are built and checked.
"""
from datetime import date

from app.core.config import settings
from app.integrations import odata
from app.integrations.catalog import Entity, get_entity
from app.integrations.odata import QueryError


class UnknownEntity(QueryError):
    pass


def resolve(slug: str) -> Entity:
    entity = get_entity(slug)

    if entity is None:
        import difflib

        from app.integrations.catalog import CATALOG
        close = difflib.get_close_matches(str(slug).lower(), list(CATALOG), n=4, cutoff=0.5)
        hint = f" Did you mean: {', '.join(close)}?" if close else " Call list_entities to see the valid slugs."
        raise UnknownEntity(f"Unknown entity {slug!r}.{hint}")

    return entity


def build_filter(
    entity: Entity,
    *,
    filters: list[str] | None = None,
    search: str | None = None,
    status: str | None = None,
    include_cancelled: bool = True,
    start_date: date | None = None,
    end_date: date | None = None,
) -> str | None:
    v2 = settings.sap_is_v2
    parts: list[str] = []

    for text in filters or []:
        parts.append(odata.parse_condition(text, v2=v2))

    if search:
        if not entity.search_fields:
            raise QueryError(f"'{entity.slug}' does not support free-text search.")

        ors = [odata.condition(f, "contains", search, v2=v2) for f in entity.search_fields]
        parts.append("(" + " or ".join(ors) + ")")

    if (status in {"open", "closed"} or not include_cancelled) and not entity.is_document:
        raise QueryError(
            f"'{entity.slug}' is not a document: status/include_cancelled do not apply."
        )

    if status in {"open", "closed"}:
        parts.append(
            "DocumentStatus eq " + ("'bost_Open'" if status == "open" else "'bost_Close'")
        )

    if not include_cancelled:
        parts.append("Cancelled eq 'tNO'")

    if start_date or end_date:
        if not entity.date_field:
            raise QueryError(
                f"'{entity.slug}' has no date field; use the 'filter' parameter instead."
            )

        if start_date and end_date and start_date > end_date:
            raise QueryError("start_date cannot be later than end_date.")

        parts.extend(odata.date_range(entity.date_field, start_date, end_date))

    return " and ".join(parts) if parts else None


def build_params(
    entity: Entity,
    *,
    select: str | None = None,
    include_lines: bool = False,
    orderby: str | None = None,
    **filter_args,
) -> dict:
    params: dict = {}

    chosen = odata.select_clause(select) or entity.default_select

    if chosen:
        if include_lines and entity.is_document and "DocumentLines" not in chosen:
            chosen += ",DocumentLines"
        params["$select"] = chosen

    flt = build_filter(entity, **filter_args)
    if flt:
        params["$filter"] = flt

    order = odata.orderby_clause(orderby)
    if order:
        params["$orderby"] = order

    return params


async def list_records(
    sap,
    slug: str,
    *,
    top: int = 20,
    skip: int = 0,
    **kwargs,
) -> dict:
    entity = resolve(slug)
    params = build_params(entity, **kwargs)
    params["$top"] = top
    params["$skip"] = skip

    result = await sap.get(entity.entity, params=params)
    rows = result.get("value", [])
    has_more = len(rows) == top

    return {
        "entity": entity.slug,
        "count": len(rows),
        "top": top,
        "skip": skip,
        "has_more": has_more,
        "next_skip": skip + top if has_more else None,
        "filter": params.get("$filter"),
        "records": rows,
    }


async def fetch_all(sap, slug: str, *, max_records: int | None = None, **kwargs) -> list[dict]:
    """Every matching row (follows nextLink), capped by SAP_MAX_RECORDS."""
    entity = resolve(slug)
    params = build_params(entity, **kwargs)
    return await sap.get_all(entity.entity, params=params, max_records=max_records)


async def count_records(sap, slug: str, **kwargs) -> dict:
    entity = resolve(slug)
    flt = build_filter(entity, **kwargs)
    total = await sap.count(entity.entity, filter=flt)

    return {"entity": entity.slug, "count": total, "filter": flt}


async def get_record(sap, slug: str, key: str, *, select: str | None = None) -> dict:
    entity = resolve(slug)
    path = f"{entity.entity}({odata.key_literal(key, entity.key_type)})"
    params = {}

    chosen = odata.select_clause(select)
    if chosen:
        params["$select"] = chosen

    return await sap.get(path, params=params or None)
