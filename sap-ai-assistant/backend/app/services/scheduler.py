"""Scheduled report e-mails and threshold alerts.

A schedule e-mails a report (Excel attached) daily, weekly or monthly. An alert checks one figure of a report every
so often and e-mails (and shows in the app) when it crosses a threshold. Times are the server's local time.
Jobs live in the application database; the loop below runs inside the API process.
"""
import asyncio
import calendar
import html
import logging
import operator
from datetime import datetime, timedelta

from app.reports import export
from app.reports.commentary import _fmt
from app.reports.engine import REPORTS, ReportError, parse_params
from app.services import mailer, report_service

log = logging.getLogger(__name__)
OPS = {">": operator.gt, "<": operator.lt, ">=": operator.ge, "<=": operator.le}
MAX_FAILURES = 5


def now_local() -> datetime:
    return datetime.now().replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


class JobError(Exception):
    pass


# ----------------------------------------------------------------------
# Validation and timing
# ----------------------------------------------------------------------
def clean_spec(kind: str, spec: dict) -> dict:
    spec = spec or {}
    try:
        if kind == "schedule":
            freq = spec.get("frequency", "weekly")
            if freq not in ("daily", "weekly", "monthly"):
                raise JobError("Frequency must be daily, weekly or monthly.")
            fmt = spec.get("format", "xlsx")
            if fmt not in ("xlsx", "csv", "none"):
                raise JobError("Attachment must be xlsx, csv or none.")
            return {"frequency": freq, "weekday": int(spec.get("weekday", 0)) % 7, "day": min(28, max(1, int(spec.get("day", 1)))),
                    "hour": min(23, max(0, int(spec.get("hour", 7)))), "format": fmt}
        if spec.get("op") not in OPS:
            raise JobError("Condition must be one of > < >= <=.")
        if not str(spec.get("kpi") or "").strip():
            raise JobError("Choose which figure to watch.")
        return {"kpi": str(spec["kpi"]).strip(), "op": spec["op"], "threshold": float(spec["threshold"]),
                "every_minutes": min(1440, max(15, int(spec.get("every_minutes", 60)))), "cooldown_hours": min(168, max(0, int(spec.get("cooldown_hours", 24))))}
    except (TypeError, ValueError, KeyError) as exc:
        raise JobError("Check the numbers in the schedule or alert settings.") from exc


def next_run(kind: str, spec: dict, after: datetime) -> datetime:
    if kind == "alert":
        return after + timedelta(minutes=spec["every_minutes"])
    h = spec["hour"]
    base = after.replace(hour=h, minute=0, second=0, microsecond=0)
    if spec["frequency"] == "daily":
        return base if base > after else base + timedelta(days=1)
    if spec["frequency"] == "weekly":
        cand = base + timedelta(days=(spec["weekday"] - base.weekday()) % 7)
        return cand if cand > after else cand + timedelta(days=7)
    y, m = after.year, after.month
    for _ in range(2):
        day = min(spec["day"], calendar.monthrange(y, m)[1])
        cand = after.replace(year=y, month=m, day=day, hour=h, minute=0, second=0, microsecond=0)
        if cand > after:
            return cand
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return cand


def validate_params(report_id: str, params: dict) -> dict:
    rep = REPORTS.get(report_id)
    if rep is None:
        raise JobError(f"Unknown report '{report_id}'.")
    try:
        parse_params(rep, params, datetime.now().date())
    except ReportError as exc:
        raise JobError(str(exc)) from exc
    return {k: v for k, v in (params or {}).items() if v not in (None, "")}


# ----------------------------------------------------------------------
# E-mail bodies
# ----------------------------------------------------------------------
def _e(v) -> str:
    return html.escape("" if v is None else str(v))


def _kpi_rows(result):
    for k in result["kpis"][:12]:
        v = k["value"]
        yield k["label"], ("n/a" if v is None else _fmt(v, k["format"]) if isinstance(v, (int, float)) else str(v))


def report_email(job: dict, result: dict):
    title = result["title"]
    period = result["period"]["label"] if result.get("period") else ""
    kp = list(_kpi_rows(result))
    text = [f"{title}", period, ""] + [f"{a}: {b}" for a, b in kp] + [""] + [f"- {h}" for h in result.get("highlights", [])]
    rows = "".join(f"<tr><td style='padding:4px 12px 4px 0;color:#475569'>{_e(a)}</td><td style='padding:4px 0;font-weight:700;text-align:right'>{_e(b)}</td></tr>" for a, b in kp)
    hl = "".join(f"<li>{_e(h)}</li>" for h in result.get("highlights", []))
    tbl = ""
    if result["tables"] and result["tables"][0]["rows"]:
        t = result["tables"][0]
        cols = t["columns"][:6]
        head = "".join(f"<th style='text-align:left;padding:4px 8px;background:#f1f5f9'>{_e(c['label'])}</th>" for c in cols)
        body = "".join("<tr>" + "".join(f"<td style='padding:4px 8px;border-top:1px solid #e2e8f0'>{_e(export_cell(r.get(c['key']), c['type']))}</td>" for c in cols) + "</tr>" for r in t["rows"][:10])
        tbl = f"<h3 style='margin:18px 0 6px'>{_e(t['title'])}</h3><table style='border-collapse:collapse;font-size:13px'><tr>{head}</tr>{body}</table>"
        if t["row_count"] > 10:
            tbl += f"<p style='color:#64748b;font-size:12px'>First 10 of {t['row_count']} rows. The attachment has everything.</p>"
    page = (f"<div style='font-family:Segoe UI,Arial,sans-serif;max-width:640px'><h2 style='margin:0'>{_e(title)}</h2><p style='color:#64748b;margin:2px 0 14px'>{_e(period)}</p>"
            f"<table>{rows}</table>{('<h3 style=margin:18px 0 6px>Highlights</h3><ul>' + hl + '</ul>') if hl else ''}{tbl}"
            f"<p style='color:#94a3b8;font-size:12px;margin-top:20px'>Sent by MIKE · scheduled report '{_e(job['name'])}' · figures read live from SAP Business One.</p></div>")
    return f"{title} · {period}".strip(" ·"), "\n".join(text), page


