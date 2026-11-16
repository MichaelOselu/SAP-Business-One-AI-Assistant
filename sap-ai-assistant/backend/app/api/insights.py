"""'What MIKE noticed': the findings report."""
import csv
import io
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from app.api.auth import get_store, require
from app.core import security
from app.core.config import settings
from app.services import insights

router = APIRouter(prefix="/api/insights", tags=["Insights"])


@router.get("")
async def list_insights(request: Request, days: int = 30, unseen: bool = False, kind: str | None = Query(default=None, max_length=30),
                        severity: str | None = Query(default=None, pattern="^(critical|warning|info)$"),
                        include_dismissed: bool = False, user: dict = Depends(require(security.ANALYTICS))):
    store = get_store(request)
    days = max(1, min(days, 365))
    company = settings.SAP_COMPANY_DB or ""
    state = getattr(request.app, "state", None) if hasattr(request, "app") else None
    if state is not None and getattr(state, "sap_client", None) is not None and await insights.needs_scan(store):
        insights.start_scan(state)         # out of date or another database: refresh in the background
    rows = await store.list_insights(limit=300, days=days, unseen_only=unseen, kind=kind, severity=severity,
                                     include_dismissed=include_dismissed, company=company)
    everything = rows if not (kind or severity) else await store.list_insights(limit=300, days=days, unseen_only=unseen, company=company)
    last = await store.kv_get("insights_last_result")
    return {"insights": rows, "unseen": sum(1 for r in rows if not r["seen"]), "last_scan": await store.kv_get("insights_last_scan"),
            "summary": insights.summarise(everything, days), "categories": insights.CATEGORIES,
            "last_result": json.loads(last) if last else None, "total_checks": len(insights.RULES),
            "scanning": insights.scanning(), "company": company or None}


@router.post("/seen", status_code=204)
async def seen(request: Request, user: dict = Depends(require(security.ANALYTICS))):
    await get_store(request).mark_insights_seen()


@router.post("/{insight_id}/dismiss")
async def dismiss(insight_id: int, request: Request, undo: bool = False, user: dict = Depends(require(security.ANALYTICS))):
    if not await get_store(request).dismiss_insight(insight_id, not undo):
        raise HTTPException(404, "Finding not found.")
    return {"ok": True}


@router.post("/scan")
async def scan_now(request: Request, user: dict = Depends(require(security.USERS_MANAGE))):
    """Run the scan now (administrators)."""
    return await insights.scan(request.app.state)


@router.get("/report.csv")
async def report_csv(request: Request, days: int = 30, user: dict = Depends(require(security.ANALYTICS))):
    rows = await get_store(request).list_insights(limit=1000, days=max(1, min(days, 365)), company=settings.SAP_COMPANY_DB or "")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date", "Area", "Severity", "Finding", "Detail", "Amount involved", "What to do", "Report"])
    for r in rows:
        w.writerow([r["ts"][:10], r["kind"], r["severity"], r["title"], r.get("detail") or "", r.get("impact") if r.get("impact") is not None else "", r.get("action") or "", r.get("report_id") or ""])
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="what-mike-noticed.csv"'})
