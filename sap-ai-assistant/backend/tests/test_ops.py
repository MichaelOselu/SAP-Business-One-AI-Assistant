"""Production plumbing: config checks, rate limiting, dashboard, diagnostics hints, conversations."""
import asyncio
from datetime import date

import pytest

from app import diagnostics
from app.core.config import Settings
from app.core.ratelimit import RateLimiter
from app.core.store import Store
from app.services import dashboard_service
from tests.helpers import FakeSAP


def test_production_problems_flag_weak_settings():
    weak = Settings(_env_file=None, APP_ENV="production", JWT_SECRET="short", ADMIN_PASSWORD="change-me-now",
                    GEMINI_API_KEY="", SAP_COMPANY_DB="", CORS_ORIGINS="*")
    problems = " ".join(weak.production_problems())
    for word in ("JWT_SECRET", "ADMIN_PASSWORD", "API key", "SAP_COMPANY_DB", "CORS_ORIGINS"):
        assert word in problems
    assert weak.is_production

    good = Settings(_env_file=None, APP_ENV="production", JWT_SECRET="x" * 40, ADMIN_PASSWORD="Str0ng-Passw0rd!",
                    GEMINI_API_KEY="k", SAP_COMPANY_DB="DB", SAP_USERNAME="u", SAP_PASSWORD="p", CORS_ORIGINS="https://a.example")
    assert good.production_problems() == []


def test_rate_limiter_sliding_window():
    rl = RateLimiter(3, 60)
    assert [rl.check("u", now=t) for t in (0, 1, 2)] == [0, 0, 0]
    wait = rl.check("u", now=3)
    assert 55 < wait <= 60                         # blocked until the first hit expires
    assert rl.check("other", now=3) == 0           # per-user
    assert rl.check("u", now=61) == 0              # window slid
    assert RateLimiter(0).check("u") == 0          # disabled


def test_month_start():
    assert dashboard_service.month_start(date(2026, 11, 8), 5) == date(2026, 6, 1)
    assert dashboard_service.month_start(date(2026, 2, 3), 5) == date(2025, 9, 1)
    assert dashboard_service.month_start(date(2026, 2, 3), 0) == date(2026, 2, 1)


def test_dashboard_widgets_fail_independently():
    class Flaky(FakeSAP):
        async def get_all(self, entity, params=None, max_records=None):
            if entity in ("PurchaseInvoices", "PurchaseCreditNotes"):
                raise RuntimeError("boom")
            return await super().get_all(entity, params, max_records)

    sap = Flaky({
        "Orders": [{"DocEntry": 1}], "PurchaseOrders": [{"DocEntry": 1}, {"DocEntry": 2}],
        "Invoices": [{"DocEntry": 1, "DocDate": "2026-10-03", "CardCode": "C1", "CardName": "Acme", "DocTotal": 116.0,
                      "VatSum": 16.0, "PaidToDate": 0, "DocDueDate": "2026-10-20", "Cancelled": "tNO"}],
        "CreditNotes": [], "Items": [],
    })
    dashboard_service.reset()
    out = asyncio.run(dashboard_service.build_dashboard(sap, date(2026, 11, 8)))
    k = {x["key"]: x for x in out["kpis"]}
    assert k["open_sales_orders"]["value"] == 1 and k["open_purchase_orders"]["value"] == 2
    assert k["ar_outstanding"]["value"] == 116.0 and k["ar_overdue"]["value"] == 116.0
    assert k["ap_outstanding"]["value"] is None and "boom" in k["ap_outstanding"]["error"]
    assert "ap" in out["errors"]
    titles = [c["title"] for c in out["charts"]]
    assert "Net sales, last 6 months" in titles and "Receivables by days overdue" in titles


def test_sap_health_reports_connection_and_failure():
    dashboard_service._SAP_HEALTH.update(at=0.0, data=None)
    ok = asyncio.run(dashboard_service.sap_health(FakeSAP({"Warehouses": [{"WarehouseCode": "01"}]}), max_age=0))
    assert ok["connected"] and ok["error"] is None

    class Down(FakeSAP):
        async def get(self, path, params=None):
            raise RuntimeError("connection refused")

    bad = asyncio.run(dashboard_service.sap_health(Down(), max_age=0))
    assert not bad["connected"] and "refused" in bad["error"]
    dashboard_service._SAP_HEALTH.update(at=0.0, data=None)


@pytest.mark.parametrize("err,word", [
    ("SSL: CERTIFICATE_VERIFY_FAILED", "SAP_VERIFY_SSL"),
    ("Cannot reach Service Layer at x", "port"),
    ("SAP login failed. SAP error -304: Invalid company", "SAP_COMPANY_DB"),
    ("SAP login failed. SAP error -1: Invalid password", "SAP_USERNAME"),
    ("SAP returned HTTP 404", "/b1s/"),
])
def test_diagnostic_hints(err, word):
    assert word in diagnostics.hint_for(err)


def test_conversation_delete_and_rename():
    async def go():
        s = Store(":memory:")
        cid = await s.create_conversation("ann", "old")
        await s.add_message(cid, "user", "hi")
        await s.rename_conversation(cid, "New title")
        assert (await s.get_conversation(cid))["title"] == "New title"
        await s.delete_conversation(cid)
        assert await s.get_conversation(cid) is None and await s.get_messages(cid) == []
    asyncio.run(go())


def test_user_enable_disable_rules():
    from app.api import auth
    from tests.test_api_handlers import http_error, make_request, run
    req, store, _ = make_request([])
    admin = {"username": "root", "role": "admin"}
    run(store.create_user("ben", "h", "buyer"))
    assert run(auth.set_user_state("ben", auth.UserState(active=False), req, admin))["active"] is False
    assert run(store.get_user("ben"))["active"] == 0
    assert http_error(auth.set_user_state("root", auth.UserState(active=False), req, admin)).status_code == 409
    assert http_error(auth.set_user_state("nobody", auth.UserState(active=True), req, admin)).status_code == 404
