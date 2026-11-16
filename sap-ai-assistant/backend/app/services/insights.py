"""Things MIKE notices on its own: a daily scan of key reports turns findings into short, plain-language insights.

Every insight is produced by a fixed rule from a report's own figures (no AI, nothing invented), says how much money is
involved and what to do next, and links back to the report that shows the evidence. The same finding is not repeated
for a week. The rules live in `insight_rules.py`.
"""
import logging
from datetime import datetime

from app.core.config import settings
from app.reports.engine import ReportError
from app.services import insight_rules, report_service

log = logging.getLogger(__name__)
SYSTEM_USER = {"username": "system:insights", "role": "system"}
RULES = insight_rules.RULES
LIMIT_PER_RULE = 3
SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}
CATEGORIES = ["Sales", "Finance", "Banking", "Purchasing", "Inventory", "Controls", "Operations", "Customers", "Data quality"]


async def scan(app_state) -> dict:
    """Run every rule; one failing rule never stops the others. Returns {'new', 'checked', 'errors'}."""
    store, sap = app_state.store, app_state.sap_client
    today = datetime.now().date()
    new, checked, errors = 0, 0, []
    company = settings.SAP_COMPANY_DB or ""
    keep, failed = set(), set()
    for rid, params, rule, category in RULES:
        try:
            res = await report_service.execute(sap, store, SYSTEM_USER, rid, params, row_limit=300, refresh=True)
            checked += 1
            for n, f in enumerate(rule(res, today)):
                if n >= LIMIT_PER_RULE:
                    break
                key, sev, title, detail, impact, action = f
                keep.add(key)
                if await store.add_insight(key, category, sev, title, detail, rid, params, impact=impact, action=action, company=company):
                    new += 1
        except ReportError as exc:
            failed.add(rid)
            errors.append({"report": rid, "reason": str(exc)[:160]})
        except Exception as exc:                                   # a broken source must not stop the other rules
            log.warning("insight rule %s failed: %s", rid, exc)
            failed.add(rid)
            errors.append({"report": rid, "reason": str(exc)[:160]})
    resolved = await store.resolve_insights(company, keep, failed)
    await store.kv_set("insights_last_scan", datetime.now().isoformat(timespec="seconds"))
    await store.kv_set("insights_company", company)
    await store.kv_set("insights_last_result", __import__("json").dumps({"checked": checked, "total_checks": len(RULES), "errors": errors}))
    return {"new": new, "resolved": resolved, "checked": checked, "total_checks": len(RULES), "errors": errors}


_SCAN: dict = {"task": None}


async def needs_scan(store, max_age_hours: float | None = None) -> bool:
    """True when the findings on screen are not from the current SAP database or are old."""
    if not settings.INSIGHTS_ENABLED:
        return False
    if (await store.kv_get("insights_company")) != (settings.SAP_COMPANY_DB or ""):
        return True
    last = await store.kv_get("insights_last_scan")
    if not last:
        return True
    try:
        age = (datetime.now() - datetime.fromisoformat(last)).total_seconds() / 3600
    except ValueError:
        return True
    return age >= (settings.INSIGHTS_STALE_HOURS if max_age_hours is None else max_age_hours)


def scanning() -> bool:
    t = _SCAN["task"]
    return t is not None and not t.done()


def start_scan(app_state):
    """Scan in the background (one at a time); the page polls until it finishes."""
    import asyncio
    if not scanning():
        _SCAN["task"] = asyncio.ensure_future(scan(app_state))
    return _SCAN["task"]


def summarise(rows: list[dict], days: int) -> dict:
    """The executive summary of a list of findings, written from the numbers (no AI)."""
    by_sev = {"critical": 0, "warning": 0, "info": 0}
    by_kind: dict[str, dict] = {}
    for r in rows:
        by_sev[r["severity"]] = by_sev.get(r["severity"], 0) + 1
        k = by_kind.setdefault(r["kind"], {"n": 0, "critical": 0, "impact": 0.0})
        k["n"] += 1
        k["critical"] += r["severity"] == "critical"
        k["impact"] += r.get("impact") or 0
    impact = sum(r.get("impact") or 0 for r in rows)
    if not rows:
        head = f"Nothing needs your attention from the last {days} days of checks."
    else:
        parts = [f"{by_sev['critical']} critical" if by_sev["critical"] else "", f"{by_sev['warning']} to look at" if by_sev["warning"] else "",
                 f"{by_sev['info']} for information" if by_sev["info"] else ""]
        head = f"MIKE found {len(rows)} thing{'s' if len(rows) != 1 else ''} in the last {days} days: " + ", ".join(p for p in parts if p) + "."
        if impact >= 100:
            top = max(by_kind.items(), key=lambda kv: kv[1]["impact"])
            head += f" Roughly {impact:,.0f} is involved in total, most of it in {top[0]} ({top[1]['impact']:,.0f})."
        crit = next((r for r in rows if r["severity"] == "critical"), None)
        if crit:
            head += f" Most urgent: {crit['title']}."
    return {"headline": head, "total": len(rows), "by_severity": by_sev, "impact": round(impact, 2),
            "by_kind": [{"kind": k, **v, "impact": round(v["impact"], 2)} for k, v in sorted(by_kind.items(), key=lambda kv: (-kv[1]["critical"], -kv[1]["n"]))]}


async def maybe_scan(app_state) -> bool:
    """Called every scheduler tick: runs the scan once a day after INSIGHTS_HOUR."""
    if not settings.INSIGHTS_ENABLED:
        return False
    now = datetime.now()
    if (await app_state.store.kv_get("insights_company")) != (settings.SAP_COMPANY_DB or "") and not scanning():
        await scan(app_state)          # a different SAP database: do not wait for tomorrow
        return True
    if now.hour < settings.INSIGHTS_HOUR:
        return False
    last = await app_state.store.kv_get("insights_last_scan")
    if last and last[:10] == now.date().isoformat():
        return False
    await app_state.store.kv_set("insights_last_scan", now.isoformat(timespec="seconds"))   # claim first so a crash cannot loop
    await scan(app_state)
    return True
