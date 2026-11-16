"""Chat, proposals, direct analytics and audit endpoints."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.auth import current_user, get_store, require
from app.core import security
from app.core.config import settings
from app.core.ratelimit import RateLimiter
from app.llm.base import LLMError
from app.services import anomaly_service, dashboard_service, demand_service, execution_service
from app.tools.definitions import registry
from app.tools.registry import ToolContext

router = APIRouter(prefix="/api/ai", tags=["AI assistant"])
_chat_limiter = RateLimiter(settings.CHAT_RATE_LIMIT_PER_MIN, 60)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=64)
    voice: bool = False        # live spoken conversation: answer the way a person would say it


class Rename(BaseModel):
    title: str = Field(min_length=1, max_length=80)


class IdList(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=50)


class Decision(BaseModel):
    note: str | None = Field(default=None, max_length=500)


def _ctx(request: Request, user: dict) -> ToolContext:
    return ToolContext(sap=request.app.state.sap_client, store=get_store(request), user=user)


@router.get("/status")
async def status(request: Request, check_sap: bool = False, user: dict = Depends(current_user)):
    sap = await dashboard_service.sap_health(request.app.state.sap_client) if check_sap else None
    return {
        "assistant": settings.ASSISTANT_NAME,
        "sap": sap,
        "llm_configured": request.app.state.orchestrator is not None,
        "llm_provider": settings.LLM_PROVIDER,
        "llm_model": settings.active_llm_model,
        "llm_fallback": settings.llm_has_fallback,
        "execution_mode": settings.EXECUTION_MODE,
        "self_approval_allowed": settings.ALLOW_SELF_APPROVAL,
        "direct_posting": settings.ALLOW_DIRECT_POSTING,
        "llm_error": request.app.state.llm_error,
    }


@router.get("/tools")
async def tools(user: dict = Depends(current_user)):
    return {"tools": [
        {"name": t.name, "description": t.description, "kind": t.kind, "permission": t.permission}
        for t in registry.allowed(user["role"])
    ]}


# ----------------------------------------------------------------------
# Chat
# ----------------------------------------------------------------------
@router.post("/chat")
async def chat(body: ChatRequest, request: Request, user: dict = Depends(require(security.READ))):
    orchestrator = request.app.state.orchestrator

    wait = _chat_limiter.check(user["username"])
    if wait:
        raise HTTPException(429, f"Too many questions in a minute. Please wait {int(wait) + 1} seconds.",
                            headers={"Retry-After": str(int(wait) + 1)})

    if orchestrator is None:
        raise HTTPException(503, request.app.state.llm_error or "No LLM is configured. Set GEMINI_API_KEY (or LLM_API_KEY) in .env.")

    try:
        result = await orchestrator.chat(_ctx(request, user), body.message, body.conversation_id, voice=body.voice)
    except LookupError:
        raise HTTPException(404, "Conversation not found.")
    except LLMError as exc:
        raise HTTPException(502, str(exc))

    return result.as_dict()


@router.get("/conversations")
async def conversations(request: Request, user: dict = Depends(current_user)):
    return {"conversations": await get_store(request).list_conversations(user["username"])}


@router.get("/conversations/{conversation_id}/messages")
async def messages(conversation_id: str, request: Request, user: dict = Depends(current_user)):
    store = get_store(request)
    conv = await store.get_conversation(conversation_id)

    if conv is None or conv["username"] != user["username"]:
        raise HTTPException(404, "Conversation not found.")

    return {"conversation": conv, "messages": await store.get_messages(conversation_id)}


async def _own_conversation(request: Request, cid: str, user: dict):
    store = get_store(request)
    conv = await store.get_conversation(cid)
    if conv is None or conv["username"] != user["username"]:
        raise HTTPException(404, "Conversation not found.")
    return store


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: str, request: Request, user: dict = Depends(current_user)):
    store = await _own_conversation(request, conversation_id, user)
    await store.delete_conversation(conversation_id)
    await store.audit(user["username"], "conversation_deleted", conversation_id)


@router.patch("/conversations/{conversation_id}")
async def rename_conversation(conversation_id: str, body: Rename, request: Request, user: dict = Depends(current_user)):
    store = await _own_conversation(request, conversation_id, user)
    await store.rename_conversation(conversation_id, body.title.strip())
    return {"id": conversation_id, "title": body.title.strip()}


@router.get("/dashboard")
async def dashboard(request: Request, refresh: bool = Query(default=False),
                    user: dict = Depends(require(security.ANALYTICS))):
    """Live KPIs and charts read directly from SAP (no AI involved)."""
    return await dashboard_service.cached_dashboard(request.app.state.sap_client, force=refresh)


# ----------------------------------------------------------------------
# Proposals (human approval)
# ----------------------------------------------------------------------
def _can_see_all(user: dict) -> bool:
    return any(security.has_permission(user["role"], p) for p in security.ALL_APPROVE)


_STATUS = "^(pending|approved|executed|failed|rejected)$"


@router.get("/proposals")
async def list_proposals(request: Request, status: str | None = Query(default=None, pattern=_STATUS),
                         user: dict = Depends(current_user),
                         search: str | None = Query(default=None, max_length=80),
                         conversation_id: str | None = Query(default=None, max_length=64),
                         limit: int = Query(default=200, ge=1, le=500), offset: int = Query(default=0, ge=0)):
    store = get_store(request)
    owner = None if _can_see_all(user) else user["username"]
    rows = await store.list_proposals(status=status, created_by=owner, limit=limit, offset=offset,
                                      search=search, conversation_id=conversation_id)
    return {"count": len(rows), "pending": await store.count_proposals("pending", owner),
            "proposals": [execution_service.decorate(r, user) for r in rows]}


@router.post("/proposals/by-ids")
async def proposals_by_ids(body: IdList, request: Request, user: dict = Depends(current_user)):
    """The proposals a chat reply created (always shown, whatever filter the panel has)."""
    rows = await get_store(request).list_proposals(
        ids=body.ids[:50], created_by=None if _can_see_all(user) else user["username"], limit=50)
    return {"proposals": [execution_service.decorate(r, user) for r in rows]}


def _posted_rows(rows):
    for r in rows:
        sap = execution_service.sap_block(r) or {}
        yield {"proposal": r["id"], "type": r["sap_object"], "mode": (r.get("sap_result") or {}).get("mode"),
               "sap_number": sap.get("number"), "doc_entry": r["sap_doc_entry"], "posted_at": r["executed_at"],
               "requested_by": r["created_by"], "approved_by": r["decided_by"], "total": sap.get("total"),
               "verified_in_sap": sap.get("verified"), "reference": r["sap_ref"]}


@router.get("/posted", tags=["Posting"])
async def posted_documents(request: Request, search: str | None = Query(default=None, max_length=80),
                           limit: int = Query(default=200, ge=1, le=1000), user: dict = Depends(current_user)):
    """Every document MIKE has created in SAP, with the numbers to look it up there."""
    owner = None if _can_see_all(user) else user["username"]
    rows = await get_store(request).list_proposals(status="executed", created_by=owner, limit=limit, search=search)
    return {"count": len(rows), "documents": list(_posted_rows(rows))}


@router.get("/posted.csv", tags=["Posting"])
async def posted_csv(request: Request, user: dict = Depends(current_user)):
    import csv
    import io

    from fastapi.responses import Response
    owner = None if _can_see_all(user) else user["username"]
    rows = list(_posted_rows(await get_store(request).list_proposals(status="executed", created_by=owner, limit=5000)))
    buf = io.StringIO()
    cols = ["posted_at", "type", "mode", "sap_number", "doc_entry", "total", "requested_by", "approved_by",
            "proposal", "verified_in_sap", "reference"]
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="mike-posted-documents.csv"'})


@router.get("/proposals/{proposal_id}")
async def get_proposal(proposal_id: str, request: Request, user: dict = Depends(current_user)):
    p = await get_store(request).get_proposal(proposal_id)

    if p is None or (p["created_by"] != user["username"] and not _can_see_all(user)):
        raise HTTPException(404, "Proposal not found.")
    return execution_service.decorate(p, user)


@router.post("/proposals/{proposal_id}/approve")
async def approve(proposal_id: str, body: Decision, request: Request, user: dict = Depends(current_user)):
    try:
        return await execution_service.approve(
            get_store(request), request.app.state.sap_client, proposal_id, user, body.note
        )
    except execution_service.ProposalError as exc:
        raise HTTPException(exc.status_code, str(exc))


@router.post("/proposals/{proposal_id}/retry")
async def retry(proposal_id: str, body: Decision, request: Request, user: dict = Depends(current_user)):
    try:
        return await execution_service.retry(
            get_store(request), request.app.state.sap_client, proposal_id, user, body.note
        )
    except execution_service.ProposalError as exc:
        raise HTTPException(exc.status_code, str(exc))


@router.post("/proposals/{proposal_id}/reject")
async def reject(proposal_id: str, body: Decision, request: Request, user: dict = Depends(current_user)):
    try:
        return await execution_service.reject(get_store(request), proposal_id, user, body.note)
    except execution_service.ProposalError as exc:
        raise HTTPException(exc.status_code, str(exc))


# ----------------------------------------------------------------------
# Direct analytics (same functions the tools call; no LLM involved)
# ----------------------------------------------------------------------
_analytics = Depends(require(security.ANALYTICS))


@router.get("/forecast/{item_code}", tags=["Analytics"])
async def forecast(item_code: str, request: Request, history_days: int | None = Query(default=None, ge=56, le=1095),
                   user: dict = _analytics):
    return await demand_service.forecast_item(request.app.state.sap_client, item_code, history_days)


@router.get("/reorder-recommendations", tags=["Analytics"])
async def reorder(request: Request, lead_time_days: int | None = Query(default=None, ge=1, le=365),
                  cover_days: int | None = Query(default=None, ge=1, le=365),
                  service_level: float | None = Query(default=None, ge=0.5, le=0.999),
                  limit: int = Query(default=25, ge=1, le=100), include_non_urgent: bool = False,
                  user: dict = _analytics):
    return await demand_service.reorder_recommendations(
        request.app.state.sap_client, lead_time_days=lead_time_days, cover_days=cover_days,
        service_level=service_level, only_actionable=not include_non_urgent, limit=limit,
    )


@router.get("/anomalies/purchase-prices", tags=["Analytics"])
async def price_anomalies(request: Request, days: int = Query(default=365, ge=30, le=1095),
                          item_code: str | None = None, z_threshold: float = Query(default=3.5, ge=2, le=10),
                          user: dict = _analytics):
    return await anomaly_service.purchase_price_anomalies(
        request.app.state.sap_client, days=days, item_code=item_code, z_threshold=z_threshold)


@router.get("/anomalies/duplicate-invoices", tags=["Analytics"])
async def duplicate_invoices(request: Request, days: int = Query(default=180, ge=7, le=730), user: dict = _analytics):
    return await anomaly_service.duplicate_supplier_invoices(request.app.state.sap_client, days=days)


@router.get("/anomalies/journal-entries", tags=["Analytics"])
async def journal_anomalies(request: Request, days: int = Query(default=90, ge=7, le=365),
                            z_threshold: float = Query(default=4.0, ge=2, le=10), user: dict = _analytics):
    return await anomaly_service.unusual_journal_entries(request.app.state.sap_client, days=days, z_threshold=z_threshold)


# ----------------------------------------------------------------------
# Audit
# ----------------------------------------------------------------------
@router.get("/audit", tags=["Admin"])
async def audit(request: Request, username: str | None = None, event: str | None = None,
                limit: int = Query(default=100, ge=1, le=500), user: dict = Depends(require(security.AUDIT_VIEW))):
    rows = await get_store(request).get_audit(username=username, event=event, limit=limit)
    return {"count": len(rows), "events": rows}
