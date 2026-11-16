"""Run a report with the safety rails: limited concurrency, audit trail, friendly errors."""
import asyncio
import copy
import logging
import time
from datetime import date

import app.reports  # noqa: F401  (registers every report)
from app.core.config import settings
from app.reports import engine

log = logging.getLogger(__name__)
_sem: asyncio.Semaphore | None = None
_sem_loop = None
_results: dict = {}                    # finished reports, reused for REPORT_RESULT_CACHE_SECONDS
_store = None                          # set at start-up so schedules and alerts (which pass no store) can still read budgets


def set_store(store) -> None:
    global _store
    _store = store


def clear_cache() -> None:
    _results.clear()


async def _extra(store) -> dict:
    """Data MIKE itself holds that some reports need: budgets and the latest insights."""
    store = store or _store
    if store is None:
        return {}
    try:
        return {"budgets": await store.list_budgets(), "insights": await store.list_insights(limit=8, days=3, company=settings.SAP_COMPANY_DB or "")}
    except Exception:                                      # reports must still run if MIKE's own data cannot be read
        log.exception("could not load budgets")
        return {}


def _semaphore() -> asyncio.Semaphore:
    global _sem, _sem_loop
    loop = asyncio.get_running_loop()
    if _sem is None or _sem_loop is not loop:                  # one semaphore per event loop (tests run several)
        _sem, _sem_loop = asyncio.Semaphore(max(1, settings.REPORT_CONCURRENCY)), loop
    return _sem


async def execute(sap, store, user: dict | None, report_id: str, params: dict | None = None, *, row_limit: int | None = -1,
                  refresh: bool = False) -> dict:
    """Raises engine.ReportError for bad requests; SAP errors propagate to the global handler."""
    ttl = settings.REPORT_RESULT_CACHE_SECONDS
    key = (report_id, tuple(sorted((k, str(v)) for k, v in (params or {}).items() if v not in (None, ""))), row_limit, date.today().isoformat())
    hit = _results.get(key)
    if hit and not refresh and ttl > 0 and time.monotonic() - hit[0] < ttl:
        result = copy.deepcopy(hit[1])
        result["cached"], result["cache_age_s"] = True, int(time.monotonic() - hit[0])
    else:
        async with _semaphore():
            result = await engine.run(sap, report_id, params, row_limit=row_limit, extra=await _extra(store))
        result["cached"], result["cache_age_s"] = False, 0
        if ttl > 0:
            _results[key] = (time.monotonic(), copy.deepcopy(result))
            if len(_results) > 40:
                for k in sorted(_results, key=lambda k: _results[k][0])[:15]:
                    _results.pop(k, None)
    if store is not None and user is not None:
        try:
            await store.audit(user["username"], "report_run", report_id, {
                "params": result["params"], "rows_read": result["rows_read"], "ms": result["duration_ms"],
                "source": result.get("data_source"), "cached": result["cached"]})
        except Exception:                                  # an audit hiccup must not lose the report
            log.exception("could not audit report run")
    return result
