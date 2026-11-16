"""Generic, allow-listed access to every catalogued Service Layer entity."""
import asyncio
from datetime import date

from fastapi import APIRouter, Query, Request

from app.api.deps import get_sap_client
from app.integrations.catalog import CATALOG, groups
from app.integrations.sap_service_layer import SAPServiceLayerError
from app.services import query_service

router = APIRouter(prefix="/api/sap", tags=["Entity explorer"])


@router.get("/entities")
async def list_entities(group: str | None = Query(default=None)):
    """Every entity the API (and later the AI) may read."""
    entities = [
        e.public() for e in CATALOG.values()
        if group is None or e.group == group
    ]

    return {
        "count": len(entities),
        "groups": groups(),
        "entities": entities,
    }


@router.get("/entities/check")
async def check_entities(request: Request, group: str | None = Query(default=None)):
    """Probe each entity with $top=1 so you can see which exist in YOUR SAP version."""
    sap = get_sap_client(request)
    sem = asyncio.Semaphore(5)

    async def probe(e):
        async with sem:
            try:
                await sap.get(e.entity, params={"$top": 1})
                return e, None
            except SAPServiceLayerError as exc:
                return e, str(exc)[:200]

    targets = [e for e in CATALOG.values() if group is None or e.group == group]
    results = await asyncio.gather(*(probe(e) for e in targets))

    available = [e.slug for e, err in results if err is None]
    unavailable = [
        {"slug": e.slug, "entity": e.entity, "error": err}
        for e, err in results if err
    ]

    return {
        "checked": len(results),
        "available_count": len(available),
        "unavailable_count": len(unavailable),
        "available": available,
        "unavailable": unavailable,
    }


@router.get("/records/{slug}")
async def query_records(
    request: Request,
    slug: str,
    top: int = Query(default=20, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    select: str | None = Query(default=None, description="Comma-separated field names"),
    filter: list[str] | None = Query(
        default=None,
        description="Repeatable. Form: 'Field operator value', e.g. 'DocTotal gt 1000'. "
                    "Operators: eq ne gt ge lt le contains startswith",
    ),
    search: str | None = Query(default=None, min_length=1, max_length=100),
    orderby: str | None = Query(default=None, description="e.g. 'DocDate desc'"),
    status: str | None = Query(default=None, pattern="^(open|closed)$"),
    include_cancelled: bool = Query(default=True),
    include_lines: bool = Query(default=False),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
):
    return await query_service.list_records(
        get_sap_client(request), slug,
        top=top, skip=skip, select=select, filters=filter, search=search,
        orderby=orderby, status=status, include_cancelled=include_cancelled,
        include_lines=include_lines, start_date=start_date, end_date=end_date,
    )


@router.get("/records/{slug}/count")
async def count_records(
    request: Request,
    slug: str,
    filter: list[str] | None = Query(default=None),
    search: str | None = Query(default=None, min_length=1, max_length=100),
    status: str | None = Query(default=None, pattern="^(open|closed)$"),
    include_cancelled: bool = Query(default=True),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
):
    return await query_service.count_records(
        get_sap_client(request), slug,
        filters=filter, search=search, status=status,
        include_cancelled=include_cancelled,
        start_date=start_date, end_date=end_date,
    )


@router.get("/records/{slug}/{key}")
async def get_record(
    request: Request,
    slug: str,
    key: str,
    select: str | None = Query(default=None),
):
    """One record by its key (DocEntry for documents, CardCode, ItemCode, ...)."""
    return await query_service.get_record(
        get_sap_client(request), slug, key, select=select
    )
