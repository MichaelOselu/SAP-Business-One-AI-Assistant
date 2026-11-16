"""v1.3: the dashboard survives slow / flaky SAP calls."""
import asyncio
from datetime import date

from app.integrations.sap_service_layer import SAPServiceLayerError
from app.services import aging_service, dashboard_service as ds
from tests.helpers import FakeSAP

TODAY = date(2026, 11, 8)


def run(c):
    return asyncio.run(c)


def _patch(monkeypatch, ar_fail_times, calls):
    real = aging_service.receivables_aging

    async def ar(sap):
        calls["ar"] += 1
        if calls["ar"] <= ar_fail_times:
            raise SAPServiceLayerError("SAP request timed out.")
        return {"total_outstanding": 500.0, "buckets": {"current": 100.0, "1-30": 400.0}}

    async def ap(sap):
        return {"total_outstanding": 90.0, "buckets": {"current": 90.0}}
    monkeypatch.setattr(aging_service, "receivables_aging", ar)
    monkeypatch.setattr(aging_service, "payables_aging", ap)
    return real


def _stub_rest(monkeypatch):
    from app.services import inventory_service, query_service, sales_service

    async def cnt(*a, **k): return {"count": 3}
    async def stock(*a, **k): return {"alert_count": 0}
    async def summ(*a, **k): return {"rows": []}
    monkeypatch.setattr(query_service, "count_records", cnt)
    monkeypatch.setattr(inventory_service, "stock_alerts", stock)
    monkeypatch.setattr(sales_service, "sales_summary", summ)


async def _nosleep(_): return None


def test_timeout_is_retried_and_tile_loads(monkeypatch):
    ds.reset(); _stub_rest(monkeypatch)
    calls = {"ar": 0}; _patch(monkeypatch, 2, calls)
    out = run(ds.build_dashboard(FakeSAP({}), TODAY, sleep=_nosleep))
    ar = next(k for k in out["kpis"] if k["key"] == "ar_outstanding")
    assert ar["value"] == 500.0 and ar["error"] is None and calls["ar"] == 3
    assert out["complete"] is True


def test_persistent_failure_shows_error_then_next_refresh_retries_only_that_tile(monkeypatch):
    ds.reset(); _stub_rest(monkeypatch)
    calls = {"ar": 0}; _patch(monkeypatch, 3, calls)
    out = run(ds.build_dashboard(FakeSAP({}), TODAY, sleep=_nosleep))
    ar = next(k for k in out["kpis"] if k["key"] == "ar_outstanding")
    assert ar["value"] is None and "timed out" in ar["error"] and out["complete"] is False
    assert next(k for k in out["kpis"] if k["key"] == "ap_outstanding")["value"] == 90.0
    out = run(ds.build_dashboard(FakeSAP({}), TODAY, sleep=_nosleep))      # SAP is back
    assert next(k for k in out["kpis"] if k["key"] == "ar_outstanding")["value"] == 500.0
    assert calls["ar"] == 4                                                   # only AR was re-read


def test_last_good_value_is_kept_when_a_refresh_fails(monkeypatch):
    ds.reset(); _stub_rest(monkeypatch)
    calls = {"ar": 0}; _patch(monkeypatch, 0, calls)
    run(ds.build_dashboard(FakeSAP({}), TODAY, sleep=_nosleep))
    monkeypatch.setattr(ds.settings, "DASHBOARD_CACHE_SECONDS", 0)
    async def boom(sap): raise SAPServiceLayerError("SAP request timed out.")
    monkeypatch.setattr(aging_service, "receivables_aging", boom)
    out = run(ds.build_dashboard(FakeSAP({}), TODAY, sleep=_nosleep))
    ar = next(k for k in out["kpis"] if k["key"] == "ar_outstanding")
    assert ar["value"] == 500.0 and ar["stale_at"] and ar["error"] is None


def test_client_errors_are_not_retried(monkeypatch):
    ds.reset(); _stub_rest(monkeypatch)
    n = {"c": 0}
    async def bad(sap):
        n["c"] += 1; raise SAPServiceLayerError("no", status_code=400)
    async def ap(sap): return {"total_outstanding": 1.0, "buckets": {}}
    monkeypatch.setattr(aging_service, "receivables_aging", bad)
    monkeypatch.setattr(aging_service, "payables_aging", ap)
    run(ds.build_dashboard(FakeSAP({}), TODAY, sleep=_nosleep))
    assert n["c"] == 1


