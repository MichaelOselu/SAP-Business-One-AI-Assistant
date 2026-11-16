"""Reports: catalog, run, export. Everything here is read-only against SAP."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from app.api.auth import get_store, require
from app.core import security
from app.core.config import settings
from app.core.ratelimit import RateLimiter
from app.reports import export
from app.reports.engine import CATEGORIES, PERIOD_PARAMS, ReportError, catalog
from app.services import report_service

router = APIRouter(prefix="/api/reports", tags=["Reports"])
_limiter = RateLimiter(settings.REPORT_RATE_LIMIT_PER_MIN, 60)
_RESERVED = {"format", "table", "refresh"}


def _raw(request: Request) -> dict:
    return {k: v for k, v in request.query_params.items() if k not in _RESERVED}


async def _run(request: Request, user: dict, report_id: str, *, row_limit=-1) -> dict:
    wait = _limiter.check(user["username"])
    if wait:
        raise HTTPException(429, f"Too many reports in a minute. Please wait {int(wait) + 1} seconds.", headers={"Retry-After": str(int(wait) + 1)})
    try:
        return await report_service.execute(request.app.state.sap_client, get_store(request), user, report_id, _raw(request), row_limit=row_limit,
                                          refresh=request.query_params.get("refresh") in ("1", "true"))
    except ReportError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@router.get("/_source")
async def data_source(check: bool = False, user: dict = Depends(require("users:manage"))):
    """Which data source reports use, and (check=true) a read-only self-test of the SQL Server connection and mapped columns."""
    from app.reports import sqlsource
    src = sqlsource.get_source()
    info = {"setting": settings.REPORT_SOURCE, "sql_configured": src is not None, "server": settings.SQL_SERVER or None,
            "database": (settings.SQL_DATABASE or settings.SAP_COMPANY_DB) or None, "active": "sql" if src else "service_layer"}
    if check and src is not None:
        info["check"] = await src.selftest()
    return info


@router.get("/_columns")
async def table_columns(table: str, user: dict = Depends(require("users:manage"))):
    """Names of the columns of one SAP table (no data). Lets you check a report's mapping against your own database."""
    from app.reports import sqlsource
    src = sqlsource.get_source()
    if src is None:
        raise HTTPException(400, "SQL Server is not configured.")
    try:
        cols = await src.table_columns(table)
    except (sqlsource.Unsupported, sqlsource.SqlUnavailable) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"table": table.upper(), "columns": cols}


@router.get("")
async def list_reports(category: str | None = None, q: str | None = None, user: dict = Depends(require(security.ANALYTICS))):
    items = catalog(category, q)
    return {"categories": [{"id": k, "label": v, "count": sum(1 for r in catalog() if r["category"] == k)} for k, v in CATEGORIES.items()],
            "period_params": PERIOD_PARAMS, "count": len(items), "reports": items}


@router.get("/{report_id}")
async def run_report(report_id: str, request: Request, user: dict = Depends(require(security.ANALYTICS))):
    """Run a report. Query string: period, start, end plus the report's own parameters."""
    return await _run(request, user, report_id)


@router.get("/{report_id}/export")
async def export_report(report_id: str, request: Request, format: str = "xlsx", table: int = 0,
                        user: dict = Depends(require(security.ANALYTICS))):
    """Download a report as .xlsx (all tables) or .csv (one table). Exports contain every row, not just the first page."""
    if format not in ("xlsx", "csv"):
        raise HTTPException(400, "format must be xlsx or csv.")
    result = await _run(request, user, report_id, row_limit=None)
    if format == "xlsx":
        return Response(export.to_xlsx(result), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{export.filename(result, "xlsx")}"'})
    if not result["tables"]:
        raise HTTPException(400, "This report has no table to export.")
    if not 0 <= table < len(result["tables"]):
        raise HTTPException(400, f"table must be between 0 and {len(result['tables']) - 1}.")
    return Response(export.to_csv(result, table), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{export.filename(result, "csv", table)}"'})
