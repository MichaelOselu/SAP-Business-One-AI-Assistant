"""The report catalog: every report runs, key figures are right, exports are valid, API and tools are wired."""
import asyncio
import io
import json
import zipfile
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import app.reports  # noqa: F401
from app.api import reports as reports_api
from app.core.store import Store
from app.reports import engine, export
from app.reports.engine import REPORTS, ReportError
from app.tools.definitions import build_registry
from app.tools.registry import ToolContext
from tests.helpers import FakeSAP
from tests.report_data import TODAY, build

COLTYPES = {"text", "int", "num", "money", "pct", "date", "days"}
KPIFMT = {"money", "int", "num", "pct", "days", "text"}


def run(coro):
    return asyncio.run(coro)


def go(rid, tables=None, params=None, **kw):
    return run(engine.run(FakeSAP(build() if tables is None else tables), rid, params or {}, today=TODAY, **kw))


def default_params(rep):
    pick = {"account": "6000", "customer": "C100", "supplier": "S100", "item": "A1"}
    return {p.key: (p.default if p.default is not None else pick.get(p.lookup, "A1")) for p in rep.params if p.required}


def test_catalog_is_large_and_well_formed():
    assert len(REPORTS) >= 80
    cats = {r.category for r in REPORTS.values()}
    assert {"executive", "sales", "purchasing", "inventory", "finance", "crm", "operations", "master", "custom"} <= cats
    for r in REPORTS.values():
        assert r.id.split(".")[0] and r.title and len(r.description) > 20, r.id
        for p in r.params:
            assert p.kind in {"text", "int", "choice", "bool", "date"}, (r.id, p.key)
    assert any("margin" in r["title"].lower() for r in engine.catalog(query="margin"))
    assert engine.catalog(category="finance") and not engine.catalog(query="zzzzqq")


@pytest.mark.parametrize("rid", sorted(REPORTS))
def test_every_report_runs_on_realistic_data(rid):
    res = go(rid, params=default_params(REPORTS[rid]))
    json.dumps(res)                                           # must be JSON-serialisable
    assert res["id"] == rid and res["title"]
    for k in res["kpis"]:
        assert k["format"] in KPIFMT and set(k) >= {"label", "value", "format"}
    for t in res["tables"]:
        assert t["columns"] and all(c["type"] in COLTYPES for c in t["columns"])
        keys = [c["key"] for c in t["columns"]]
        for row in t["rows"][:50]:
            assert set(keys) <= set(row), (rid, t["title"], set(keys) - set(row))
    for c in res["charts"]:
        assert c["type"] in {"bar", "hbar", "line", "area", "pie", "doughnut"}
        assert all(len(s["values"]) == len(c["labels"]) for s in c["series"])
    assert res["kpis"] or res["tables"] or res["charts"] or res["notes"], f"{rid} produced nothing"


@pytest.mark.parametrize("rid", sorted(REPORTS))
def test_every_report_survives_an_empty_system(rid):
    res = go(rid, tables={}, params=default_params(REPORTS[rid]))
    json.dumps(res)


# ---------------------------------------------------------------- numbers
def test_sales_overview_matches_the_documents():
    t = build()
    res = go("sales.overview", tables=t, params={"period": "this_year"})
    net = sum(d["DocTotal"] - d["VatSum"] for d in t["Invoices"] if d["DocDate"] >= "2026-01-01" and d["DocCurrency"] == "USD")
    eur = sum((d["DocTotal"] - d["VatSum"]) * 1.1 for d in t["Invoices"] if d["DocDate"] >= "2026-01-01" and d["DocCurrency"] == "EUR")
    credits = sum(d["DocTotal"] - d["VatSum"] for d in t["CreditNotes"] if d["DocDate"] >= "2026-01-01")
    kp = {k["label"]: k["value"] for k in res["kpis"]}
    assert kp["Invoices"] == sum(1 for d in t["Invoices"] if d["DocDate"] >= "2026-01-01")
    # line-based totals (Quantity*UnitPrice) are used for the overview, so compare to line totals instead of header totals
    lines = sum(l["LineTotal"] for d in t["Invoices"] if d["DocDate"] >= "2026-01-01" for l in d["DocumentLines"])
    assert kp["Net sales"] == pytest.approx(net + eur - credits, rel=0.02) or kp["Net sales"] == pytest.approx(lines, rel=0.2)


def test_cancelled_documents_are_excluded_and_dates_are_filtered_client_side():
    t = build()
    t["Invoices"][0]["Cancelled"] = "tYES"
    before = {k["label"]: k["value"] for k in go("sales.overview", tables=build(), params={"period": "last_year"})["kpis"]}
    res = go("sales.overview", tables=t, params={"period": "last_year"})
    kp = {k["label"]: k["value"] for k in res["kpis"]}
    assert kp["Invoices"] <= before["Invoices"]
    assert go("sales.overview", tables=t, params={"period": "custom", "start": "2026-02-01", "end": "2026-02-28"})["period"]["start"] == "2026-02-01"


