"""Scheduled report e-mails and alerts: create, list, run now, switch off, delete."""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.auth import get_store, require
from app.core import security
from app.core.config import settings
from app.reports.engine import ReportError
from app.services import mailer, report_service, scheduler

router = APIRouter(prefix="/api/jobs", tags=["Schedules & alerts"])
ADMIN = "users:manage"


class JobIn(BaseModel):
    kind: str = Field(pattern="^(schedule|alert)$")
    name: str = Field(min_length=1, max_length=80)
    report_id: str = Field(min_length=3, max_length=80)
    params: dict = Field(default_factory=dict)
    recipients: list[str] = Field(default_factory=list, max_length=20)
    spec: dict = Field(default_factory=dict)


class JobPatch(BaseModel):
    enabled: bool


def _public(job: dict) -> dict:
    return {k: job[k] for k in ("id", "kind", "name", "owner", "created_at", "report_id", "params", "recipients", "spec", "enabled",
                                "next_run", "last_run", "last_status", "last_message", "last_fired")}


def _is_admin(user) -> bool:
    return security.has_permission(user["role"], ADMIN)


async def _own(request: Request, jid: str, user: dict) -> dict:
    job = await get_store(request).get_job(jid)
    if job is None or (job["owner"] != user["username"] and not _is_admin(user)):
        raise HTTPException(404, "No such job.")
    return job


@router.get("/status")
async def status(user: dict = Depends(require(security.ANALYTICS))):
    return {"scheduler": settings.SCHEDULER_ENABLED, "email_configured": mailer.configured(),
            "allowed_domains": [d.strip() for d in settings.SMTP_ALLOWED_DOMAINS.split(",") if d.strip()]}


@router.get("")
async def list_jobs(request: Request, user: dict = Depends(require(security.ANALYTICS))):
    jobs = await get_store(request).list_jobs(owner=None if _is_admin(user) else user["username"])
    ids = {j["id"] for j in jobs}
    events = await get_store(request).list_alert_events(ids, 30)
    return {"jobs": [_public(j) for j in jobs], "alert_events": events, "unseen_alerts": sum(1 for e in events if not e["seen"])}


@router.post("", status_code=201)
async def create_job(body: JobIn, request: Request, user: dict = Depends(require(security.ANALYTICS))):
    store = get_store(request)
    if await store.count_jobs(user["username"]) >= settings.JOBS_MAX_PER_USER:
        raise HTTPException(400, f"You can have at most {settings.JOBS_MAX_PER_USER} schedules and alerts.")
    try:
        params = scheduler.validate_params(body.report_id, body.params)
        spec = scheduler.clean_spec(body.kind, body.spec)
        recipients = mailer.validate_recipients(body.recipients) if (body.recipients or body.kind == "schedule") else []
    except (scheduler.JobError, mailer.MailError) as exc:
        raise HTTPException(400, str(exc)) from exc
    if recipients and not mailer.configured():
        raise HTTPException(400, "E-mail is not set up yet. Ask an administrator to set SMTP_HOST and SMTP_FROM in the .env file.")
    if body.kind == "alert":                                # fail early if the figure does not exist
        try:
            res = await report_service.execute(request.app.state.sap_client, None, None, body.report_id, params, row_limit=0)
        except ReportError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        labels = [k["label"] for k in res["kpis"] if isinstance(k["value"], (int, float))]
        match = next((l for l in labels if l.lower() == spec["kpi"].lower()), None)
        if match is None:
            raise HTTPException(400, f"This report has no numeric figure called '{spec['kpi']}'. Choose one of: {', '.join(labels)}.")
        spec["kpi"] = match
    nxt = scheduler.next_run(body.kind, spec, scheduler.now_local())
    jid = await store.create_job(body.kind, body.name.strip(), user["username"], body.report_id, params, recipients, spec, scheduler.iso(nxt))
    await store.audit(user["username"], "job_create", jid, {"kind": body.kind, "report": body.report_id, "recipients": len(recipients)})
    return _public(await store.get_job(jid))


@router.patch("/{jid}")
async def patch_job(jid: str, body: JobPatch, request: Request, user: dict = Depends(require(security.ANALYTICS))):
    job = await _own(request, jid, user)
    store = get_store(request)
    fields = {"enabled": body.enabled}
    if body.enabled:
        fields.update(fail_count=0, next_run=scheduler.iso(scheduler.next_run(job["kind"], job["spec"], scheduler.now_local())))
    await store.update_job(jid, **fields)
    return _public(await store.get_job(jid))


@router.delete("/{jid}", status_code=204)
async def delete_job(jid: str, request: Request, user: dict = Depends(require(security.ANALYTICS))):
    await _own(request, jid, user)
    await get_store(request).delete_job(jid)
    await get_store(request).audit(user["username"], "job_delete", jid)


@router.post("/{jid}/run")
async def run_now(jid: str, request: Request, user: dict = Depends(require(security.ANALYTICS))):
    job = await _own(request, jid, user)
    out = await scheduler.execute_job(request.app.state, job, manual=True)
    return {**out, "job": _public(await get_store(request).get_job(jid))}


@router.post("/alerts/seen", status_code=204)
async def alerts_seen(request: Request, user: dict = Depends(require(security.ANALYTICS))):
    jobs = await get_store(request).list_jobs(owner=None if _is_admin(user) else user["username"])
    await get_store(request).mark_alerts_seen({j["id"] for j in jobs})


class TestMail(BaseModel):
    to: str


@router.post("/test-email")
async def test_email(body: TestMail, user: dict = Depends(require(ADMIN))):
    """Send a one-line test message so an administrator can check the SMTP settings."""
    try:
        to = mailer.validate_recipients([body.to])
        await mailer.send(mailer.build(to, "MIKE test e-mail", "Your MIKE e-mail settings work.", "<p>Your MIKE e-mail settings work.</p>"))
    except mailer.MailError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"sent": True}