def export_cell(v, kind):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:,.2f}" if kind != "pct" else f"{v:,.1f}%"
    return v


def alert_email(job: dict, result: dict, value: float, spec: dict):
    cond = f"{spec['kpi']} is {_fmt(value, 'num')} (alert when {spec['op']} {spec['threshold']:g})"
    subject = f"Alert: {job['name']}"
    text = f"{job['name']}\n{cond}\nReport: {result['title']}\n" + "\n".join(f"- {h}" for h in result.get("highlights", []))
    page = (f"<div style='font-family:Segoe UI,Arial,sans-serif;max-width:560px'><h2 style='margin:0;color:#b91c1c'>{_e(job['name'])}</h2>"
            f"<p style='font-size:16px'>{_e(cond)}</p><p style='color:#64748b'>Report: {_e(result['title'])}</p>"
            f"{''.join('<p>' + _e(h) + '</p>' for h in result.get('highlights', []))}"
            "<p style='color:#94a3b8;font-size:12px'>Sent by MIKE. You can change or stop this alert in the Reports screen.</p></div>")
    return subject, text, page, cond


# ----------------------------------------------------------------------
# Running one job
# ----------------------------------------------------------------------
async def run_job(app_state, job: dict, *, manual: bool = False) -> str:
    """Returns a short status message. Raises on failure (the caller records it)."""
    store, sap = app_state.store, app_state.sap_client
    user = {"username": f"scheduler:{job['owner']}", "role": "system"}
    spec = job["spec"]
    if job["kind"] == "schedule":
        result = await report_service.execute(sap, store, user, job["report_id"], job["params"], row_limit=None, refresh=True)
        subject, text, page = report_email(job, result)
        attachments = []
        if spec.get("format") == "xlsx":
            attachments.append((export.filename(result, "xlsx"), export.to_xlsx(result), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
        elif spec.get("format") == "csv" and result["tables"]:
            attachments.append((export.filename(result, "csv", 0), export.to_csv(result, 0).encode("utf-8"), "text/csv"))
        await mailer.send(mailer.build(job["recipients"], subject, text, page, attachments))
        return f"Sent to {len(job['recipients'])} recipient(s)."

    result = await report_service.execute(sap, store, user, job["report_id"], job["params"], row_limit=15, refresh=True)
    kpi = next((k for k in result["kpis"] if k["label"].lower() == spec["kpi"].lower()), None)
    if kpi is None:
        raise JobError(f"The report has no figure called '{spec['kpi']}'. Available: {', '.join(k['label'] for k in result['kpis'])}.")
    value = kpi["value"]
    if not isinstance(value, (int, float)):
        raise JobError(f"'{spec['kpi']}' is not a number.")
    if not OPS[spec["op"]](value, spec["threshold"]):
        return f"OK: {spec['kpi']} is {_fmt(value, kpi['format'])}, no alert."
    last = job.get("last_fired")
    if not manual and last and datetime.fromisoformat(last) + timedelta(hours=spec["cooldown_hours"]) > now_local():
        return f"Condition met ({_fmt(value, kpi['format'])}) but an alert was already sent in the last {spec['cooldown_hours']} h."
    subject, text, page, cond = alert_email(job, result, value, spec)
    await app_state.store.add_alert_event(job["id"], job["name"], cond, float(value))
    await app_state.store.update_job(job["id"], last_fired=iso(now_local()))
    if job["recipients"]:
        await mailer.send(mailer.build(job["recipients"], subject, text, page))
        return f"ALERT sent: {cond}"
    return f"ALERT recorded in the app: {cond}"


async def execute_job(app_state, job: dict, *, manual: bool = False) -> dict:
    """Run a job and record the outcome; never raises."""
    store = app_state.store
    try:
        msg = await asyncio.wait_for(run_job(app_state, job, manual=manual), timeout=600)
        await store.update_job(job["id"], last_run=iso(now_local()), last_status="ok", last_message=msg[:300], fail_count=0)
        return {"ok": True, "message": msg}
    except Exception as exc:
        text = str(exc) or exc.__class__.__name__
        log.warning("job %s (%s) failed: %s", job["id"], job["name"], text)
        fails = (job.get("fail_count") or 0) + 1
        fields = dict(last_run=iso(now_local()), last_status="error", last_message=text[:300], fail_count=fails)
        if fails >= MAX_FAILURES and not manual:
            fields["enabled"] = False
            fields["last_message"] = f"Switched off after {MAX_FAILURES} failures. Last error: {text}"[:300]
        await store.update_job(job["id"], **fields)
        return {"ok": False, "message": text}


async def tick(app_state) -> int:
    store, ran = app_state.store, 0
    try:
        from app.services import execution_service
        await execution_service.recover_stuck(store, app_state.sap_client)
    except Exception:
        log.exception("posting recovery failed")
    try:
        from app.services import insights
        await insights.maybe_scan(app_state)
    except Exception:
        log.exception("insight scan failed")
    for job in await store.due_jobs(iso(now_local())):
        new_next = iso(next_run(job["kind"], job["spec"], now_local()))
        if await store.claim_job(job["id"], job["next_run"], new_next):
            await execute_job(app_state, job)
            ran += 1
    return ran


async def loop(app_state, every: float = 30.0):
    log.info("Scheduler started")
    while True:
        try:
            await tick(app_state)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(every)
