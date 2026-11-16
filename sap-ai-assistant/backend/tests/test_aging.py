from datetime import date

import pytest

from app.services.aging_service import bucket_documents, bucket_for


@pytest.mark.parametrize(
    "days,expected",
    [(-5, "current"), (0, "current"), (1, "1-30"), (30, "1-30"), (31, "31-60"),
     (60, "31-60"), (61, "61-90"), (90, "61-90"), (91, "90+")],
)
def test_bucket_boundaries(days, expected):
    assert bucket_for(days) == expected


def _inv(code, due, total, paid=0, name="N"):
    return {"CardCode": code, "CardName": name, "DocDueDate": due,
            "DocTotal": total, "PaidToDate": paid}


def test_buckets_and_credit_memo_netting():
    as_of = date(2026, 6, 30)
    invoices = [
        _inv("C1", "2026-06-30", 100),             # current
        _inv("C1", "2026-06-10", 200, 50),         # 20 days -> 150 in 1-30
        _inv("C2", "2026-03-01", 500),             # 121 days -> 90+
    ]
    credits = [_inv("C1", "2026-06-10", 30)]       # nets 1-30 for C1

    out = bucket_documents(invoices, credits, as_of)

    assert out["total_outstanding"] == 720.0
    assert out["buckets"]["current"] == 100.0
    assert out["buckets"]["1-30"] == 120.0
    assert out["buckets"]["90+"] == 500.0
    assert [p["card_code"] for p in out["partners"]] == ["C2", "C1"]  # largest first


def test_fully_paid_and_bad_rows_are_handled():
    out = bucket_documents(
        [_inv("C1", "2026-06-01", 100, 100), {"CardCode": None}, _inv("C3", "garbage", 5)],
        [], date(2026, 6, 30),
    )
    assert out["total_outstanding"] == 0
    assert out["documents_skipped"] == 2
