from datetime import date

import pytest

from app.integrations.odata import QueryError
from app.services import query_service as qs


def test_unknown_entity_is_rejected():
    with pytest.raises(qs.UnknownEntity):
        qs.resolve("not-a-thing")


def test_document_filter_combines_everything():
    e = qs.resolve("sales-invoices")
    flt = qs.build_filter(
        e,
        filters=["DocTotal gt 1000"],
        search="acme",
        status="open",
        include_cancelled=False,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
    )
    assert flt == (
        "DocTotal gt 1000 and (contains(CardCode,'acme') or contains(CardName,'acme'))"
        " and DocumentStatus eq 'bost_Open' and Cancelled eq 'tNO'"
        " and DocDate ge '2026-01-01' and DocDate le '2026-01-31'"
    )


def test_no_conditions_gives_no_filter():
    assert qs.build_filter(qs.resolve("items")) is None


def test_status_on_master_data_is_an_error():
    with pytest.raises(QueryError):
        qs.build_filter(qs.resolve("items"), status="open")


def test_dates_on_entity_without_date_field_is_an_error():
    with pytest.raises(QueryError):
        qs.build_filter(qs.resolve("items"), start_date=date(2026, 1, 1))


def test_reversed_dates_rejected():
    with pytest.raises(QueryError):
        qs.build_filter(
            qs.resolve("sales-orders"),
            start_date=date(2026, 2, 1),
            end_date=date(2026, 1, 1),
        )


def test_search_unsupported_entity():
    with pytest.raises(QueryError):
        qs.build_filter(qs.resolve("currencies"), search="usd")


def test_include_lines_adds_document_lines_once():
    e = qs.resolve("purchase-orders")
    p = qs.build_params(e, include_lines=True)
    assert p["$select"].endswith(",DocumentLines")
    assert p["$select"].count("DocumentLines") == 1


def test_custom_select_overrides_default():
    p = qs.build_params(qs.resolve("items"), select="ItemCode,ItemName")
    assert p["$select"] == "ItemCode,ItemName"


def test_list_records_paging_metadata():
    class FakeSap:
        async def get(self, entity, params=None):
            assert entity == "Orders"
            assert params["$top"] == 2 and params["$skip"] == 4
            return {"value": [{"DocEntry": 1}, {"DocEntry": 2}]}

    import asyncio
    out = asyncio.run(qs.list_records(FakeSap(), "sales-orders", top=2, skip=4))
    assert out["count"] == 2 and out["has_more"] is True and out["next_skip"] == 6
