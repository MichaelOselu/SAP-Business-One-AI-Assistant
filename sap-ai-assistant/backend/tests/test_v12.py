"""v1.2: 'What MIKE noticed' as a findings report: many checks, amounts, actions, summary, dismiss, export."""
import asyncio
import json
from types import SimpleNamespace

from app.api import insights as api
from app.core.store import Store
from app.reports import engine
from app.services import insight_rules as R, insights
from tests.helpers import FakeSAP
from tests.report_data import TODAY, build

ANALYST = {"username": "ann", "role": "analyst"}
ADMIN = {"username": "root", "role": "admin"}
BUDGETS = [{"kind": "sales", "dimension": "company", "key": "all", "year": 2026, "month": m, "amount": 60000} for m in range(1, 13)]


def run(c):
    return asyncio.run(c)


def go(rid, params=None, tables=None):
    return run(engine.run(FakeSAP(tables or build()), rid, params or {}, today=TODAY, extra={"budgets": BUDGETS, "insights": []}))


def findings(rid=None):
    out = {}
    for r, params, rule, _cat in R.RULES:
        if rid and r != rid:
            continue
        out[r] = list(rule(go(r, params), TODAY))
    return out


def test_there_are_many_checks_and_they_all_point_at_real_reports():
    assert len(R.RULES) >= 50
    assert all(r in engine.REPORTS for r, *_ in R.RULES)
    assert {c for *_, c in R.RULES} <= set(insights.CATEGORIES)


def test_every_check_runs_on_real_report_output_and_findings_are_well_formed():
    allf = findings()
    total = [f for fs in allf.values() for f in fs]
    assert len(total) >= 30 and sum(1 for fs in allf.values() if fs) >= 30
    for key, sev, title, detail, impact, action in total:
        assert key and sev in ("critical", "warning", "info") and title and detail and action
        assert impact is None or impact >= 0
        assert "None" not in title + detail and "nan" not in (title + detail).lower()


def test_checks_are_silent_on_a_healthy_company():
    empty = {k: [] for k in build()}
    for rid, params, rule, _ in R.RULES:
        if rid == "sales.vs_budget":          # no sales at all against a budget really is 0% attainment
            continue
        try:
            res = go(rid, params, tables=empty)
        except engine.ReportError:
            continue
        assert list(rule(res, TODAY)) == [], rid


def test_figures_in_findings_come_from_the_report():
    res = go("sales.below_cost", {"period": "this_month"})
    (key, sev, title, detail, impact, action), = list(R.below_cost(res, TODAY))
    assert impact == next(k["value"] for k in res["kpis"] if k["label"] == "Loss on those lines")
    n = next(k["value"] for k in res["kpis"] if k["label"] == "Lines sold below cost")
    assert title.startswith(f"{n} invoice line")
    res = go("sales.unbilled_deliveries")
    f, = list(R.unbilled(res, TODAY))
    assert "deliveries made more than 30 days ago" in f[2] and f[4] == next(k["value"] for k in res["kpis"] if k["label"] == "Older than 30 days")


def test_scan_stores_amount_and_action_and_summary_is_written_from_the_numbers():
    store = Store(":memory:")
    state = SimpleNamespace(store=store, sap_client=FakeSAP(build()))
    out = run(insights.scan(state))
    assert out["new"] >= 25 and out["total_checks"] == len(R.RULES)
    assert out["checked"] + len(out["errors"]) == len(R.RULES)
    rows = run(store.list_insights(limit=300))
    assert all(r["action"] for r in rows) and any(r["impact"] for r in rows)
    # most urgent first, biggest amount first inside a severity
    sev = [insights.SEVERITY_ORDER[r["severity"]] for r in rows]
    assert sev == sorted(sev)
    crit = [r for r in rows if r["severity"] == "critical"]
    assert [r["impact"] or 0 for r in crit] == sorted((r["impact"] or 0 for r in crit), reverse=True)
    sm = insights.summarise(rows, 30)
    assert str(len(rows)) in sm["headline"] and sm["by_severity"]["critical"] == len(crit)
    assert abs(sm["impact"] - sum(r["impact"] or 0 for r in rows)) < 0.01
    assert run(insights.scan(state))["new"] == 0                           # same week: nothing repeated


