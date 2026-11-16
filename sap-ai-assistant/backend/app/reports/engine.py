"""Report engine: registry, parameters, periods, cached SAP reads and the result container.

A report is an async function  fn(ctx, out)  registered with @report(...).  It reads from SAP through
`ctx` (cached, capped, cancelled documents removed, date-filtered) and describes its answer on `out`
(KPIs, tables, charts, notes). Everything is computed here, in Python, from live SAP data: nothing is
stored and no AI is involved, so every figure can be traced back to SAP records.
"""
import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from app.core.config import settings
from app.reports import sqlsource
from app.integrations import odata
from app.integrations.sap_service_layer import SAPServiceLayerError

log = logging.getLogger(__name__)

CATEGORIES = {
    "executive": "Executive",
    "banking": "Banking & cash",
    "sales": "Sales",
    "purchasing": "Purchasing",
    "inventory": "Inventory",
    "finance": "Finance",
    "crm": "CRM & service",
    "hr": "People",
    "operations": "Operations",
    "controls": "Controls & fraud",
    "projects": "Projects",
    "master": "Master data",
    "custom": "Custom",
}
COLUMN_TYPES = {"text", "int", "num", "money", "pct", "date", "days"}
KPI_FORMATS = {"money", "int", "num", "pct", "days", "text"}

PERIODS = (
    ("today", "Today"), ("last_7_days", "Last 7 days"), ("last_30_days", "Last 30 days"),
    ("last_90_days", "Last 90 days"), ("this_month", "This month"), ("last_month", "Last month"),
    ("this_quarter", "This quarter"), ("last_quarter", "Last quarter"), ("this_year", "This year to date"),
    ("last_year", "Last year"), ("last_12_months", "Last 12 months"), ("custom", "Custom dates"),
)


