"""Role dashboards: widgets (a KPI, a chart or a short table) pinned from any report; templates for CFO, sales manager, buyer, warehouse and more."""
import asyncio
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.auth import get_store, require
from app.core import security
from app.reports.engine import REPORTS, ReportError
from app.services import report_service, scheduler

router = APIRouter(prefix="/api/dashboards", tags=["Dashboards"])
MAX_WIDGETS = 24


def K(title, report, kpi, **params):
    return {"title": title, "report": report, "type": "kpi", "kpi": kpi, "params": params}


def C(title, report, match=None, **params):
    return {"title": title, "report": report, "type": "chart", "index": 0, "match": match, "params": params}


def T(title, report, match=None, **params):
    return {"title": title, "report": report, "type": "table", "index": 0, "match": match, "params": params}


TEMPLATES = {
    "CEO": [K("Sales this month", "exec.briefing", "Sales this month so far"), K("Cash and bank", "exec.briefing", "Cash and bank"), K("Receivables overdue", "exec.briefing", "Receivables overdue"),
            K("Payables overdue", "exec.briefing", "Payables overdue"), C("Sales, last 14 days", "exec.briefing", "last 14 days"), T("Customers to chase", "exec.briefing", "chase"), T("What MIKE noticed", "exec.briefing", "noticed")],
    "CFO": [K("Receivables overdue", "finance.receivables_ageing", "Overdue"), K("Over 90 days", "finance.receivables_ageing", "Over 90 days"), K("Payables overdue", "finance.payables_ageing", "Overdue"),
            K("Cash available", "banking.payment_run", "Cash available"), K("Unreconciled over 90 days", "banking.unreconciled", "Older than 90 days"),
            C("Receivables by days overdue", "finance.receivables_ageing"), T("Collections worklist", "banking.collections", "worklist"), T("Payment run proposal", "banking.payment_run", "payment run")],
    "Sales manager": [K("Net sales", "sales.overview", "Net sales"), K("Attainment vs budget", "sales.vs_budget", "Attainment"), K("OTIF", "sales.otif", "OTIF"), K("Lapsed customers", "sales.lost_customers", "Lapsed customers"),
                      K("Lines sold below cost", "sales.below_cost", "Lines sold below cost"), C("Sales by month vs budget and last year", "sales.vs_budget"),
                      C("Net sales trend", "sales.overview"), T("Margin by salesperson", "sales.margin_by_dimension", "salesperson")],
    "Buyer": [K("Net spend", "purchasing.overview", "Net spend"), K("Active suppliers", "purchasing.overview", "Active suppliers"), K("Will run out before restock", "inventory.stock_cover", "Will run out before restock"),
              K("Cash available for suppliers", "banking.payment_run", "Cash available"), C("Spend trend", "purchasing.overview"), T("Days of cover", "inventory.stock_cover")],
    "Warehouse": [K("Out of stock", "inventory.stockouts", "Out of stock"), K("Customer demand waiting", "inventory.stockouts", "Customer demand waiting"), K("Expired stock value", "inventory.batch_expiry", "Expired stock value"),
                  K("Expiring in 30 days", "inventory.batch_expiry", "Expiring in 30 days"), K("Delivered, not invoiced", "sales.unbilled_deliveries", "Value waiting to be invoiced"),
                  T("Batches to act on", "inventory.batch_expiry"), T("Days of cover", "inventory.stock_cover")],
    "Audit & controls": [K("Flagged after-hours documents", "controls.after_hours", "Flagged"), K("Self-approved requests", "controls.self_approval", "Approved by their own creator"),
                         K("Possible duplicate suppliers", "controls.duplicate_suppliers", "Possible duplicate groups"), K("Customers over credit limit", "controls.price_and_credit_overrides", "Customers over credit limit"),
                         K("Round-amount invoices", "controls.round_and_threshold", "Round amounts"), T("Flagged documents", "controls.after_hours", "Flagged documents")],
}


class WidgetIn(BaseModel):
    title: str = Field(min_length=1, max_length=70)
    report: str
    type: str = Field(pattern="^(kpi|chart|table)$")
    kpi: str | None = Field(default=None, max_length=80)
    index: int = Field(default=0, ge=0, le=20)
    match: str | None = Field(default=None, max_length=60)      # pick the chart/table whose title contains this, instead of by position
    params: dict = Field(default_factory=dict)


class DashIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    widgets: list[WidgetIn] = Field(default_factory=list, max_length=MAX_WIDGETS)
    shared: bool = False


class DashPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    widgets: list[WidgetIn] | None = Field(default=None, max_length=MAX_WIDGETS)
    shared: bool | None = None


class FromTemplate(BaseModel):
    template: str
    shared: bool = False


def _clean(widgets) -> list[dict]:
    out = []
    for w in widgets:
        d = w.model_dump() if isinstance(w, BaseModel) else dict(w)
        if d["report"] not in REPORTS:
            raise HTTPException(400, f"Unknown report '{d['report']}'.")
        try:
            d["params"] = scheduler.validate_params(d["report"], d.get("params") or {})
        except scheduler.JobError as exc:
            raise HTTPException(400, str(exc)) from exc
        if d["type"] == "kpi" and not d.get("kpi"):
            raise HTTPException(400, "A KPI widget needs the name of the figure.")
        d["id"] = d.get("id") or uuid.uuid4().hex[:8]
        out.append(d)
    return out


def _is_admin(user) -> bool:
    return security.has_permission(user["role"], security.USERS_MANAGE)


async def _mine(request: Request, did: str, user: dict, *, write=False) -> dict:
    d = await get_store(request).get_dashboard(did)
    if d is None or (d["owner"] != user["username"] and not (d["shared"] and not write) and not _is_admin(user)):
        raise HTTPException(404, "No such dashboard.")
    return d


