"""Live KPI dashboard, straight from SAP (no AI involved). Each widget fails independently."""
import asyncio
import logging
import time
from datetime import date, datetime, timezone

from app.core.config import settings
from app.services import aging_service, inventory_service, query_service, sales_service

log = logging.getLogger(__name__)
_CACHE: dict = {"at": 0.0, "data": None}
_SAP_HEALTH: dict = {"at": 0.0, "data": None}


def month_start(today: date, months_back: int) -> date:
    y, m = today.year, today.month - months_back
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


async def _count(sap, entity):
    return (await query_service.count_records(sap, entity, status="open", include_cancelled=False))["count"]


# One entry per widget: the last good result and when we got it. A widget that fails keeps showing its
# last good value (marked "as of ...") instead of a blank tile, and only failed/old widgets are re-read.
_WIDGETS: dict = {}
RETRIES = 3
BACKOFF = (1.0, 3.0)


def _retryable(exc: Exception) -> bool:
    code = getattr(exc, "status_code", None)
    return code is None or code == 429 or code >= 500


async def _run_widget(name, factory, sem, sleep=asyncio.sleep):
    """Read one widget with a concurrency limit, a time budget and retries on timeouts / 5xx."""
    last = "unknown error"
    for attempt in range(RETRIES):
        try:
            async with sem:
                data = await asyncio.wait_for(factory(), settings.DASHBOARD_WIDGET_TIMEOUT)
            _WIDGETS[name] = {"data": data, "at": time.monotonic(), "iso": _now_iso(), "error": None}
            return
        except asyncio.TimeoutError:
            last = "SAP took too long to answer"
        except Exception as exc:
            last = str(exc)[:200] or exc.__class__.__name__
            if not _retryable(exc):
                break
        log.warning("dashboard widget %s failed (attempt %d): %s", name, attempt + 1, last)
        if attempt < RETRIES - 1:
            await sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
    w = _WIDGETS.setdefault(name, {"data": None, "at": 0.0, "iso": None, "error": None})
    w["error"] = last


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def build_dashboard(sap, today: date | None = None, sleep=asyncio.sleep) -> dict:
    today = today or date.today()
    ttl = settings.DASHBOARD_CACHE_SECONDS
    factories = {
        # heaviest first so they start straight away
        "ar": lambda: aging_service.receivables_aging(sap),
        "ap": lambda: aging_service.payables_aging(sap),
        "monthly": lambda: sales_service.sales_summary(sap, month_start(today, 5), today, "month", 12),
        "customers": lambda: sales_service.sales_summary(sap, date(today.year, 1, 1), today, "customer", 5),
        "open_sales_orders": lambda: _count(sap, "sales-orders"),
        "open_purchase_orders": lambda: _count(sap, "purchase-orders"),
        "stock": lambda: inventory_service.stock_alerts(sap, "below_minimum", None, 1),
    }
    now = time.monotonic()
    todo = [n for n in factories
            if n not in _WIDGETS or _WIDGETS[n]["error"] or _WIDGETS[n]["data"] is None or now - _WIDGETS[n]["at"] >= ttl]
    sem = asyncio.Semaphore(settings.DASHBOARD_CONCURRENCY)
    await asyncio.gather(*[_run_widget(n, factories[n], sem, sleep) for n in todo])

    errors = {n: _WIDGETS[n]["error"] for n in factories if _WIDGETS.get(n, {}).get("error")}
    stale = {n: _WIDGETS[n]["iso"] for n in errors if _WIDGETS[n]["data"] is not None}
    # a widget with an error but an older good value still shows the value; only never-loaded ones show the error
    hard = {n: e for n, e in errors.items() if n not in stale}
    d = lambda k: _WIDGETS.get(k, {}).get("data")

    def kpi(key, label, value, fmt="int", src=None):
        src = src or key
        return {"key": key, "label": label, "value": value, "format": fmt,
                "error": hard.get(src) if value is None else None,
                "stale_at": stale.get(src) if value is not None else None}

    ar, ap = d("ar"), d("ap")
    overdue = None if ar is None else round(ar["total_outstanding"] - ar["buckets"].get("current", 0), 2)
    kpis = [
        kpi("open_sales_orders", "Open sales orders", d("open_sales_orders")),
        kpi("open_purchase_orders", "Open purchase orders", d("open_purchase_orders")),
        kpi("below_min", "Items below minimum", None if d("stock") is None else d("stock")["alert_count"], src="stock"),
        kpi("ar_outstanding", "Receivables outstanding", None if ar is None else ar["total_outstanding"], "money", "ar"),
        kpi("ar_overdue", "Receivables overdue", overdue, "money", "ar"),
        kpi("ap_outstanding", "Payables outstanding", None if ap is None else ap["total_outstanding"], "money", "ap"),
    ]

    charts = []
    if d("monthly"):
        rows = d("monthly")["rows"]
        charts.append({"type": "line", "title": "Net sales, last 6 months", "labels": [x["key"] for x in rows],
                       "series": [{"name": "Net sales", "values": [x["net_sales"] for x in rows]}], "unit": None})
    if d("customers"):
        rows = d("customers")["rows"]
        charts.append({"type": "hbar", "title": f"Top customers, {today.year} year to date", "labels": [x["name"] or x["key"] for x in rows],
                       "series": [{"name": "Net sales", "values": [x["net_sales"] for x in rows]}], "unit": None})
    if ar:
        b = ar["buckets"]
        charts.append({"type": "bar", "title": "Receivables by days overdue", "labels": list(b),
                       "series": [{"name": "Outstanding", "values": list(b.values())}], "unit": None})

    return {"generated_at": _now_iso(), "kpis": kpis, "charts": charts, "errors": hard,
            "stale": stale, "complete": not errors}


