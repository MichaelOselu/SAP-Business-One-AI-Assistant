"""v0.9: banking, profitability, controls, projects, production and batch reports; budgets, dashboards, insights, briefing, data feed."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import budgets as budgets_api, dashboards as dash_api, feed as feed_api, insights as insights_api
from app.core.config import settings
from app.core.store import Store
from app.reports import engine
from app.services import insights, report_service
from tests.helpers import FakeSAP
from tests.report_data import TODAY, build

ANALYST = {"username": "ann", "role": "analyst"}
ACCT = {"username": "fin", "role": "accountant"}
ADMIN = {"username": "root", "role": "admin"}
BUDGETS = ([{"kind": "sales", "dimension": "company", "key": "all", "year": 2026, "month": m, "amount": 60000} for m in range(1, 13)]
           + [{"kind": "sales", "dimension": "salesperson", "key": "1", "year": 2026, "month": m, "amount": 20000} for m in range(1, 13)]
           + [{"kind": "project", "dimension": "project", "key": "P1", "year": 0, "month": 0, "amount": 500}])


def run(c):
    return asyncio.run(c)


def go(rid, params=None, budgets=None, tables=None):
    return run(engine.run(FakeSAP(tables or build()), rid, params or {}, today=TODAY, extra={"budgets": budgets or []}))


def kpi(res, label):
    return next(k["value"] for k in res["kpis"] if k["label"] == label)


def table(res, title):
    return next(t for t in res["tables"] if t["title"] == title)["rows"]


# ---- banking ------------------------------------------------------------
def test_unreconciled_lists_only_open_bank_lines():
    res = go("banking.unreconciled")
    rows = table(res, "Oldest open items")
    assert rows and all(r["account"] in ("1100", "1000") and r["amount"] != 0 for r in rows)
    assert [r["age"] for r in rows] == sorted((r["age"] for r in rows), reverse=True)
    assert kpi(res, "Unreconciled items") == len(rows) or kpi(res, "Unreconciled items") > len(rows)


def test_postdated_cheques_are_all_in_the_future():
    res = go("banking.postdated_cheques", {"lookback": "730"})
    rows = table(res, "Post-dated cheques")
    assert rows and all(r["days"] > 0 for r in rows)
    assert kpi(res, "Post-dated cheques received") == pytest.approx(sum(r["amount"] for r in rows if r["direction"] == "Received"))
    assert kpi(res, "Net cash effect") == pytest.approx(kpi(res, "Post-dated cheques received") - kpi(res, "Post-dated cheques issued"))


def test_payment_run_never_pays_more_than_the_cash():
    res = go("banking.payment_run", {"cash": "20000", "pay_within": "30", "discount_pct": "2", "discount_days": "90"})
    rows = table(res, "Proposed payment run")
    paid = sum(r["amount"] for r in rows if r["decision"] == "Pay now")
    assert paid <= 20000 + 1e-6 and kpi(res, "Proposed to pay") == pytest.approx(paid)
    assert kpi(res, "Cash available") == 20000
    firsts = [r["reason"] for r in rows if r["decision"] != "Offset"]
    assert firsts == sorted(firsts, key=lambda x: {"Overdue": 1, "Discount available": 2, "Due soon": 3}[x])
    assert kpi(res, "Early-payment savings") == pytest.approx(sum(r["saving"] for r in rows if r["decision"] == "Pay now"))
    none = go("banking.payment_run", {"cash": "0"})
    assert kpi(none, "Proposed to pay") == 0


def test_collections_ranked_by_amount_times_days():
    res = go("banking.collections")
    rows = table(res, "Collections worklist")
    assert [r["score"] for r in rows] == sorted((r["score"] for r in rows), reverse=True)
    assert all(r["oldest"] >= 1 and r["action"] for r in rows)
    assert kpi(res, "Total overdue") == pytest.approx(sum(r["overdue"] for r in rows))


# ---- profitability -------------------------------------------------------
@pytest.mark.parametrize("dim", ["salesperson", "branch", "project", "cost_centre"])
def test_margin_dimensions_add_up_to_the_same_total(dim):
    res = go("sales.margin_by_dimension", {"dimension": dim})
    overall = go("sales.overview")
    assert kpi(res, "Net sales") == pytest.approx(kpi(overall, "Net sales"), abs=0.05)
    rows = res["tables"][0]["rows"]
    assert sum(r["net"] for r in rows) == pytest.approx(kpi(res, "Net sales"), abs=0.05)


def test_below_cost_flags_only_real_leaks():
    res = go("sales.below_cost", {"period": "this_year", "mode": "cost"})
    rows = table(res, "Flagged invoice lines")
    assert rows and all(r["cost"] and r["unit"] < r["cost"] for r in rows)
    assert kpi(res, "Loss on those lines") == pytest.approx(sum(r["loss"] for r in rows))
    lst = go("sales.below_cost", {"period": "this_year", "mode": "list", "tolerance": "5"})
    assert all(r["list"] and r["unit"] < r["list"] * 0.95 for r in table(lst, "Flagged invoice lines"))


def test_sales_vs_budget_maths():
    res = go("sales.vs_budget", budgets=BUDGETS)
    ytd, ytd_b = kpi(res, "Sales year to date"), kpi(res, "Budget year to date")
    assert ytd_b == 60000 * TODAY.month
    assert kpi(res, "Attainment") == pytest.approx(round(ytd / ytd_b * 100, 2), abs=0.01)
    assert kpi(res, "Projection (at current attainment)") == pytest.approx(720000 * ytd / ytd_b, rel=1e-3)
    months = table(res, "By month")
    assert sum(r["actual"] or 0 for r in months) == pytest.approx(ytd, abs=0.1)
    sp = go("sales.vs_budget", {"salesperson": "1"}, budgets=BUDGETS)
    assert kpi(sp, "Budget year to date") == 20000 * TODAY.month and kpi(sp, "Sales year to date") < ytd


def test_sales_vs_budget_without_budget_says_so():
    res = go("sales.vs_budget")
    assert not any(k["label"] == "Attainment" for k in res["kpis"])
    assert any("budget" in n.lower() for n in res["notes"])


def test_commission_rules():
    base = go("sales.commission", {"period": "this_year", "default_rate": "2"})
    rows = table(base, "Commission statement")
    assert all(r["commission"] == pytest.approx(r["earn"] * 0.02, abs=0.02) for r in rows)
    custom = go("sales.commission", {"period": "this_year", "default_rate": "2", "rates": "Alice=5"})
    alice = next(r for r in table(custom, "Commission statement") if r["name"] == "Alice")
    assert alice["rate"] == 5 and alice["commission"] == pytest.approx(alice["earn"] * 0.05, abs=0.02)
    paid = go("sales.commission", {"period": "this_year", "basis": "paid"})
    assert kpi(paid, "Commissionable sales") <= kpi(base, "Commissionable sales") + 0.01
    bonus = go("sales.commission", {"period": "this_year", "bonus_rate": "10"}, budgets=BUDGETS)
    assert kpi(bonus, "Commission payable") >= kpi(base, "Commission payable") - 0.01


def test_unbilled_deliveries_only_counts_open_lines():
    res = go("sales.unbilled_deliveries")
    assert kpi(res, "Unbilled deliveries") == 4
    assert kpi(res, "Value waiting to be invoiced") == pytest.approx(sum(r["value"] for r in table(res, "Delivery notes")))
    assert kpi(res, "Value waiting to be invoiced") > 0


def test_otif_sees_late_and_partial_deliveries():
    res = go("sales.otif", {"period": "last_12_months"})
    assert kpi(res, "Orders measured") > 0
    assert kpi(res, "OTIF") < 100 and kpi(res, "OTIF") <= min(kpi(res, "On time"), kpi(res, "In full"))


# ---- controls --------------------------------------------------------------
def test_after_hours_flags_match_the_rule():
    res = go("controls.after_hours", {"start_hour": "7", "end_hour": "19", "weekend": "none", "period": "last_12_months"})
    rows = table(res, "Flagged documents")
    assert rows and all(r["why"].startswith("At ") and (int(r["time"][:2]) < 7 or int(r["time"][:2]) >= 19) for r in rows)
    wk = go("controls.after_hours", {"start_hour": "0", "end_hour": "24", "weekend": "sat_sun", "period": "last_12_months"})
    assert all(r["why"] == "Weekend" for r in table(wk, "Flagged documents"))
    hol = go("controls.after_hours", {"start_hour": "0", "end_hour": "24", "weekend": "none", "holidays": (TODAY - timedelta(days=10)).isoformat(), "period": "last_12_months"})
    assert all(r["why"] == "Holiday" for r in table(hol, "Flagged documents"))


def test_self_approval_finds_the_creator_approvals():
    res = go("controls.self_approval")
    assert kpi(res, "Approval requests") == 12 and kpi(res, "Approved by their own creator") == 4
    assert all(r["user"] in r["approvers"] for r in table(res, "Self-approved requests"))


def test_credit_notes_by_user_totals():
    res = go("controls.credit_notes_by_user", {"period": "last_12_months"})
    rows = table(res, "By user")
    assert kpi(res, "Credit value") == pytest.approx(sum(r["credit_value"] for r in rows))
    assert any(r["user"] == "Carl Clerk" and r["credits"] > 0 for r in rows)


def test_overrides_reports_customers_over_limit():
    res = go("controls.price_and_credit_overrides")
    over = table(res, "Customers over their credit limit")
    assert [r["customer"] for r in over] == ["Big Customer"] and over[0]["excess"] == 4000
    ov = go("controls.price_and_credit_overrides", {"tolerance": "0"})
    assert kpi(ov, "Invoice lines checked") > 0


def test_duplicate_suppliers_finds_shared_bank_account_and_name_twins():
    res = go("controls.duplicate_suppliers")
    rows = table(res, "Possible duplicates")
    assert rows[0]["reason"] == "Same bank account" and "S100" in rows[0]["partners"] and "S200" in rows[0]["partners"]
    assert any(r["reason"].startswith("Same name") and "S400" in r["partners"] for r in rows)


def test_round_and_threshold_flags():
    res = go("controls.round_and_threshold", {"limit": "50000", "band": "5", "round_base": "1000"})
    rows = table(res, "Flagged invoices")
    assert rows and all(("Round" in r["why"]) or ("under limit" in r["why"]) for r in rows)
    assert all(r["total"] % 1000 == 0 for r in rows if "Round" in r["why"])
    assert any("under limit" in r["why"] and 47500 <= r["total"] < 50000 for r in rows) or not any(47500 <= r["total"] < 50000 for r in rows)


def test_master_changes_compares_versions_not_single_rows():
    res = go("controls.master_changes", {"period": "last_12_months"})
    rows = table(res, "Changes")
    fields = {(r["code"], r["field"]): (r["old"], r["new"]) for r in rows}
    assert fields[("S100", "IBAN")] == ("KE00 OLD", "KE00 1111 2222") and fields[("C100", "Credit limit")] == ("50000", "90000")
    assert not any(r["field"] == "Name" for r in rows)                                         # unchanged fields are not reported
    assert kpi(res, "Bank / tax ID changes") == 1


def test_sql_only_report_says_so_when_sap_has_no_such_entity():
    class NoEntity(FakeSAP):
        async def get_all(self, entity, params=None, max_records=None):
            if entity == "BusinessPartnersAudit":
                from app.integrations.sap_service_layer import SAPServiceLayerError
                raise SAPServiceLayerError("Invalid entity", status_code=400)
            return await super().get_all(entity, params, max_records)
    with pytest.raises(engine.ReportError) as e:
        run(engine.run(NoEntity(build()), "controls.master_changes", {}, today=TODAY))
    assert "SQL Server" in str(e.value)


# ---- projects, production, batches -------------------------------------------
def test_project_profitability_uses_budget():
    res = go("projects.profitability", budgets=BUDGETS)
    rows = table(res, "Projects")
    p1 = next(r for r in rows if r["code"] == "P1")
    assert p1["budget"] == 500 and p1["used"] == pytest.approx(p1["cost"] / 500 * 100, abs=0.01) and p1["flag"] == "Over cost budget"
    assert p1["margin"] == pytest.approx(p1["billed"] - p1["cost"], abs=0.02)
    assert go("projects.profitability", {"project": "P2"})["tables"][0]["rows"][0]["code"] == "P2"


def test_production_variance_and_shortages():
    v = go("operations.production_variance")
    assert table(v, "By production order") and kpi(v, "Components issued") != kpi(v, "Components expected")
    s = go("operations.component_shortages")
    comp = table(s, "Short components")
    assert comp and all(c["short"] == pytest.approx(c["need"] - c["onhand"], abs=0.01) and c["short"] > 0 for c in comp)
    assert kpi(s, "Orders that cannot start") > 0


def test_batch_reports():
    e = go("inventory.batch_expiry")
    assert kpi(e, "Expired stock value") > 0 and all(r["days"] <= 90 for r in table(e, "Batches to act on"))
    a = go("inventory.batch_ageing")
    assert kpi(a, "Older than 1 year") <= kpi(a, "Older than 180 days") <= kpi(a, "Stock value in batches")
    t = go("inventory.batch_trace", {"item": "A1", "batch": "B3"})
    assert kpi(t, "Movements") == 5 and kpi(t, "Received from suppliers") == 1 and kpi(t, "Customers supplied") == 2
    missing = go("inventory.batch_trace", {"item": "A1", "batch": "NOPE"})
    assert any("not found" in n for n in missing["notes"])
    with pytest.raises(engine.ReportError):
        go("inventory.batch_trace", {"item": "A1"})                                              # batch is required


def test_quote_in_batch_name_cannot_break_the_filter():
    res = go("inventory.batch_trace", {"item": "A1", "batch": "x' or '1'='1"})
    assert any("not found" in n for n in res["notes"])


# ---- briefing -----------------------------------------------------------------
def test_morning_briefing_has_the_headline_figures():
    ins = [{"ts": "2026-06-29T06:00:00", "title": "Pump price high", "detail": "d"}]
    res = run(engine.run(FakeSAP(build()), "exec.briefing", {}, today=TODAY, extra={"budgets": BUDGETS, "insights": ins}))
    labels = [k["label"] for k in res["kpis"]]
    for want in ("Sales yesterday", "Sales last 7 days", "Sales this month so far", "Month budget attainment", "Cash and bank", "Receivables overdue", "Payables overdue", "Items out of stock with demand"):
        assert want in labels, want
    assert table(res, "What MIKE noticed")[0]["title"] == "Pump price high"


# ---- store ------------------------------------------------------------------------
def test_store_budgets_dashboards_insights_feed():
    s = Store(":memory:")
    run(s.upsert_budgets([dict(kind="sales", dimension="company", key="all", year=2026, month=1, amount=5)], "u"))
    run(s.upsert_budgets([dict(kind="sales", dimension="company", key="all", year=2026, month=1, amount=9)], "u"))
    assert [b["amount"] for b in run(s.list_budgets())] == [9.0]
    assert run(s.add_insight("k1", "sales", "info", "t", "d")) is True and run(s.add_insight("k1", "sales", "info", "t", "d")) is False
    assert len(run(s.list_insights())) == 1
    run(s.mark_insights_seen())
    assert run(s.list_insights(unseen_only=True)) == []
    did = run(s.create_dashboard("ann", "Mine", [{"id": "w"}], shared=False))
    assert [d["id"] for d in run(s.list_dashboards("ann"))] == [did] and run(s.list_dashboards("bob")) == []
    run(s.update_dashboard(did, shared=True))
    assert len(run(s.list_dashboards("bob"))) == 1
    tid = run(s.create_feed_token("pbi", "h", "root"))
    assert run(s.find_feed_token("h"))["id"] == tid and run(s.find_feed_token("x")) is None
    run(s.revoke_feed_token(tid))
    assert run(s.find_feed_token("h")) is None
    run(s.kv_set("a", "1")); run(s.kv_set("a", "2"))
    assert run(s.kv_get("a")) == "2" and run(s.kv_get("zz", "d")) == "d"


# ---- API handlers --------------------------------------------------------------
@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(settings, "REPORT_RESULT_CACHE_SECONDS", 0)
    report_service._results.clear()
    state = SimpleNamespace(store=Store(":memory:"), sap_client=FakeSAP(build()))
    report_service.set_store(state.store)
    req = SimpleNamespace(app=SimpleNamespace(state=state), query_params={}, headers={})
    return state, req


def test_budget_api_validation_and_permissions(env):
    state, req = env
    row = lambda **kw: budgets_api.BudgetRow(**{**dict(kind="sales", dimension="company", key="x", year=2026, month=3, amount=1000), **kw})
    assert run(budgets_api.save_budgets(budgets_api.BudgetIn(rows=[row()]), req, ACCT)) == {"saved": 1}
    stored = run(state.store.list_budgets())
    assert stored[0]["key"] == "all"                                                            # company budgets are normalised
    for bad in (row(month=13), row(amount=-1), row(amount=float("inf")), row(kind="project", dimension="project", key="P1"), row(kind="nope"), row(year=1999)):
        with pytest.raises(HTTPException) as e:
            run(budgets_api.save_budgets(budgets_api.BudgetIn(rows=[bad]), req, ADMIN))
        assert e.value.status_code == 400
    assert run(budgets_api.list_budgets(req, user=ANALYST))["can_edit"] is False
    from app.core import security
    assert not security.has_permission("analyst", security.BUDGETS_MANAGE) and security.has_permission("accountant", security.BUDGETS_MANAGE)


def test_saved_budget_changes_the_report_immediately(env):
    state, req = env
    run(budgets_api.save_budgets(budgets_api.BudgetIn(rows=[budgets_api.BudgetRow(kind="sales", dimension="company", key="all", year=2026, month=m, amount=1000) for m in range(1, 13)]), req, ACCT))
    res = run(report_service.execute(state.sap_client, state.store, ANALYST, "sales.vs_budget", {}))
    assert kpi(res, "Full-year budget") == 12000


def test_every_dashboard_template_resolves_against_real_reports(env):
    state, req = env
    for name in dash_api.TEMPLATES:
        d = run(dash_api.from_template(dash_api.FromTemplate(template=name), req, ANALYST))
        data = run(dash_api.dashboard_data(d["id"], req, user=ANALYST))
        bad = [(w["title"], w["error"]) for w in data["widgets"] if w.get("error") and not w["error"].startswith("Nothing to show")]    # empty charts are fine
        assert not bad, (name, bad)


def test_dashboard_permissions_pin_and_isolation(env):
    state, req = env
    d = run(dash_api.create_dashboard(dash_api.DashIn(name="Mine", widgets=[]), req, ANALYST))
    pin = dash_api.Pin(widget=dash_api.WidgetIn(title="Net sales", report="sales.overview", type="kpi", kpi="Net sales"))
    assert len(run(dash_api.pin(d["id"], pin, req, ANALYST))["widgets"]) == 1
    with pytest.raises(HTTPException) as e:
        run(dash_api.dashboard_data(d["id"], req, user={"username": "bob", "role": "analyst"}))
    assert e.value.status_code == 404                                                           # private to the owner
    with pytest.raises(HTTPException):
        run(dash_api.pin(d["id"], dash_api.Pin(widget=dash_api.WidgetIn(title="x", report="nope.nope", type="chart")), req, ANALYST))
    with pytest.raises(HTTPException):
        run(dash_api.pin(d["id"], dash_api.Pin(widget=dash_api.WidgetIn(title="x", report="sales.overview", type="kpi")), req, ANALYST))   # kpi needs a name
    run(dash_api.update_dashboard(d["id"], dash_api.DashPatch(shared=True), req, ANALYST))
    assert run(dash_api.dashboard_data(d["id"], req, user={"username": "bob", "role": "analyst"}))["widgets"][0]["value"] > 0
    with pytest.raises(HTTPException):
        run(dash_api.delete_dashboard(d["id"], req, {"username": "bob", "role": "analyst"}))      # shared is read-only for others
    data = run(dash_api.dashboard_data(d["id"], req, user=ANALYST))
    run(dash_api.update_dashboard(d["id"], dash_api.DashPatch(widgets=[dash_api.WidgetIn(title="Bad", report="sales.overview", type="kpi", kpi="No such figure")]), req, ANALYST))
    assert run(dash_api.dashboard_data(d["id"], req, user=ANALYST))["widgets"][0]["error"].startswith("Nothing to show")
    assert data["widgets"][0]["label"] == "Net sales"


def test_insight_scan_creates_findings_and_does_not_repeat(env):
    state, req = env
    first = run(insights.scan(state))
    assert first["new"] > 0
    titles = [i["title"] for i in run(state.store.list_insights())]
    assert any("price" in t.lower() or "stop" in t.lower() or "run out" in t.lower() or "owes" in t.lower() for t in titles)
    second = run(insights.scan(state))
    assert second["new"] == 0                                                                    # same findings stay quiet
    out = run(insights_api.list_insights(req, user=ANALYST))
    assert out["unseen"] == len(out["insights"]) > 0 and out["last_scan"]
    run(insights_api.seen(req, user=ANALYST))
    assert run(insights_api.list_insights(req, unseen=True, user=ANALYST))["insights"] == []


def test_maybe_scan_runs_once_a_day(env, monkeypatch):
    state, _ = env
    monkeypatch.setattr(settings, "INSIGHTS_HOUR", 0)
    assert run(insights.maybe_scan(state)) is True and run(insights.maybe_scan(state)) is False
    monkeypatch.setattr(settings, "INSIGHTS_ENABLED", False)
    run(state.store.kv_set("insights_last_scan", "2000-01-01T00:00:00"))
    assert run(insights.maybe_scan(state)) is False


def test_data_feed_token_flow(env):
    state, req = env
    made = run(feed_api.create_token(feed_api.TokenIn(name="Power BI"), req, ADMIN))
    token = made["token"]
    assert token.startswith("mkf_") and token not in str(run(feed_api.list_tokens(req, ADMIN)))     # only a hash is stored
    def call(tok=None, **q):
        r = SimpleNamespace(app=req.app, headers={"x-feed-token": tok} if tok else {}, query_params=q)
        return run(feed_api.feed("sales.by_customer", r, format=q.pop("format", "csv"), table=int(q.pop("table", 0))))
    csv = call(token, period="this_year")
    assert csv.headers["cache-control"] == "no-store" and b"Customer" in csv.body or csv.body
    js = call(token, period="this_year", format="json")
    assert js.status_code == 200 and b"rows" in js.body
    via_query = SimpleNamespace(app=req.app, headers={}, query_params={"token": token, "period": "this_year"})
    assert run(feed_api.feed("sales.by_customer", via_query, format="csv", table=0)).status_code == 200
    for bad in (None, "mkf_wrong"):
        with pytest.raises(HTTPException) as e:
            call(bad)
        assert e.value.status_code == 401
    with pytest.raises(HTTPException) as e:
        call(token, table="9")
    assert e.value.status_code == 400
    run(feed_api.revoke_token(made["id"], req, ADMIN))
    with pytest.raises(HTTPException) as e:
        call(token)
    assert e.value.status_code == 401


def test_feed_rate_limit(env, monkeypatch):
    state, req = env
    from app.core.ratelimit import RateLimiter
    monkeypatch.setattr(feed_api, "_limiter", RateLimiter(2, 60))
    token = run(feed_api.create_token(feed_api.TokenIn(name="x1"), req, ADMIN))["token"]
    r = SimpleNamespace(app=req.app, headers={"x-feed-token": token}, query_params={"period": "this_year"})
    run(feed_api.feed("sales.by_customer", r)); run(feed_api.feed("sales.by_customer", r))
    with pytest.raises(HTTPException) as e:
        run(feed_api.feed("sales.by_customer", r))
    assert e.value.status_code == 429
