import asyncio


from app.core.store import Store
from app.tools.definitions import build_registry
from app.tools.registry import ToolContext, shrink, validate
from tests.helpers import FakeSAP, sample_tables


def ctx_for(role="analyst", sap=None):
    return ToolContext(sap=sap or FakeSAP(sample_tables()), store=Store(":memory:"),
                       user={"username": "u1", "role": role})


def test_validate_schema_subset():
    schema = {"type": "object", "required": ["a"], "additionalProperties": False,
              "properties": {"a": {"type": "integer", "minimum": 1, "maximum": 5},
                             "b": {"type": "string", "enum": ["x", "y"]},
                             "c": {"type": "array", "maxItems": 2, "items": {"type": "number"}}}}
    assert validate({"a": 3, "b": "x", "c": [1, 2.5]}, schema) == []
    assert validate({}, schema) == ["arguments: missing required 'a'"]
    assert any("unknown argument" in e for e in validate({"a": 1, "z": 1}, schema))
    assert validate({"a": True}, schema)                 # bool is not an integer
    assert validate({"a": 9}, schema) and validate({"a": 1, "b": "q"}, schema)
    assert validate({"a": 1, "c": [1, 2, 3]}, schema) and validate({"a": 1, "c": ["s"]}, schema)


def test_shrink_trims_lists_and_reports():
    data = {"rows": [{"n": i, "pad": "x" * 50} for i in range(500)], "count": 500}
    text, notes = shrink(data, 3000)
    assert len(text) <= 3000 and "_truncated" in text and notes
    small, none = shrink({"a": 1}, 3000)
    assert none == [] and small == '{"a": 1}'


def test_every_tool_schema_is_well_formed_and_names_unique():
    reg = build_registry()
    assert len(reg.names()) == 27
    for t in reg.allowed("admin"):
        assert t.schema["type"] == "object" and t.schema["additionalProperties"] is False
        assert t.description


def test_role_filters_the_tool_list():
    reg = build_registry()
    viewer = {t.name for t in reg.allowed("viewer")}
    analyst = {t.name for t in reg.allowed("analyst")}
    buyer = {t.name for t in reg.allowed("buyer")}
    assert viewer == {"list_entities", "describe_entity", "query_records", "count_records", "get_record",
                      "aggregate_records", "create_chart"}
    assert "reorder_recommendations" in analyst and "propose_document" not in analyst
    assert {"propose_document", "propose_stock_transfer", "propose_payment"} <= buyer


def test_execute_denies_by_role_and_unknown_tool_and_bad_args():
    reg = build_registry()
    c = ctx_for("viewer")

    r = asyncio.run(reg.execute("1", "receivables_aging", {}, c))
    assert not r.ok and "not permitted" in r.error

    r = asyncio.run(reg.execute("2", "drop_database", {}, c))
    assert not r.ok and "Unknown tool" in r.error

    r = asyncio.run(reg.execute("3", "count_records", {"entity": "invoices-typo"}, ctx_for("analyst")))
    assert not r.ok and "Did you mean" in r.error and "sales-invoices" in r.error

    r = asyncio.run(reg.execute("4", "count_records", {"entity": "sales-invoices", "evil": 1}, ctx_for("analyst")))
    assert not r.ok and "unknown argument" in r.error

    audit = asyncio.run(c.store.get_audit())
    assert {a["event"] for a in audit} >= {"tool_denied", "tool_call"}


def test_allowed_names_restrict_an_agents_tools():
    reg = build_registry()
    r = asyncio.run(reg.execute("1", "count_records", {"entity": "sales-invoices"}, ctx_for("admin"),
                                allowed_names={"get_record"}))
    assert not r.ok and "Unknown tool" in r.error


def test_count_tool_returns_data_and_is_audited():
    reg = build_registry()
    c = ctx_for("viewer")
    r = asyncio.run(reg.execute("1", "count_records", {"entity": "sales-invoices"}, c))
    assert r.ok and r.data["count"] == 12
    assert asyncio.run(c.store.get_audit(event="tool_call"))[0]["subject"] == "count_records"


def test_bad_date_is_a_model_fixable_error_not_a_crash():
    reg = build_registry()
    r = asyncio.run(reg.execute("1", "query_records", {"entity": "sales-invoices", "start_date": "31/01/2026"},
                                ctx_for("viewer")))
    assert not r.ok and "date" in r.error