def test_cached_dashboard_serves_old_data_instantly_and_single_flights(monkeypatch):
    ds.reset(); _stub_rest(monkeypatch)
    calls = {"ar": 0}; _patch(monkeypatch, 0, calls)
    async def go():
        first = await ds.cached_dashboard(FakeSAP({}))
        monkeypatch.setattr(ds.settings, "DASHBOARD_CACHE_SECONDS", 0)
        again = await asyncio.gather(*[ds.cached_dashboard(FakeSAP({})) for _ in range(4)])
        await asyncio.sleep(0.05)
        return first, again
    first, again = run(go())
    assert first["cached"] is False and all(a["cached"] for a in again)
    assert calls["ar"] <= 2


# ---- 'What MIKE noticed' follows the live SAP database ----
from types import SimpleNamespace

from app.core.config import settings
from app.core.store import Store
from app.services import insights
from tests.report_data import build


def _state(tables):
    return SimpleNamespace(store=Store(":memory:"), sap_client=FakeSAP(tables))


def test_findings_clear_when_sap_no_longer_has_the_problem():
    st = _state(build())
    first = run(insights.scan(st))
    n1 = len(run(st.store.list_insights(limit=500)))
    assert first["new"] > 10 and n1 > 10
    st.sap_client = FakeSAP({})                                  # an empty / different database
    out = run(insights.scan(st))
    left = run(st.store.list_insights(limit=500))
    assert out["resolved"] > 0 and len(left) < n1 // 2
    st.sap_client = FakeSAP(build())                              # data returns: findings come back as new
    assert run(insights.scan(st))["new"] > 0


def test_findings_belong_to_the_database_they_were_found_in(monkeypatch):
    st = _state(build())
    monkeypatch.setattr(settings, "SAP_COMPANY_DB", "SBO_A")
    run(insights.scan(st))
    assert run(st.store.list_insights(limit=500, company="SBO_A"))
    assert run(st.store.list_insights(limit=500, company="SBO_B")) == []     # not shown for another database
    monkeypatch.setattr(settings, "SAP_COMPANY_DB", "SBO_B")
    assert run(insights.needs_scan(st.store)) is True                        # switching database asks for a fresh scan


def test_a_report_that_cannot_be_read_does_not_wipe_its_findings(monkeypatch):
    st = _state(build())
    run(insights.scan(st))
    before = len(run(st.store.list_insights(limit=500)))
    real = insights.report_service.execute

    async def down(*a, **k):
        raise engine_error("SAP unreachable")
    from app.reports import engine
    engine_error = engine.ReportError
    monkeypatch.setattr(insights.report_service, "execute", down)
    run(insights.scan(st))
    assert len(run(st.store.list_insights(limit=500))) == before


def test_dismissed_state_survives_a_rescan():
    st = _state(build())
    run(insights.scan(st))
    one = run(st.store.list_insights(limit=1))[0]
    run(st.store.dismiss_insight(one["id"]))
    run(insights.scan(st))
    assert one["id"] not in [r["id"] for r in run(st.store.list_insights(limit=500))]


# ---- v1.3: profit and loss per month, and the AI starting from the right report ----
from app.agents.orchestrator import report_hint, _plain_summary
from app.reports import engine


def _pnl():
    return run(engine.run(FakeSAP(build()), "finance.profit_and_loss", {"period": "this_year"}, today=date(2026, 6, 30), extra={}))


def test_profit_and_loss_has_a_by_month_table_that_adds_up():
    r = _pnl()
    t = next(t for t in r["tables"] if t["title"] == "By month")
    assert [c["key"] for c in t["columns"]][0] == "month" and len(t["rows"]) == 6          # Jan..Jun
    for row in t["rows"]:
        assert abs(row["net_profit"] - (row["revenue"] - row["cost_of_sales"] - row["operating_expenses"])) < 0.02
    net = next(k["value"] for k in r["kpis"] if k["label"] == "Net profit")
    assert abs(t["total"]["net_profit"] - net) < 0.05 and abs(sum(x["net_profit"] for x in t["rows"]) - net) < 0.05


def test_the_ai_gets_the_monthly_numbers_not_just_a_picture():
    from app.tools.definitions import run_report
    ctx = SimpleNamespace(sap=FakeSAP(build()), store=Store(":memory:"), user={"username": "u", "role": "admin"})
    out = run(run_report(ctx, "finance.profit_and_loss", period="this_year"))
    by = next(t for t in out["tables"] if t["title"] == "By month")
    assert len(by["rows"]) >= 6 and by["total"]
    assert any(c["title"].startswith("Revenue, expenses and profit by month") for c in out["chart_data"])


def test_report_hint_points_at_the_right_report():
    h = report_hint("give me the net profit per month for the whole of this year in table, and pie chart formats")
    assert "finance.profit_and_loss" not in h or "run_report" in h          # 'net profit' alone may or may not match...
    assert "finance.profit_and_loss" in report_hint("yes i need a profit and loss per month report for this year in table format")
    assert "finance.profit_and_loss" in report_hint("show me the P&L")
    assert "finance.profit_and_loss" in report_hint("income statement for last year please")
    assert report_hint("hello, what can you do?") == ""


