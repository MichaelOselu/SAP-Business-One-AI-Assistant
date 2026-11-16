import pytest

from app.integrations import odata
from app.integrations.odata import QueryError


def test_quote_escapes_single_quotes():
    assert odata.quote("O'Brien") == "'O''Brien'"


def test_injection_attempt_stays_inside_the_string_literal():
    out = odata.condition("CardName", "eq", "x' or CardCode ne 'y")
    assert out == "CardName eq 'x'' or CardCode ne ''y'"


@pytest.mark.parametrize("bad", ["Card Name", "a;b", "1abc", "", "a" * 70, "x)or(1"])
def test_bad_field_names_rejected(bad):
    with pytest.raises(QueryError):
        odata.ident(bad)


def test_numbers_are_unquoted_strings_quoted():
    assert odata.condition("DocTotal", "gt", "1000.50") == "DocTotal gt 1000.50"
    assert odata.condition("CardCode", "eq", "C001") == "CardCode eq 'C001'"


def test_contains_v2_and_v1():
    assert odata.condition("CardName", "contains", "ltd") == "contains(CardName,'ltd')"
    assert (
        odata.condition("CardName", "contains", "ltd", v2=False)
        == "substringof('ltd',CardName)"
    )


def test_unknown_operator_rejected():
    with pytest.raises(QueryError):
        odata.condition("DocTotal", "like", "1")


def test_parse_condition_keeps_spaces_in_value():
    assert odata.parse_condition("CardName eq Acme Ltd") == "CardName eq 'Acme Ltd'"


def test_parse_condition_needs_three_parts():
    with pytest.raises(QueryError):
        odata.parse_condition("DocTotal gt")


def test_date_range():
    assert odata.date_range("DocDate", "2026-01-01", "2026-01-31") == [
        "DocDate ge '2026-01-01'",
        "DocDate le '2026-01-31'",
    ]


def test_orderby():
    assert odata.orderby_clause("DocDate desc, CardCode") == "DocDate desc,CardCode asc"
    with pytest.raises(QueryError):
        odata.orderby_clause("DocDate sideways")


def test_select_validates_each_field():
    assert odata.select_clause("A, B ,C") == "A,B,C"
    with pytest.raises(QueryError):
        odata.select_clause("A,B;drop")


def test_key_literal():
    assert odata.key_literal("123", "int") == "123"
    assert odata.key_literal("C001", "str") == "'C001'"
    with pytest.raises(QueryError):
        odata.key_literal("12a", "int")
    with pytest.raises(QueryError):
        odata.key_literal("C001')/x", "str")