def test_a_report_that_cannot_run_is_listed_with_its_reason_and_does_not_stop_the_scan():
    store = Store(":memory:")
    sap = FakeSAP(build())
    state = SimpleNamespace(store=store, sap_client=sap)
    import app.services.insights as ins
    real = ins.report_service.execute

    async def failing(sap_, st, u, rid, params=None, **kw):
        if rid == "finance.trial_balance":
            raise engine.ReportError("Needs SQL Server")
        return await real(sap_, st, u, rid, params, **kw)
    ins.report_service.execute = failing
    try:
        out = run(insights.scan(state))
    finally:
        ins.report_service.execute = real
    assert out["errors"] == [{"report": "finance.trial_balance", "reason": "Needs SQL Server"}] and out["new"] > 10
    last = json.loads(run(store.kv_get("insights_last_result")))
    assert last["errors"][0]["report"] == "finance.trial_balance"


def test_summary_text_for_quiet_and_busy_periods():
    assert "Nothing needs your attention" in insights.summarise([], 30)["headline"]
    rows = [{"severity": "critical", "kind": "Finance", "impact": 5000, "title": "Cash is forecast to go negative"},
            {"severity": "info", "kind": "Sales", "impact": None, "title": "x"}]
    h = insights.summarise(rows, 7)["headline"]
    assert "2 things" in h and "1 critical" in h and "5,000" in h and "Cash is forecast to go negative" in h


def test_api_filters_dismiss_and_csv():
    store = Store(":memory:")
    state = SimpleNamespace(store=store, sap_client=FakeSAP(build()))
    run(insights.scan(state))
    req = SimpleNamespace(app=SimpleNamespace(state=state))
    allr = run(api.list_insights(req, user=ANALYST))
    assert allr["summary"]["total"] == len(allr["insights"]) and allr["total_checks"] == len(R.RULES) and allr["last_result"]
    crit = run(api.list_insights(req, severity="critical", user=ANALYST))
    assert crit["insights"] and all(r["severity"] == "critical" for r in crit["insights"])
    assert crit["summary"]["total"] == allr["summary"]["total"]               # the headline always covers everything
    one = allr["insights"][0]
    assert run(api.dismiss(one["id"], req, False, ANALYST)) == {"ok": True}
    assert one["id"] not in [r["id"] for r in run(api.list_insights(req, user=ANALYST))["insights"]]
    assert one["id"] in [r["id"] for r in run(api.list_insights(req, include_dismissed=True, user=ANALYST))["insights"]]
    run(api.dismiss(one["id"], req, True, ANALYST))
    assert one["id"] in [r["id"] for r in run(api.list_insights(req, user=ANALYST))["insights"]]
    csv_ = run(api.report_csv(req, 30, ANALYST)).body.decode()
    assert csv_.splitlines()[0].startswith("Date,Area,Severity,Finding") and len(csv_.splitlines()) == len(allr["insights"]) + 1


def test_old_databases_get_the_new_insight_columns(tmp_path):
    import sqlite3
    f = tmp_path / "old.db"
    c = sqlite3.connect(f)
    c.executescript("""CREATE TABLE insights (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, ikey TEXT NOT NULL, kind TEXT NOT NULL,
        severity TEXT NOT NULL, title TEXT NOT NULL, detail TEXT, report_id TEXT, params_json TEXT, seen INTEGER NOT NULL DEFAULT 0);""")
    c.commit(); c.close()
    st = Store(str(f))
    assert run(st.add_insight("k", "Sales", "info", "t", "d", impact=10, action="a")) is True
    r = run(st.list_insights())[0]
    assert r["impact"] == 10 and r["action"] == "a" and r["dismissed"] is False