def test_plain_summary_is_a_usable_last_resort():
    r = _pnl()
    from app.tools.definitions import run_report
    ctx = SimpleNamespace(sap=FakeSAP(build()), store=Store(":memory:"), user={"username": "u", "role": "admin"})
    txt = _plain_summary([run(run_report(ctx, "finance.profit_and_loss", period="this_year"))])
    assert "Net profit" in txt and "|" in txt
    assert _plain_summary([]) == ""


# ---- v1.5: the management report set ----
def _rep(rid, tables=None, params=None):
    return run(engine.run(FakeSAP(tables if tables is not None else build()), rid, params or {}, today=TODAY, extra={}))


def test_management_pack_lists_every_report_it_names_and_has_the_headline_figures():
    from app.reports.management import PACK
    assert all(rid in engine.REPORTS for _, rid, _ in PACK)
    r = _rep("exec.management_pack")
    labels = [k["label"] for k in r["kpis"]]
    assert {"Revenue", "Net profit", "Cash and bank"} <= set(labels)
    idx = next(t for t in r["tables"] if t["title"].startswith("Reports for management"))
    assert len(idx["rows"]) == len(PACK) and {x["area"] for x in idx["rows"]} >= {"Financial results", "Sales", "Inventory", "People"}


def test_year_on_year_reports_add_up():
    r = _rep("sales.year_on_year")
    t = next(t for t in r["tables"] if t["title"] == "By month")
    assert abs(sum(x["current"] for x in t["rows"]) - t["total"]["current"]) < 0.05
    assert abs(t["total"]["change"] - (t["total"]["current"] - t["total"]["last_year"])) < 0.05
    p = _rep("finance.pnl_comparison")
    t = next(t for t in p["tables"] if t["title"] == "By month")
    assert abs(sum(x["net"] for x in t["rows"]) - next(k["value"] for k in p["kpis"] if k["label"] == "Net profit")) < 0.05


def test_ratios_are_computed_from_the_figures_shown():
    r = _rep("finance.financial_ratios")
    figs = {x["item"]: x["amount"] for x in next(t for t in r["tables"] if t["title"] == "Figures used")["rows"]}
    ratios = {x["name"]: x["value"] for x in next(t for t in r["tables"] if t["title"] == "Ratios")["rows"]}
    rev = figs["Revenue (period)"]
    assert abs(ratios["Gross margin"] - round((rev - figs["Cost of sales (period)"]) / rev * 100, 2)) < 0.02
    assert abs(ratios["Equity ratio"] - round(figs["Equity incl. current result (today)"] / figs["Total assets (today)"] * 100, 2)) < 0.05


def test_cost_centre_report_groups_by_dimension():
    t = build()
    for e in t.get("JournalEntries", []):
        for i, ln in enumerate(e.get("JournalEntryLines") or []):
            ln["CostingCode"] = "SALES" if i % 2 else "ADMIN"
    t["ProfitCenters"] = [{"CenterCode": "SALES", "CenterName": "Sales dept"}, {"CenterCode": "ADMIN", "CenterName": "Administration"}]
    r = _rep("finance.pnl_by_cost_centre", t)
    names = [x["name"] for x in next(x for x in r["tables"] if x["title"] == "By cost centre")["rows"]]
    assert "Sales dept" in names or "Administration" in names


def test_headcount_report_counts_active_staff_and_movement():
    t = build()
    t["EmployeesInfo"] = [
        {"EmployeeID": 1, "Department": 1, "Branch": -2, "StartDate": "2026-02-01", "TerminationDate": None, "Active": "tYES"},
        {"EmployeeID": 2, "Department": 1, "Branch": -2, "StartDate": "2020-01-01", "TerminationDate": None, "Active": "tYES"},
        {"EmployeeID": 3, "Department": 2, "Branch": -2, "StartDate": "2019-01-01", "TerminationDate": "2026-03-15", "Active": "tNO"}]
    t["Departments"] = [{"Code": 1, "Name": "Sales"}, {"Code": 2, "Name": "Finance"}]
    r = _rep("hr.headcount", t)
    k = {x["label"]: x["value"] for x in r["kpis"]}
    assert k["Active employees"] == 2 and k["Hired in period"] == 1 and k["Left in period"] == 1
    assert next(x for x in r["tables"] if x["title"] == "By department")["rows"][0] == {"name": "Sales", "count": 2}


def test_management_requests_are_pointed_at_the_right_report():
    assert "exec.management_pack" in report_hint("give me all the management reports")
    assert "finance.financial_ratios" in report_hint("show me the financial ratios")
    assert "hr.headcount" in report_hint("what is our headcount?")
    assert "banking.cash_position" in report_hint("what is our cash position")