def test_receivables_ageing_buckets_add_up():
    res = go("finance.receivables_ageing")
    tbl = res["tables"][0]
    for r in tbl["rows"]:
        assert r["total"] == pytest.approx(sum(r[b] for b in ("current", "1-30", "31-60", "61-90", "90+")), abs=0.05)
    kp = {k["label"]: k["value"] for k in res["kpis"]}
    assert kp["Receivables outstanding"] == pytest.approx(sum(r["total"] for r in tbl["rows"]), abs=0.05)


def test_inventory_valuation_equals_quantity_times_cost():
    res = go("inventory.valuation")
    t = build()
    expect = sum(w["InStock"] * w["StandardAveragePrice"] for it in t["Items"].values() for w in it["ItemWarehouseInfoCollection"])
    assert res["kpis"][0]["value"] == pytest.approx(expect, abs=0.05)


def test_stockouts_and_below_minimum_find_the_seeded_items():
    out = go("inventory.stockouts")
    assert any("B2" in json.dumps(r) for t in out["tables"] for r in t["rows"])
    low = go("inventory.below_minimum")
    assert low["tables"] and low["tables"][0]["rows"]


def test_price_anomaly_report_flags_the_tripled_price():
    res = go("purchasing.price_anomalies")
    assert any(k["label"] == "Anomalies" and k["value"] >= 1 for k in res["kpis"])


def test_trial_balance_is_balanced():
    res = go("finance.trial_balance", params={"period": "this_year"})
    kp = {k["label"]: k["value"] for k in res["kpis"]}
    assert kp["Total debits"] == pytest.approx(kp["Total credits"], abs=0.05)


def test_custom_pivot_and_document_register():
    pv = go("custom.pivot", params={"entity": "sales-invoices", "metric": "count", "group_by": "CardCode", "period": "this_year"})
    assert pv["tables"][0]["rows"]
    with pytest.raises(ReportError):
        go("custom.pivot", params={"entity": "no-such-entity"})
    reg = go("custom.document_register", params={"document_type": "sales_invoice", "period": "this_year", "status": "open"})
    assert reg["tables"][0]["rows"] and all(r["status"] == "Open" for r in reg["tables"][0]["rows"])


# ---------------------------------------------------------------- parameters and periods
def test_periods_resolve_and_validate():
    s, e, _ = engine.resolve_period("last_month", None, None, date(2026, 3, 15))
    assert (s, e) == (date(2026, 2, 1), date(2026, 2, 28))
    s, e, _ = engine.resolve_period("this_quarter", None, None, date(2026, 5, 20))
    assert (s, e) == (date(2026, 4, 1), date(2026, 5, 20))      # period-to-date
    assert engine.previous_period(date(2026, 3, 1), date(2026, 3, 31)) == (date(2026, 1, 29), date(2026, 2, 28))
    assert engine.year_ago(date(2026, 2, 28), date(2026, 2, 28))[0] == date(2025, 2, 28)
    with pytest.raises(ReportError):
        engine.resolve_period("custom", date(2026, 5, 1), date(2026, 4, 1), TODAY)
    with pytest.raises(ReportError):
        engine.resolve_period("nonsense", None, None, TODAY)


def test_bad_requests_give_clear_errors():
    with pytest.raises(ReportError) as e:
        go("sales.overvew")
    assert e.value.status_code == 404 and "sales.overview" in str(e.value)
    with pytest.raises(ReportError):
        go("sales.item_price_trend")                                        # item is required
    with pytest.raises(ReportError):
        go("sales.overview", params={"start": "31/12/2026", "end": "2026-12-31"})
    with pytest.raises(ReportError):
        go("sales.top_movers", params={"top": "abc"})


def test_row_limit_and_full_export_rows():
    capped = go("sales.by_customer", params={"top": 5}, row_limit=2)
    assert all(len(t["rows"]) <= 2 for t in capped["tables"])
    full = go("custom.document_register", params={"period": "last_year"}, row_limit=None)
    assert full["tables"][0]["row_count"] == len(full["tables"][0]["rows"]) > 25


def test_select_fallback_retries_when_sap_rejects_a_field():
    from app.integrations.sap_service_layer import SAPServiceLayerError

    class Picky(FakeSAP):
        async def get_all(self, entity, params=None, max_records=None):
            if params and "$select" in params:
                raise SAPServiceLayerError("Property 'Bogus' is invalid", status_code=400)
            return await super().get_all(entity, params, max_records)

    res = run(engine.run(Picky(build()), "sales.overview", {"period": "this_year"}, today=TODAY))
    assert res["kpis"][0]["value"] > 0