def _public(d: dict, user: dict) -> dict:
    return {"id": d["id"], "name": d["name"], "owner": d["owner"], "shared": d["shared"], "widgets": d["widgets"], "mine": d["owner"] == user["username"], "updated_at": d["updated_at"]}


@router.get("")
async def list_dashboards(request: Request, user: dict = Depends(require(security.ANALYTICS))):
    rows = await get_store(request).list_dashboards(user["username"])
    return {"dashboards": [_public(d, user) for d in rows], "templates": [{"name": k, "widgets": len(v)} for k, v in TEMPLATES.items()]}


@router.post("", status_code=201)
async def create_dashboard(body: DashIn, request: Request, user: dict = Depends(require(security.ANALYTICS))):
    store = get_store(request)
    if len([d for d in await store.list_dashboards(user["username"]) if d["owner"] == user["username"]]) >= 20:
        raise HTTPException(400, "You can have at most 20 dashboards.")
    did = await store.create_dashboard(user["username"], body.name.strip(), _clean(body.widgets), body.shared)
    return _public(await store.get_dashboard(did), user)


@router.post("/from-template", status_code=201)
async def from_template(body: FromTemplate, request: Request, user: dict = Depends(require(security.ANALYTICS))):
    tpl = TEMPLATES.get(body.template)
    if tpl is None:
        raise HTTPException(404, "Unknown template.")
    store = get_store(request)
    did = await store.create_dashboard(user["username"], body.template, _clean(tpl), body.shared)
    return _public(await store.get_dashboard(did), user)


@router.put("/{did}")
async def update_dashboard(did: str, body: DashPatch, request: Request, user: dict = Depends(require(security.ANALYTICS))):
    await _mine(request, did, user, write=True)
    fields = {}
    if body.name is not None:
        fields["name"] = body.name.strip()
    if body.shared is not None:
        fields["shared"] = body.shared
    if body.widgets is not None:
        fields["widgets"] = _clean(body.widgets)
    await get_store(request).update_dashboard(did, **fields)
    return _public(await get_store(request).get_dashboard(did), user)


class Pin(BaseModel):
    widget: WidgetIn


@router.post("/{did}/pin", status_code=201)
async def pin(did: str, body: Pin, request: Request, user: dict = Depends(require(security.ANALYTICS))):
    d = await _mine(request, did, user, write=True)
    if len(d["widgets"]) >= MAX_WIDGETS:
        raise HTTPException(400, f"A dashboard holds at most {MAX_WIDGETS} widgets.")
    widgets = d["widgets"] + _clean([body.widget])
    await get_store(request).update_dashboard(did, widgets=widgets)
    return _public(await get_store(request).get_dashboard(did), user)


@router.delete("/{did}", status_code=204)
async def delete_dashboard(did: str, request: Request, user: dict = Depends(require(security.ANALYTICS))):
    await _mine(request, did, user, write=True)
    await get_store(request).delete_dashboard(did)


def _render(w: dict, res: dict) -> dict:
    base = {"id": w["id"], "title": w["title"], "type": w["type"], "report": w["report"], "params": w.get("params") or {}}
    if w["type"] == "kpi":
        k = next((k for k in res["kpis"] if k["label"].lower() == (w.get("kpi") or "").lower()), None)
        if k is None:
            return {**base, "error": f"Nothing to show right now: this report has no figure called '{w.get('kpi')}' for these settings (budget figures appear once budgets are entered)."}
        return {**base, "label": k["label"], "value": k["value"], "format": k["format"], "change_pct": k.get("change_pct"), "hint": k.get("hint")}
    pool = res["charts"] if w["type"] == "chart" else res["tables"]
    if w.get("match"):
        i = next((n for n, x in enumerate(pool) if w["match"].lower() in x["title"].lower()), None)
        if i is None:
            return {**base, "error": f"Nothing to show right now: the report has no {w['type']} called '{w['match']}' for these settings."}
    else:
        i = w.get("index", 0)
        if i >= len(pool):
            return {**base, "error": f"Nothing to show right now: the report has no {w['type']} number {i + 1} for these settings."}
    if w["type"] == "chart":
        return {**base, "chart": pool[i]}
    t = pool[i]
    return {**base, "table": {"title": t["title"], "columns": t["columns"], "rows": t["rows"][:8], "row_count": t["row_count"]}}


@router.get("/{did}/data")
async def dashboard_data(did: str, request: Request, refresh: bool = False, user: dict = Depends(require(security.ANALYTICS))):
    d = await _mine(request, did, user)
    sap, store = request.app.state.sap_client, get_store(request)
    keys = {}
    for w in d["widgets"]:
        keys.setdefault((w["report"], json.dumps(w.get("params") or {}, sort_keys=True)), w)

    async def one(key, w):
        try:
            return key, await report_service.execute(sap, store, user, w["report"], w.get("params") or {}, row_limit=12, refresh=refresh)
        except ReportError as exc:
            return key, str(exc)
        except Exception as exc:                                   # one broken report must not blank the dashboard
            return key, f"Could not run: {str(exc)[:120]}"
    results = dict(await asyncio.gather(*(one(k, w) for k, w in keys.items())))
    out = []
    for w in d["widgets"]:
        res = results[(w["report"], json.dumps(w.get("params") or {}, sort_keys=True))]
        out.append({"id": w["id"], "title": w["title"], "type": w["type"], "report": w["report"], "params": w.get("params") or {}, "error": res} if isinstance(res, str) else _render(w, res))
    return {"id": d["id"], "name": d["name"], "widgets": out}
