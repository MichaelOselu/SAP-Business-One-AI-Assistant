"""The SQL Server reader (exercised through SQLite stand-in tables) and the report caches."""
import asyncio

import pytest

from app.core.config import settings
from app.reports import engine, sqlsource as sq
from app.reports.engine import REPORTS, ReportError
from app.services import report_service
from tests.helpers import FakeSAP
from tests.report_data import TODAY, build
from tests.sqlite_sap import source_for


def run(c):
    return asyncio.run(c)


@pytest.fixture
def sql(monkeypatch):
    monkeypatch.setattr(settings, "SQL_SERVER", "testserver")
    monkeypatch.setattr(settings, "REPORT_SOURCE", "auto")
    monkeypatch.setattr(sq, "_source", source_for(build()))
    monkeypatch.setattr(engine, "_sql_down_until", 0.0)
    report_service._results.clear()
    yield sq._source
    report_service._results.clear()


def params_for(rep):
    pick = {"account": "6000", "customer": "C100", "supplier": "S100", "item": "A1"}
    return {p.key: (p.default if p.default is not None else pick.get(p.lookup, "A1")) for p in rep.params if p.required}


def test_filter_parser():
    assert sq.parse_filter("DocDate ge '2026-01-01' and DocDate le '2026-03-31' and Cancelled eq 'tNO'") == [
        ("DocDate", "ge", "2026-01-01"), ("DocDate", "le", "2026-03-31"), ("Cancelled", "eq", "tNO")]
    assert sq.parse_filter("CardCode eq 'O''Brien'") == [("CardCode", "eq", "O'Brien")]
    assert sq.parse_filter("Qty gt 5") == [("Qty", "gt", 5)] and sq.parse_filter(None) == []
    for bad in ("contains(CardName,'x')", "A eq 'x' or B eq 'y'", "A eq"):
        with pytest.raises(sq.Unsupported):
            sq.parse_filter(bad)


def test_documents_come_back_in_service_layer_shape(sql):
    rows = run(sql.fetch("Invoices", {"$select": "DocEntry,DocDate,CardCode,Cancelled,DocumentStatus,DocumentLines",
                                      "$filter": "DocDate ge '2026-06-01' and Cancelled eq 'tNO'"}, 100))
    assert rows and all(r["Cancelled"] == "tNO" and r["DocDate"] >= "2026-06-01" for r in rows)
    assert rows[0]["DocumentStatus"] in ("bost_Open", "bost_Close") and rows[0]["DocumentLines"][0]["ItemCode"]
    no_lines = run(sql.fetch("Invoices", {"$select": "DocEntry,DocDate"}, 5))
    assert len(no_lines) == 5 and "DocumentLines" not in no_lines[0] and set(no_lines[0]) == {"DocEntry", "DocDate"}


def test_cap_and_enum_filters(sql):
    assert len(run(sql.fetch("Invoices", {"$select": "DocEntry"}, 7))) == 7
    op = run(sql.fetch("Invoices", {"$select": "DocEntry,DocumentStatus", "$filter": "DocumentStatus eq 'bost_Open'"}, 1000))
    assert op and {r["DocumentStatus"] for r in op} == {"bost_Open"}
    items = run(sql.fetch("Items", {"$select": "ItemCode,Valid,ItemWarehouseInfoCollection,ItemPrices", "$filter": "Valid eq 'tYES'"}, 100))
    assert items and items[0]["ItemWarehouseInfoCollection"][0]["InStock"] is not None and items[0]["ItemPrices"]


def test_values_are_bound_not_concatenated(sql):
    evil = "x' OR 1=1; DROP TABLE OINV; --"
    assert run(sql.fetch("Invoices", {"$select": "DocEntry", "$filter": f"CardCode eq '{evil.replace(chr(39), chr(39) * 2)}'"}, 10)) == []
    assert run(sql.fetch("Invoices", {"$select": "DocEntry"}, 3))                      # table still there


def test_unknown_things_fall_back_instead_of_failing(sql):
    for entity, q in (("NoSuchEntity", {}), ("Invoices", {"$filter": "Mystery eq 'x'"}), ("Invoices", {"$filter": "A eq 'x' or B eq 'y'"})):
        with pytest.raises(sq.Unsupported):
            run(sql.fetch(entity, q, 5))