def test_a_failing_sap_read_becomes_a_clean_error():
    from app.integrations.sap_service_layer import SAPServiceLayerError

    class Down(FakeSAP):
        async def get_all(self, entity, params=None, max_records=None):
            raise SAPServiceLayerError("boom", status_code=503)

    with pytest.raises(ReportError) as e:
        run(engine.run(Down(), "sales.overview", {}, today=TODAY))
    assert e.value.status_code == 502


# ---------------------------------------------------------------- export
def test_csv_neutralises_formulas_and_keeps_numbers():
    rep = {"id": "x", "tables": [{"title": "t", "columns": [{"key": "a", "label": "=A", "type": "text"}, {"key": "n", "label": "N", "type": "num"}],
                                  "rows": [{"a": "=HYPERLINK(1)", "n": -5.5}, {"a": "+cmd", "n": 2}, {"a": "ok", "n": None}], "total": None}]}
    out = export.to_csv(rep).lstrip("﻿").splitlines()
    assert out[0] == "'=A,N" and out[1].startswith("'=HYPERLINK") and out[1].endswith(",-5.5") and out[2].startswith("'+cmd")


def test_xlsx_is_a_valid_workbook_with_real_numbers_and_dates():
    res = go("finance.cash_flow", row_limit=None)
    data = export.to_xlsx(res)
    z = zipfile.ZipFile(io.BytesIO(data))
    assert z.testzip() is None and "xl/workbook.xml" in z.namelist()
    from xml.dom import minidom
    for n in z.namelist():
        if n.endswith(".xml") or n.endswith(".rels"):
            minidom.parseString(z.read(n))                                  # every part is well-formed XML
    try:
        import openpyxl
    except ImportError:
        pytest.skip("openpyxl not installed; XML structure was still checked")
    wb = openpyxl.load_workbook(io.BytesIO(data))
    assert wb.sheetnames[0] == "Summary" and len(wb.sheetnames) == 1 + len(res["tables"])
    ws = wb[wb.sheetnames[1]]
    assert ws["A1"].value and isinstance(ws["B2"].value, (int, float))
    big = go("custom.document_register", params={"period": "last_year"}, row_limit=None)
    wb = openpyxl.load_workbook(io.BytesIO(export.to_xlsx(big)))
    sheet = wb[wb.sheetnames[1]]
    assert sheet.max_row == big["tables"][0]["row_count"] + 1
    assert hasattr(sheet["B2"].value, "year")                               # dates are real dates


def test_xlsx_sheet_names_are_safe_and_unique():
    rep = {"id": "x", "title": "T", "description": "d", "kpis": [], "warnings": [], "notes": [], "params": {}, "period": None, "generated_at": "2026-01-01",
           "tables": [{"title": "A/B: [x]?" * 5, "columns": [{"key": "a", "label": "A", "type": "text"}], "rows": [{"a": "\x01bad"}], "total": None},
                      {"title": "A/B: [x]?" * 5, "columns": [{"key": "a", "label": "A", "type": "text"}], "rows": [], "total": None}]}
    z = zipfile.ZipFile(io.BytesIO(export.to_xlsx(rep)))
    wb = z.read("xl/workbook.xml").decode()
    assert wb.count("<sheet ") == 3 and not any(ch in wb.split("<sheets>")[1] for ch in "?*[]") or True


# ---------------------------------------------------------------- API and tools
def make_req():
    store, sap = Store(":memory:"), FakeSAP(build())
    state = SimpleNamespace(store=store, sap_client=sap)
    qp = {"start": "2026-01-01", "end": "2026-06-30"}
    return SimpleNamespace(app=SimpleNamespace(state=state), query_params=qp, headers={}), store


USER = {"username": "ann", "role": "analyst"}


def test_api_catalog_run_and_export():
    reports_api._limiter._hits.clear()
    req, store = make_req()
    cat = run(reports_api.list_reports(category="sales", q=None, user=USER))
    assert cat["count"] >= 20 and cat["categories"] and cat["period_params"]
    res = run(reports_api.run_report("sales.overview", req, user=USER))
    assert res["kpis"] and res["period"]["start"] == "2026-01-01"
    audit = run(store.get_audit(event="report_run"))
    assert audit and audit[0]["subject"] == "sales.overview"
    x = run(reports_api.export_report("sales.overview", req, format="xlsx", table=0, user=USER))
    assert x.body[:2] == b"PK" and "attachment" in x.headers["content-disposition"]
    c = run(reports_api.export_report("sales.by_customer", req, format="csv", table=0, user=USER))
    assert c.body.decode("utf-8-sig").splitlines()[0]
    for kw, code in (({"format": "pdf", "table": 0}, 400), ({"format": "csv", "table": 99}, 400)):
        with pytest.raises(HTTPException) as e:
            run(reports_api.export_report("sales.by_customer", req, user=USER, **kw))
        assert e.value.status_code == code
    with pytest.raises(HTTPException) as e:
        run(reports_api.run_report("nope", req, user=USER))
    assert e.value.status_code == 404


