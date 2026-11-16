"""MIKE persona, open-ended questions, aggregation, charts."""
import asyncio

import pytest

from app.agents import grounding
from app.agents.router import addressed_text, expects_company_data, route
from app.core.config import settings
from app.services import aggregate_service
from tests.helpers import FakeSAP, say, tool_call
from tests.test_agents import chat, make


# ---------------- persona + routing ----------------
@pytest.mark.parametrize("msg", ["hi", "Hello!", "Hey Mike", "mike", "Hi Mike, who are you?",
                                 "what can you do", "thanks", "Good morning"])
def test_greetings_and_name_go_to_the_general_agent(msg):
    assert route(msg).agent == "general"


def test_wake_name_is_stripped_before_routing():
    assert addressed_text("Hey Mike, how many open orders?") == "how many open orders?"
    assert addressed_text("Mikey is my cat") == "Mikey is my cat"           # not the assistant's name
    assert route("Hey Mike, how many open sales orders do we have?").agent == "query"
    assert route("Mike, forecast demand for item A1").agent == "prediction"


def test_business_question_is_never_small_talk():
    assert route("hello, how many invoices are overdue?").agent == "query"


def test_off_topic_goes_to_query_agent_which_may_answer_without_tools():
    assert route("tell me a joke about cats").agent == "query"


def test_general_agent_has_no_tools_and_prompt_names_mike():
    from app.agents.profiles import PROFILES, build_system_prompt
    assert PROFILES["general"].tools == frozenset()
    s = build_system_prompt(PROFILES["general"], "ann", "viewer")
    assert settings.ASSISTANT_NAME in s and "Off-topic" in s and "GENERAL KNOWLEDGE" in s


def test_expects_company_data():
    assert expects_company_data("How many invoices are overdue?")
    assert not expects_company_data("What is a goods receipt PO?")
    assert not expects_company_data("How do I post an incoming payment?")
    assert not expects_company_data("tell me a joke")


def test_greeting_runs_without_tools_and_is_labelled_general():
    orch, ctx, llm, _, _ = make([say("Hi, I'm MIKE. I can look things up in SAP.")], role="viewer")
    res = chat(orch, ctx, "Hey Mike")
    assert res.agent == "general" and res.grounding["verdict"] == "general"
    assert llm.calls[0]["tools"] == []
    assert "MIKE" in llm.calls[0]["system"]


def test_general_sap_knowledge_with_figures_is_not_forced_through_repair():
    orch, ctx, llm, _, _ = make([say("A Goods Receipt PO posts stock; SAP B1 10.0 labels it under Inventory.")])
    res = chat(orch, ctx, "What is a goods receipt PO?")
    assert not res.repaired and res.grounding["verdict"] == "general" and len(llm.calls) == 1


def test_company_figures_without_any_tool_call_are_still_flagged():
    orch, ctx, llm, _, _ = make([say("We have 250 overdue invoices."), say("I need to check SAP first.")])
    res = chat(orch, ctx, "How many invoices are overdue?")
    assert res.repaired and "250" in llm.calls[1]["messages"][-1]["content"]


# ---------------- aggregation ----------------
ROWS = [
    {"CardName": "A", "DocTotal": 100, "DocDate": "2026-01-05"},
    {"CardName": "A", "DocTotal": 300, "DocDate": "2026-01-20"},
    {"CardName": "B", "DocTotal": 50, "DocDate": "2026-02-02"},
    {"CardName": "B", "DocTotal": "x", "DocDate": "2026-02-03"},
]


def test_compute_sum_avg_count_and_buckets():
    r = aggregate_service.compute(ROWS, metric="sum", field="DocTotal", group_by="CardName",
                                  bucket=None, top=10, descending=True)
    assert [(g["group"], g["value"]) for g in r["groups"]] == [("A", 400.0), ("B", 50.0)]
    assert r["overall"] == 450.0 and r["rows_without_value"] == 1

    r = aggregate_service.compute(ROWS, metric="avg", field="DocTotal", group_by="DocDate",
                                  bucket="month", top=10, descending=True)
    assert [(g["group"], g["value"]) for g in r["groups"]] == [("2026-01", 200.0), ("2026-02", 50.0)]

    r = aggregate_service.compute(ROWS, metric="count", field=None, group_by="CardName",
                                  bucket=None, top=1, descending=True)
    assert r["groups"][0]["value"] == 2.0 and r["group_count"] == 2


def test_quarter_and_year_buckets():
    assert aggregate_service.bucket_label("2026-05-09", "quarter") == "2026-Q2"
    assert aggregate_service.bucket_label("2026-05-09", "year") == "2026"
    assert aggregate_service.bucket_label(None, "month") == "(blank)"