@pytest.mark.parametrize("rid", sorted(REPORTS))
def test_every_report_gives_the_same_answer_from_sql_and_from_the_service_layer(rid, sql, monkeypatch):
    rep = REPORTS[rid]
    monkeypatch.setattr(settings, "SQL_SERVER", "")
    a = run(engine.run(FakeSAP(build()), rid, params_for(rep), today=TODAY, row_limit=None))
    monkeypatch.setattr(settings, "SQL_SERVER", "testserver")
    b = run(engine.run(FakeSAP(build()), rid, params_for(rep), today=TODAY, row_limit=None))
    assert [(k["label"], k["value"]) for k in a["kpis"]] == [(k["label"], k["value"]) for k in b["kpis"]], rid
    assert [t["row_count"] for t in a["tables"]] == [t["row_count"] for t in b["tables"]], rid
    assert [t["rows"][:5] for t in a["tables"]] == [t["rows"][:5] for t in b["tables"]], rid
    assert a["data_source"] != "sql" and b["data_source"] in ("sql", "mixed", "cache")


def test_sql_is_used_and_reports_say_so(sql):
    res = run(engine.run(FakeSAP(build()), "sales.overview", {"period": "this_year"}, today=TODAY))
    assert res["data_source"] == "sql" and res["read_ms"] >= 0


def test_when_sql_server_is_down_reports_still_work_with_a_warning(monkeypatch, sql):
    class Dead(sq.SqlSource):
        async def fetch(self, *a, **k):
            raise sq.SqlUnavailable("Cannot connect to SQL Server: timeout")
    monkeypatch.setattr(sq, "_source", Dead())
    res = run(engine.run(FakeSAP(build()), "sales.overview", {"period": "this_year"}, today=TODAY))
    assert res["kpis"][0]["value"] > 0 and res["data_source"] == "service_layer"
    assert any("Service Layer was used" in w for w in res["warnings"])


def test_source_sql_only_mode_errors_instead_of_falling_back(monkeypatch, sql):
    class Dead(sq.SqlSource):
        async def fetch(self, *a, **k):
            raise sq.SqlUnavailable("no server")
    monkeypatch.setattr(sq, "_source", Dead())
    monkeypatch.setattr(settings, "REPORT_SOURCE", "sql")
    with pytest.raises(ReportError) as e:
        run(engine.run(FakeSAP(build()), "sales.overview", {}, today=TODAY))
    assert e.value.status_code == 502


def test_service_layer_only_setting_never_touches_sql(monkeypatch, sql):
    monkeypatch.setattr(settings, "REPORT_SOURCE", "service_layer")
    assert sq.get_source() is None
    assert run(engine.run(FakeSAP(build()), "sales.overview", {}, today=TODAY))["data_source"] == "service_layer"


def test_local_currency_comes_from_sql_when_available(monkeypatch, sql):
    import tests.sqlite_sap as ts
    monkeypatch.setattr(sq, "_source", sq.SqlSource(connect=sql.connect, dialect="sqlite"))
    con = sql.connect().c
    con.execute("UPDATE OADM SET MainCurncy = 'USD'")
    ctx = engine.Ctx(FakeSAP(build()), TODAY, {}, None, None, None)
    assert run(ctx.local_currency()) == "USD"
    assert ts


def test_identical_reads_at_the_same_moment_share_one_query(sql):
    calls = []
    orig = sql.fetch

    async def counting(entity, query, cap):
        calls.append(entity)
        await asyncio.sleep(0.05)
        return await orig(entity, query, cap)
    sql.fetch = counting
    sap = FakeSAP(build())

    async def both():
        c1, c2 = (engine.Ctx(sap, TODAY, {}, None, None, None) for _ in range(2))
        return await asyncio.gather(c1.rows("Warehouses"), c2.rows("Warehouses"))
    a, b = run(both())
    assert a == b and calls.count("Warehouses") == 1


def test_finished_reports_are_cached_and_refresh_bypasses_the_cache(sql, monkeypatch):
    monkeypatch.setattr(settings, "REPORT_RESULT_CACHE_SECONDS", 60)
    report_service._results.clear()
    sap = FakeSAP(build())
    first = run(report_service.execute(sap, None, None, "sales.overview", {"period": "this_year"}))
    second = run(report_service.execute(sap, None, None, "sales.overview", {"period": "this_year"}))
    third = run(report_service.execute(sap, None, None, "sales.overview", {"period": "this_year"}, refresh=True))
    assert not first["cached"] and second["cached"] and not third["cached"]
    second["kpis"].clear()                                                   # callers cannot corrupt the cache
    assert run(report_service.execute(sap, None, None, "sales.overview", {"period": "this_year"}))["kpis"]


def test_selftest_lists_missing_columns(sql):
    r = run(sql.selftest())
    assert r["ok"] and r["entities"]["Invoices"] == "ok"
