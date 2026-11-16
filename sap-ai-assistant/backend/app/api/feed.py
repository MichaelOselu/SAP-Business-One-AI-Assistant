"""Read-only data feed for Power BI, Excel and other tools: a report as CSV or JSON, fetched with an access token.

A token is like a password for business data: it is shown once, stored only as a hash, can be revoked, and gives read-only access to reports.
"""
import hashlib
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from app.api.auth import get_store, require
from app.core.config import settings
from app.core.ratelimit import RateLimiter
from app.reports import export
from app.reports.engine import ReportError
from app.services import report_service

router = APIRouter(prefix="/api/feed", tags=["Data feed"])
ADMIN = "users:manage"
_limiter = RateLimiter(settings.FEED_RATE_LIMIT_PER_MIN, 60)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class TokenIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)


@router.post("/tokens", status_code=201)
async def create_token(body: TokenIn, request: Request, user: dict = Depends(require(ADMIN))):
    token = "mkf_" + secrets.token_urlsafe(32)
    store = get_store(request)
    tid = await store.create_feed_token(body.name.strip(), _hash(token), user["username"])
    await store.audit(user["username"], "feed_token_create", tid, {"name": body.name})
    return {"id": tid, "name": body.name.strip(), "token": token, "note": "Copy this token now. It cannot be shown again."}


@router.get("/tokens")
async def list_tokens(request: Request, user: dict = Depends(require(ADMIN))):
    return {"tokens": await get_store(request).list_feed_tokens()}


@router.delete("/tokens/{tid}", status_code=204)
async def revoke_token(tid: str, request: Request, user: dict = Depends(require(ADMIN))):
    await get_store(request).revoke_feed_token(tid)
    await get_store(request).audit(user["username"], "feed_token_revoke", tid)


@router.get("/{report_id}")
async def feed(report_id: str, request: Request, format: str = "csv", table: int = 0):
    """Authenticate with ?token=... or the X-Feed-Token header. All other query parameters are the report's own (period, start, end...)."""
    token = request.headers.get("x-feed-token") or request.query_params.get("token") or ""
    row = await get_store(request).find_feed_token(_hash(token)) if token else None
    if row is None:
        raise HTTPException(401, "A valid data-feed token is required (X-Feed-Token header or ?token=).")
    wait = _limiter.check(row["id"])
    if wait:
        raise HTTPException(429, f"Too many requests. Wait {int(wait) + 1} seconds.", headers={"Retry-After": str(int(wait) + 1)})
    if format not in ("csv", "json"):
        raise HTTPException(400, "format must be csv or json.")
    raw = {k: v for k, v in request.query_params.items() if k not in {"token", "format", "table"}}
    try:
        result = await report_service.execute(request.app.state.sap_client, get_store(request), {"username": f"feed:{row['name']}", "role": "system"}, report_id, raw, row_limit=None)
    except ReportError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    if not result["tables"]:
        raise HTTPException(400, "This report has no table to export.")
    if not 0 <= table < len(result["tables"]):
        raise HTTPException(400, f"table must be between 0 and {len(result['tables']) - 1}.")
    headers = {"Cache-Control": "no-store"}
    if format == "csv":
        return Response(export.to_csv(result, table), media_type="text/csv; charset=utf-8", headers=headers)
    t = result["tables"][table]
    return JSONResponse({"report": result["id"], "title": t["title"], "generated_at": result["generated_at"], "columns": t["columns"], "rows": t["rows"]}, headers=headers)