class ReportError(Exception):
    """A bad request (unknown report, bad parameter). Message is safe to show."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


# ----------------------------------------------------------------------
# Registry
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class Param:
    key: str
    label: str
    kind: str = "text"                    # text | int | choice | bool | date
    default: object = None
    choices: tuple = ()                   # ((value, label), ...)
    lookup: str | None = None             # UI hint: customer | supplier | item | warehouse | account
    minimum: int = 1
    maximum: int = 100000
    required: bool = False
    help: str = ""

    def public(self) -> dict:
        return {"key": self.key, "label": self.label, "kind": self.kind, "default": self.default,
                "choices": [list(c) for c in self.choices], "lookup": self.lookup, "required": self.required,
                "minimum": self.minimum, "maximum": self.maximum, "help": self.help}


@dataclass(frozen=True)
class Report:
    id: str
    title: str
    category: str
    description: str
    fn: object
    params: tuple = ()
    period: str | None = None             # None = no period; otherwise the default preset
    tags: tuple = ()

    def public(self) -> dict:
        return {"id": self.id, "title": self.title, "category": self.category,
                "category_label": CATEGORIES[self.category], "description": self.description,
                "period": self.period, "tags": list(self.tags), "params": [p.public() for p in self.params]}


REPORTS: dict[str, Report] = {}


def report(rid, title, category, description, *, params=(), period=None, tags=()):
    """Register a report function. `period` = default preset when the report is date-ranged."""
    assert category in CATEGORIES, category
    assert rid not in REPORTS, f"duplicate report {rid}"

    def deco(fn):
        REPORTS[rid] = Report(rid, title, category, description, fn, tuple(params), period, tuple(tags))
        return fn
    return deco


def catalog(category: str | None = None, query: str | None = None) -> list[dict]:
    words = [w for w in (query or "").lower().split() if w]
    out = []
    for r in REPORTS.values():
        if category and r.category != category:
            continue
        hay = f"{r.id} {r.title} {r.description} {' '.join(r.tags)} {r.category}".lower()
        if words and not all(w in hay for w in words):
            continue
        out.append(r.public())
    return out


# ----------------------------------------------------------------------
# Periods
# ----------------------------------------------------------------------
def _month_start(d: date, back: int = 0) -> date:
    y, m = d.year, d.month - back
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


def _month_end(d: date) -> date:
    return _month_start(d, -1) - timedelta(days=1)


def resolve_period(preset: str | None, start: date | None, end: date | None, today: date) -> tuple[date, date, str]:
    labels = dict(PERIODS)
    preset = preset or "this_year"

    if preset == "custom":
        if not start or not end:
            raise ReportError("Choose both a start and an end date for a custom period.")
        s, e = start, end
    elif preset == "today":
        s = e = today
    elif preset == "last_7_days":
        s, e = today - timedelta(days=6), today
    elif preset == "last_30_days":
        s, e = today - timedelta(days=29), today
    elif preset == "last_90_days":
        s, e = today - timedelta(days=89), today
    elif preset == "this_month":
        s, e = _month_start(today), today
    elif preset == "last_month":
        s = _month_start(today, 1)
        e = _month_end(s)
    elif preset in ("this_quarter", "last_quarter"):
        q0 = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
        if preset == "this_quarter":
            s, e = q0, today
        else:
            s = _month_start(q0, 3)
            e = q0 - timedelta(days=1)
    elif preset == "this_year":
        s, e = date(today.year, 1, 1), today
    elif preset == "last_year":
        s, e = date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    elif preset == "last_12_months":
        s, e = _month_start(today, 11), today
    else:
        raise ReportError(f"Unknown period {preset!r}. Use one of: {', '.join(k for k, _ in PERIODS)}.")

    if s > e:
        raise ReportError("The start date is after the end date.")
    if (e - s).days > 3660:
        raise ReportError("A report period can be at most 10 years.")

    label = f"{s.isoformat()} to {e.isoformat()}" if preset == "custom" else f"{labels[preset]} ({s.isoformat()} to {e.isoformat()})"
    return s, e, label


def previous_period(s: date, e: date) -> tuple[date, date]:
    n = (e - s).days + 1
    return s - timedelta(days=n), s - timedelta(days=1)


def year_ago(s: date, e: date) -> tuple[date, date]:
    def shift(d):
        try:
            return d.replace(year=d.year - 1)
        except ValueError:          # 29 Feb
            return d.replace(year=d.year - 1, day=28)
    return shift(s), shift(e)


# ----------------------------------------------------------------------
# Small maths helpers shared by report modules
# ----------------------------------------------------------------------
def num(v, default=0.0) -> float:
    try:
        f = float(v)
        return default if math.isnan(f) or math.isinf(f) else f
    except (TypeError, ValueError):
        return default


def yes(v) -> bool:
    return str(v).lower() in {"tyes", "yes", "y", "true"}


def parse_date(v) -> date | None:
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def div(a, b, default=None):
    return a / b if b else default


def pct(a, b):
    r = div(a, b)
    return None if r is None else round(r * 100, 2)


def change_pct(now, before):
    return None if not before else round((now - before) / abs(before) * 100, 2)


def r2(v):
    return None if v is None else round(v, 2)


def bucket_key(d: date | str | None, grain: str) -> str:
    d = d if isinstance(d, date) else parse_date(d)
    if d is None:
        return "(no date)"
    if grain == "day":
        return d.isoformat()
    if grain == "week":
        return (d - timedelta(days=d.weekday())).isoformat()
    if grain == "month":
        return d.isoformat()[:7]
    if grain == "quarter":
        return f"{d.year}-Q{(d.month - 1) // 3 + 1}"
    return str(d.year)


def bucket_range(s: date, e: date, grain: str) -> list[str]:
    """Every bucket label between two dates, so charts show empty periods as zero."""
    out, d = [], s
    while d <= e:
        k = bucket_key(d, grain)
        if not out or out[-1] != k:
            out.append(k)
        d += timedelta(days=1 if grain in ("day", "week") else 7)
    k = bucket_key(e, grain)
    if out[-1] != k:
        out.append(k)
    return sorted(set(out))


def group(rows, keyfn):
    g: dict = {}
    for r in rows:
        g.setdefault(keyfn(r), []).append(r)
    return g


def pareto(items: list[dict], value_key: str, a=80.0, b=95.0) -> list[dict]:
    """Adds share_pct, cumulative_pct and abc class (A up to 80 % of the total, B up to 95 %, C the rest)."""
    items = sorted(items, key=lambda r: r[value_key], reverse=True)
    total = sum(max(0.0, r[value_key]) for r in items)
    cum = 0.0
    for r in items:
        before = cum
        cum += max(0.0, r[value_key])
        r["share_pct"] = round(div(r[value_key], total, 0) * 100, 2)
        r["cumulative_pct"] = round(div(cum, total, 0) * 100, 2)
        pre = div(before, total, 0) * 100
        r["abc"] = "A" if pre < a else "B" if pre < b else "C"
    return items


# ----------------------------------------------------------------------
# Result container
# ----------------------------------------------------------------------
@dataclass
class Out:
    kpis: list = field(default_factory=list)
    charts: list = field(default_factory=list)
    tables: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def kpi(self, label, value, fmt="money", *, change=None, hint=None):
        assert fmt in KPI_FORMATS, fmt
        self.kpis.append({"label": label, "value": value, "format": fmt, "change_pct": change, "hint": hint})

    def table(self, title, columns, rows, *, total=None, note=None):
        """columns: [(key, label, type)]. rows: list of dicts. total: optional dict of the same keys."""
        for _, _, t in columns:
            assert t in COLUMN_TYPES, t
        self.tables.append({"title": title, "columns": [{"key": k, "label": l, "type": t} for k, l, t in columns],
                            "rows": rows, "total": total, "note": note, "row_count": len(rows)})

    def drill(self, document_type, *, by="code", param="partner", status=None, period=True, label="Show documents"):
        """Make the rows of the last table clickable: each row opens the documents behind it (custom.document_register).
        `by` is the row key holding the partner/item code; `param` says which register filter it fills."""
        if self.tables:
            params = {"document_type": document_type}
            if status:
                params["status"] = status
            self.tables[-1]["drill"] = {"report": "custom.document_register", "params": params, "from_row": {param: by},
                                        "period": period, "label": label}

    def chart(self, kind, title, labels, series, unit=None):
        """series: {name: [values]}. Skipped when there is nothing to draw."""
        if not labels or not any(any(v for v in vals) for vals in series.values()):
            return
        self.charts.append({"type": kind, "title": title, "labels": [str(x) for x in labels],
                            "series": [{"name": n, "values": [round(num(v), 4) for v in vals]} for n, vals in series.items()],
                            "unit": unit})

    def note(self, text):
        if text and text not in self.notes:
            self.notes.append(text)


def top_chart(out: Out, title, rows, label_key, value_key, *, n=10, kind="hbar", name=None):
    rows = rows[:n]
    out.chart(kind, title, [r.get(label_key) or "(blank)" for r in rows], {name or title: [r[value_key] for r in rows]})


# ----------------------------------------------------------------------
# Context: cached, capped reads from SAP
# ----------------------------------------------------------------------
HEADER_FIELDS = ("DocEntry,DocNum,DocDate,DocDueDate,CardCode,CardName,DocTotal,VatSum,DocCurrency,DocRate,"
                 "Cancelled,CancelStatus,DocumentStatus,SalesPersonCode,PaidToDate,NumAtCard,Comments")


_sql_down_until = 0.0


class Ctx:
    def __init__(self, sap, today: date, params: dict, start: date | None, end: date | None, period_label: str | None):
        self.sap = sap
        self.today = today
        self.p = params
        self.start, self.end, self.period_label = start, end, period_label
        self.warnings: list[str] = []
        self.rows_read = 0
        self.sources: set[str] = set()
        self._local_currency = None
        self.used_sql = self.used_sl = False
        self.read_ms = 0
        self.extra: dict = {}                  # data MIKE itself holds (budgets, insights), supplied by report_service

    # ---- raw reads
    async def _fetch(self, entity: str, query: dict, tag: str) -> list[dict]:
        cache = getattr(self.sap, "_report_cache", None)
        if cache is None:
            cache = {}
            try:
                self.sap._report_cache = cache
            except AttributeError:
                pass
        key = (entity, tuple(sorted(query.items())))
        hit = cache.get(key)
        ttl = settings.REPORT_CACHE_SECONDS
        if hit and time.monotonic() - hit[0] < ttl:
            rows, truncated = hit[1], hit[2]
        else:
            # Several reports (or the same report twice) asking for the same data at once share one read.
            flights = getattr(self.sap, "_report_flights", None)
            if flights is None:
                flights = {}
                try:
                    self.sap._report_flights = flights
                except AttributeError:
                    pass
            task = flights.get(key)
            if task is None:
                async def load():
                    cap = settings.REPORT_MAX_DOCUMENTS
                    got = await self._read_sql(entity, query, cap + 1, tag)
                    if got is None:
                        got = await self._read_service_layer(entity, query, cap, tag)
                    return got[:cap], len(got) > cap
                task = flights[key] = asyncio.ensure_future(load())
            try:
                rows, truncated = await task
            finally:
                if flights.get(key) is task:
                    flights.pop(key, None)
            cache[key] = (time.monotonic(), rows, truncated)
            if len(cache) > 60:                                   # keep memory bounded
                for k in sorted(cache, key=lambda k: cache[k][0])[:20]:
                    cache.pop(k, None)
        self.rows_read += len(rows)
        self.sources.add(entity)
        if truncated:
            self.warnings.append(f"{tag}: only the first {settings.REPORT_MAX_DOCUMENTS:,} records were read, "
                                 "so totals are partial. Narrow the period.")
        return rows

    async def _read_sql(self, entity: str, query: dict, cap: int, tag: str) -> list[dict] | None:
        """Rows from SQL Server, or None when this read should go through the Service Layer instead."""
        src = sqlsource.get_source()
        if src is None or entity not in sqlsource.SPECS:
            return None
        global _sql_down_until
        if time.monotonic() < _sql_down_until:
            if settings.REPORT_SOURCE == "sql":
                raise ReportError("SQL Server is not reachable (REPORT_SOURCE=sql). Check the SQL_* settings.", 502)
            return None
        t0 = time.monotonic()
        try:
            rows = await src.fetch(entity, query, cap)
        except sqlsource.Unsupported as exc:
            log.info("SQL path not used for %s: %s", entity, exc)
            return None
        except sqlsource.SqlUnavailable as exc:
            if settings.REPORT_SOURCE == "sql":
                raise ReportError(str(exc), 502) from exc
            _sql_down_until = time.monotonic() + 60            # do not retry on every read; back to the Service Layer for a minute
            log.warning("%s; using the Service Layer", exc)
            self.warnings.append("SQL Server could not be used, so SAP's Service Layer was used instead (slower). " + str(exc)[:160])
            return None
        self.used_sql = True
        self.read_ms += int((time.monotonic() - t0) * 1000)
        return rows

    async def _read_service_layer(self, entity: str, query: dict, cap: int, tag: str) -> list[dict]:
        t0 = time.monotonic()
        try:
            try:
                rows = await self.sap.get_all(entity, params=dict(query), max_records=cap + 1)
            except SAPServiceLayerError as exc:
                # A field name differs on this SAP patch level: retry with all fields instead of failing the report.
                msg = str(exc).lower()
                if "$select" in query and exc.status_code == 400 and any(w in msg for w in ("property", "invalid", "select", "field")):
                    log.warning("SAP rejected the field list for %s (%s); retrying without $select", entity, exc)
                    retry = {k: v for k, v in query.items() if k != "$select"}
                    rows = await self.sap.get_all(entity, params=retry, max_records=cap + 1)
                else:
                    raise
        except SAPServiceLayerError as exc:
            raise ReportError(f"SAP could not supply {tag}: {exc}", 502) from exc
        self.used_sl = True
        self.read_ms += int((time.monotonic() - t0) * 1000)
        return rows

    async def docs(self, entity: str, *, start: date | None = None, end: date | None = None, lines: bool = False,
                   select: str | None = None, include_cancelled: bool = False, status: str | None = None,
                   date_field: str = "DocDate", filters: list[str] | None = None, tag: str | None = None) -> list[dict]:
        """Marketing documents in a date range. Cancelled documents are dropped unless asked for."""
        parts = []
        if start or end:
            parts += odata.date_range(date_field, start, end)
        if not include_cancelled:
            parts.append("Cancelled eq 'tNO'")
        if status:
            parts.append("DocumentStatus eq " + ("'bost_Open'" if status == "open" else "'bost_Close'"))
        parts += filters or []
        sel = HEADER_FIELDS if select is None else select       # select="" -> let SAP return every field
        if lines and sel and "DocumentLines" not in sel:
            sel += ",DocumentLines"
        query = {"$select": sel} if sel else {}
        if parts:
            query["$filter"] = " and ".join(parts)
        rows = await self._fetch(entity, query, tag or entity)

        # SAP already filtered; filtering again makes the result right even if a filter is ignored.
        out = []
        for d in rows:
            if not include_cancelled and (yes(d.get("Cancelled")) or d.get("CancelStatus") == "csCancellation"):
                continue
            if status and d.get("DocumentStatus") is not None and str(d.get("DocumentStatus")) != ("bost_Open" if status == "open" else "bost_Close"):
                continue
            if (start or end) and d.get(date_field) is not None:       # a $select without the date leaves SAP's own filtering in charge
                dd = parse_date(d.get(date_field))
                if dd is None or (start and dd < start) or (end and dd > end):
                    continue
            out.append(d)
        return out

    async def rows(self, entity: str, select: str | None = None, filter: str | None = None, tag: str | None = None) -> list[dict]:
        query = {}
        if select:
            query["$select"] = select
        if filter:
            query["$filter"] = filter
        return await self._fetch(entity, query, tag or entity)

    async def sql_rows(self, entity: str, select: str | None = None, filter: str | None = None, tag: str | None = None) -> list[dict]:
        """For data that only SQL Server really has (audit logs, batches). Tries the usual route first and, if SAP's Service Layer has
        no such entity, says plainly that direct SQL Server access is needed."""
        try:
            return await self.rows(entity, select=select, filter=filter, tag=tag)
        except ReportError as exc:
            if sqlsource.get_source() is None:
                raise ReportError(f"{tag or entity} can only be read directly from SQL Server, which is not set up yet (docs/sql-server.md).", 400) from exc
            raise

    async def lookup(self, entity: str, key: str, select: str, filter: str | None = None) -> dict:
        """{key value: row} for a master-data entity. Failure to read it is a warning, not an error."""
        try:
            rows = await self.rows(entity, select=select, filter=filter)
        except ReportError as exc:
            self.warnings.append(str(exc))
            return {}
        return {str(r.get(key)): r for r in rows if r.get(key) is not None}

    async def local_currency(self) -> str | None:
        if self._local_currency is None:
            src = sqlsource.get_source()
            if src is not None and time.monotonic() >= _sql_down_until:
                self._local_currency = await src.local_currency() or None
        if self._local_currency is None:
            try:
                info = await self.sap.get_company_info()
                self._local_currency = info.get("LocalCurrency") or info.get("MainCurrency") or ""
            except Exception:
                self._local_currency = ""
        return self._local_currency or None

    async def line_amount_fn(self):
        """Function (doc, line) -> line total in LOCAL currency (foreign-currency documents use the document rate)."""
        local = await self.local_currency()

        def amount(doc, line):
            v = num(line.get("LineTotal"))
            cur = doc.get("DocCurrency")
            if local and cur and cur != local:
                rate = num(doc.get("DocRate"))
                if rate > 0:
                    v *= rate
            return v
        return amount


# ----------------------------------------------------------------------
# Parameters and running
# ----------------------------------------------------------------------
def parse_params(rep: Report, raw: dict | None, today: date) -> tuple[dict, date | None, date | None, str | None]:
    raw = {k: v for k, v in (raw or {}).items() if v not in (None, "")}
    clean: dict = {}

    for p in rep.params:
        v = raw.get(p.key, p.default)
        if v in (None, ""):
            if p.required:
                raise ReportError(f"'{p.label}' is required for this report.")
            clean[p.key] = None
            continue
        if p.kind == "int":
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise ReportError(f"'{p.label}' must be a whole number.") from None
            if not p.minimum <= v <= p.maximum:
                raise ReportError(f"'{p.label}' must be between {p.minimum} and {p.maximum}.")
        elif p.kind == "bool":
            v = str(v).lower() in {"1", "true", "yes", "on"}
        elif p.kind == "choice":
            allowed = {c[0] for c in p.choices}
            if v not in allowed:
                raise ReportError(f"'{p.label}' must be one of: {', '.join(sorted(map(str, allowed)))}.")
        elif p.kind == "date":
            v = parse_date(v)
            if v is None:
                raise ReportError(f"'{p.label}' must be a date (YYYY-MM-DD).")
        else:
            v = str(v).strip()
            if len(v) > 60:
                raise ReportError(f"'{p.label}' is too long.")
            if any(c in v for c in "\n\r\0"):
                raise ReportError(f"'{p.label}' contains invalid characters.")
        clean[p.key] = v

    start = end = label = None
    if rep.period:
        start_in, end_in = parse_date(raw.get("start")), parse_date(raw.get("end"))
        if (raw.get("start") and start_in is None) or (raw.get("end") and end_in is None):
            raise ReportError("Dates must be written YYYY-MM-DD.")
        preset = raw.get("period") or ("custom" if start_in and end_in else rep.period)
        start, end, label = resolve_period(preset, start_in, end_in, today)
    return clean, start, end, label


async def run(sap, report_id: str, raw_params: dict | None = None, *, today: date | None = None,
              row_limit: int | None = -1, extra: dict | None = None) -> dict:
    """Run one report. row_limit=-1 -> REPORT_MAX_ROWS; None -> every row (used by exports)."""
    rep = REPORTS.get(report_id)
    if rep is None:
        import difflib
        close = difflib.get_close_matches(str(report_id), list(REPORTS), n=4, cutoff=0.4)
        raise ReportError(f"Unknown report {report_id!r}." + (f" Did you mean: {', '.join(close)}?" if close else ""), 404)

    today = today or date.today()
    params, start, end, label = parse_params(rep, raw_params, today)
    ctx = Ctx(sap, today, params, start, end, label)
    ctx.extra = extra or {}
    out = Out()

    started = time.monotonic()
    await rep.fn(ctx, out)

    limit = settings.REPORT_MAX_ROWS if row_limit == -1 else row_limit
    for t in out.tables:
        t["row_count"] = len(t["rows"])
        if limit is not None and len(t["rows"]) > limit:
            t["rows"] = t["rows"][:limit]
            t["truncated"] = True

    result = {
        "id": rep.id, "title": rep.title, "category": rep.category, "description": rep.description,
        "period": {"start": start.isoformat(), "end": end.isoformat(), "label": label} if start else None,
        "params": {k: (v.isoformat() if isinstance(v, date) else v) for k, v in params.items() if v is not None},
        "kpis": out.kpis, "charts": out.charts, "tables": out.tables,
        "notes": out.notes, "warnings": list(dict.fromkeys(ctx.warnings)),
        "sources": sorted(ctx.sources), "rows_read": ctx.rows_read,
        "data_source": "sql" if ctx.used_sql and not ctx.used_sl else "service_layer" if ctx.used_sl and not ctx.used_sql else "mixed" if ctx.used_sql else "cache",
        "read_ms": ctx.read_ms,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "duration_ms": int((time.monotonic() - started) * 1000),
    }
    try:
        from app.reports.commentary import highlights
        result["highlights"] = highlights(result)
    except Exception:                                      # commentary is a bonus; never fail a report over it
        log.exception("commentary failed for %s", rep.id)
        result["highlights"] = []
    return result


# Standard period parameters, used by the UI form (every ranged report shares them).
PERIOD_PARAMS = [
    {"key": "period", "label": "Period", "kind": "choice", "choices": [list(p) for p in PERIODS]},
    {"key": "start", "label": "From", "kind": "date"},
    {"key": "end", "label": "To", "kind": "date"},
]


def auto_table(out: Out, title: str, rows: list[dict], *, limit: int | None = None, note: str | None = None):
    """Table from a list of dicts: columns follow the first row's keys, types are guessed from values."""
    if limit:
        rows = rows[:limit]
    if not rows:
        out.table(title, [("note", "Result", "text")], [{"note": "Nothing found."}])
        return
    cols = []
    for k, v in rows[0].items():
        if isinstance(v, bool) or isinstance(v, (dict, list)):
            continue
        t = "text"
        if isinstance(v, int):
            t = "int"
        elif isinstance(v, float):
            t = "num"
        elif isinstance(v, str) and len(v) >= 10 and v[4:5] == "-" and v[7:8] == "-" and parse_date(v):
            t = "date"
        cols.append((k, k.replace("_", " ").capitalize(), t))
    out.table(title, cols, [{k: r.get(k) for k, _, _ in cols} for r in rows], note=note)
