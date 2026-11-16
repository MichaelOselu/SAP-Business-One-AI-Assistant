"""Company info, ageing and 360-degree views: the building blocks of AI tools."""
from datetime import date

from fastapi import APIRouter, Query, Request

from app.api.deps import get_sap_client
from app.services import aging_service, query_service

router = APIRouter(prefix="/api/sap", tags=["Analytics"])


@router.get("/company")
async def company_info(request: Request):
    info = await get_sap_client(request).get_company_info()

    return {
        "company_name": info.get("CompanyName"),
        "local_currency": info.get("LocalCurrency") or info.get("MainCurrency"),
        "system_currency": info.get("SystemCurrency"),
        "version": info.get("Version"),
        "raw_keys": sorted(info.keys()),
    }


@router.get("/receivables/aging")
async def receivables_aging(
    request: Request,
    as_of: date | None = Query(default=None, description="Defaults to today"),
    card_code: str | None = Query(default=None, max_length=50),
):
    """Open A/R invoices bucketed by days overdue (current, 1-30, 31-60, 61-90, 90+)."""
    return await aging_service.receivables_aging(
        get_sap_client(request), as_of=as_of, card_code=card_code
    )


@router.get("/payables/aging")
async def payables_aging(
    request: Request,
    as_of: date | None = Query(default=None),
    card_code: str | None = Query(default=None, max_length=50),
):
    """Open A/P invoices bucketed by days overdue."""
    return await aging_service.payables_aging(
        get_sap_client(request), as_of=as_of, card_code=card_code
    )


@router.get("/business-partners/{card_code}")
async def business_partner_detail(request: Request, card_code: str):
    return await query_service.get_record(
        get_sap_client(request), "business-partners", card_code
    )


@router.get("/business-partners/{card_code}/360")
async def business_partner_360(
    request: Request,
    card_code: str,
    recent: int = Query(default=5, ge=1, le=25),
):
    """Profile, outstanding balance ageing, open orders and recent invoices."""
    return await aging_service.business_partner_360(
        get_sap_client(request), card_code, recent=recent
    )


@router.get("/items/{item_code}")
async def item_detail(request: Request, item_code: str):
    return await query_service.get_record(get_sap_client(request), "items", item_code)


@router.get("/items/{item_code}/360")
async def item_360(request: Request, item_code: str):
    """Stock position per warehouse and in total (on hand, on order, committed, available)."""
    return await aging_service.item_360(get_sap_client(request), item_code)