def test_flatten_lines_keeps_header_fields():
    docs = [{"DocEntry": 1, "CardCode": "C1", "DocumentLines": [{"ItemCode": "A", "Quantity": 2}, {"ItemCode": "B", "Quantity": 3}]}]
    assert aggregate_service.flatten_lines(docs) == [
        {"DocEntry": 1, "CardCode": "C1", "ItemCode": "A", "Quantity": 2},
        {"DocEntry": 1, "CardCode": "C1", "ItemCode": "B", "Quantity": 3}]


def test_aggregate_end_to_end_and_validation():
    sap = FakeSAP({"PurchaseOrders": ROWS})
    out = asyncio.run(aggregate_service.aggregate(sap, "purchase-orders", metric="sum", field="DocTotal", group_by="CardName"))
    assert out["groups"][0] == {"group": "A", "value": 400.0, "rows": 2} and not out["truncated"]

    from app.integrations.odata import QueryError
    for bad in ({"metric": "sum"}, {"metric": "median", "field": "x"}, {"metric": "count", "bucket": "month"},
                {"metric": "sum", "field": "bad field!"}):
        with pytest.raises(QueryError):
            asyncio.run(aggregate_service.aggregate(sap, "purchase-orders", **bad))
    with pytest.raises(QueryError):
        asyncio.run(aggregate_service.aggregate(sap, "business-partners", metric="count", use_lines=True))


def test_aggregate_flags_truncation(monkeypatch):
    monkeypatch.setattr(settings, "AGGREGATE_MAX_RECORDS", 2)
    sap = FakeSAP({"PurchaseOrders": ROWS})
    out = asyncio.run(aggregate_service.aggregate(sap, "purchase-orders", metric="count"))
    assert out["truncated"] and out["documents_read"] == 2 and "partial" in out["note"]


def test_describe_entity_lists_fields():
    sap = FakeSAP({"Items": [{"ItemCode": "A1", "ItemPrices": [1], "QuantityOnStock": 5.5, "Valid": None}]})
    out = asyncio.run(aggregate_service.describe_entity(sap, "items"))
    names = {f["name"]: f for f in out["fields"]}
    assert names["ItemCode"]["example"] == "A1" and names["ItemPrices"]["type"] == "list"


# ---------------- charts ----------------
GOOD = dict(chart_type="bar", title="Sales by customer", labels=["A", "B"],
            series=[{"name": "Net sales", "values": [1200.5, 800.25]}])


def test_chart_rejected_without_retrieved_data():
    assert "No SAP data" in grounding.check_chart_args(GOOD, [])


def test_chart_values_must_come_from_data():
    data = [{"groups": [{"group": "A", "value": 1200.5}, {"group": "B", "value": 800.25}]}]
    assert grounding.check_chart_args(GOOD, data) is None
    fake = {**GOOD, "series": [{"name": "x", "values": [1200.5, 999.99]}]}
    msg = grounding.check_chart_args(fake, data)
    assert msg and "999.99" in msg and "1200.5" not in msg


def test_chart_end_to_end_with_grounding_and_retry():
    data_call = tool_call("count_records", entity="sales-invoices")      # -> count: 12
    bad = tool_call("create_chart", chart_type="bar", title="Invoices", labels=["Total", "Other"],
                    series=[{"name": "n", "values": [12, 777]}])
    good = tool_call("create_chart", chart_type="doughnut", title="Invoices", labels=["Total"],
                     series=[{"name": "n", "values": [12]}])
    orch, ctx, llm, _, _ = make([data_call, bad, good, say("There are 12 invoices; see the chart.")])
    res = chat(orch, ctx, "Show me a chart of how many invoices we have")
    assert len(res.charts) == 1 and res.charts[0]["type"] == "doughnut"
    rejected = [e for e in res.evidence if e["tool"] == "create_chart" and not e["ok"]]
    assert rejected and "777" in rejected[0]["summary"]
    assert res.grounding["verdict"] == "verified"


def test_chart_shape_errors():
    from app.tools.definitions import create_chart
    from app.tools.registry import ToolError
    ctx = None
    run = lambda **kw: asyncio.run(create_chart(ctx, **kw))
    with pytest.raises(ToolError):
        run(chart_type="bar", title="t", labels=["a", "b"], series=[{"name": "s", "values": [1]}])
    with pytest.raises(ToolError):
        run(chart_type="pie", title="t", labels=["a", "b"], series=[{"name": "s", "values": [1, -2]}])
    with pytest.raises(ToolError):
        run(chart_type="pie", title="t", labels=["a"], series=[{"name": "s", "values": [1]}, {"name": "u", "values": [2]}])
    ok = run(chart_type="line", title="t", labels=["a", "b"], series=[{"name": "s", "values": [1, 2]}], unit="USD")
    assert ok["chart"]["unit"] == "USD" and ok["chart"]["labels"] == ["a", "b"]