_INFLIGHT: dict = {"task": None}


def reset():
    _WIDGETS.clear()
    _CACHE.update(at=0.0, data=None)
    _INFLIGHT["task"] = None


def _refresh_task(sap):
    """The one refresh that is running (started if none is). Everyone shares it, so SAP is never hit twice."""
    t = _INFLIGHT["task"]
    if t is None or t.done():
        async def refresh():
            data = await build_dashboard(sap)
            _CACHE.update(at=time.monotonic(), data=data)
            return data
        t = _INFLIGHT["task"] = asyncio.ensure_future(refresh())
    return t


async def cached_dashboard(sap, force: bool = False) -> dict:
    """Old data is returned at once and refreshed in the background; only the very first load (or an
    explicit Refresh) waits. One refresh at a time."""
    ttl = settings.DASHBOARD_CACHE_SECONDS
    cur = _CACHE["data"]
    if cur is not None and not force:
        if time.monotonic() - _CACHE["at"] < ttl and cur.get("complete"):
            return {**cur, "cached": True}
        _refresh_task(sap)
        return {**cur, "cached": True, "refreshing": True}
    data = await asyncio.shield(_refresh_task(sap))
    return {**data, "cached": False}


async def sap_health(sap, max_age: float = 30.0) -> dict:
    """Is SAP reachable right now? Cached briefly so the UI can poll it."""
    if _SAP_HEALTH["data"] is not None and time.monotonic() - _SAP_HEALTH["at"] < max_age:
        return _SAP_HEALTH["data"]
    started = time.monotonic()
    out = {"connected": False, "company": None, "database": settings.SAP_COMPANY_DB or None,
           "endpoint": settings.SAP_BASE_URL, "error": None, "latency_ms": None}
    try:
        await sap.get("Warehouses", params={"$select": "WarehouseCode", "$top": 1})
        out["connected"] = True
        try:
            info = await sap.get_company_info()
            out["company"] = info.get("CompanyName") or info.get("CompanyDbName")
        except Exception:
            pass
    except Exception as exc:
        out["error"] = str(exc)[:300]
    out["latency_ms"] = int((time.monotonic() - started) * 1000)
    _SAP_HEALTH.update(at=time.monotonic(), data=out)
    return out