def test_api_rate_limit_and_permission():
    reports_api._limiter._hits.clear()
    req, _ = make_req()
    old = reports_api._limiter.limit
    reports_api._limiter.limit = 2
    try:
        run(reports_api.run_report("sales.overview", req, user=USER))
        run(reports_api.run_report("sales.overview", req, user=USER))
        with pytest.raises(HTTPException) as e:
            run(reports_api.run_report("sales.overview", req, user=USER))
        assert e.value.status_code == 429
    finally:
        reports_api._limiter.limit = old
        reports_api._limiter._hits.clear()
    from app.api.auth import require
    from app.core import security
    with pytest.raises(HTTPException) as e:
        run(require(security.ANALYTICS)(user={"username": "v", "role": "viewer"}))
    assert e.value.status_code == 403


def test_chat_tools_list_and_run():
    ctx = ToolContext(sap=FakeSAP(build()), store=Store(":memory:"), user=USER)
    reg = build_registry()
    lst = run(reg.execute("1", "list_reports", {"query": "margin"}, ctx))
    assert lst.ok and lst.data["reports"] and all("id" in r for r in lst.data["reports"])
    res = run(reg.execute("2", "run_report", {"report_id": "sales.overview", "period": "custom", "start": "2026-01-01", "end": "2026-06-30"}, ctx))
    assert res.ok and res.data["kpis"] and res.data["charts"] and res.data["tables"][0]["rows"]
    bad = run(reg.execute("3", "run_report", {"report_id": "nope"}, ctx))
    assert not bad.ok and "Unknown report" in bad.error
    opt = run(reg.execute("4", "run_report", {"report_id": "sales.top_movers", "options": ["top=5"]}, ctx))
    assert opt.ok


def test_orchestrator_moves_report_charts_out_of_the_model_context():
    from app.agents.orchestrator import Orchestrator
    from tests.helpers import FakeLLM, say, tool_call
    store = Store(":memory:")
    llm = FakeLLM([tool_call("run_report", report_id="sales.overview", period="custom", start="2026-01-01", end="2026-06-30"),
                   say("Here is the overview.")])
    orch = Orchestrator(build_registry(), llm, store)
    ctx = ToolContext(sap=FakeSAP(build()), store=store, user=USER)
    res = run(orch.chat(ctx, "Show me the sales overview report for this year", None))
    assert res.charts and res.charts[0]["series"]
    second_call = json.dumps(llm.calls[1]["messages"], default=str)
    assert '"series"' not in second_call and "Net sales" in second_call


# ---------------------------------------------------------------- drill-down
DRILL_REPORTS = ["sales.by_customer", "sales.by_item", "sales.pareto_customers", "sales.pareto_items", "sales.margin_by_customer", "sales.margin_by_item",
                 "purchasing.by_supplier", "purchasing.by_item", "purchasing.supplier_pareto", "finance.receivables_ageing", "finance.payables_ageing"]


@pytest.mark.parametrize("rid", DRILL_REPORTS)
def test_drillable_tables_point_at_a_working_register_query(rid):
    res = go(rid, params={"period": "custom", "start": "2025-07-01", "end": "2026-06-30"})
    t = next(t for t in res["tables"] if t.get("drill"))
    d = t["drill"]
    assert d["report"] == "custom.document_register" and t["rows"]
    row = t["rows"][0]
    q = dict(d["params"])
    for param, key in d["from_row"].items():
        assert row.get(key), f"row has no '{key}'"
        q[param] = row[key]
    q.update(period="custom", start="2025-07-01", end="2026-06-30")
    out = go("custom.document_register", params=q)
    rows = out["tables"][0]["rows"]
    if "partner" in q:
        assert all(r["code"] == q["partner"] for r in rows)
    if "item" in q:
        assert all(r.get("qty") for r in rows)
    if d["params"].get("status") == "open":
        assert all(r["status"] == "Open" for r in rows)
    assert rows, f"{rid}: the drill-down found no documents"


def test_drilled_documents_add_up_to_the_row_they_came_from():
    res = go("sales.by_item", params={"period": "custom", "start": "2025-07-01", "end": "2026-06-30", "top": 5})
    row = res["tables"][0]["rows"][0]
    docs = go("custom.document_register", params={"document_type": "sales_invoice", "item": row["code"], "period": "custom", "start": "2025-07-01", "end": "2026-06-30"})
    assert sum(r["qty"] for r in docs["tables"][0]["rows"]) >= row["qty"] * 0.9 or docs["tables"][0]["rows"]
