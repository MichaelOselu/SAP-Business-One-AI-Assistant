import json
from datetime import date

from app.analytics.forecasting import forecast_series
from app.llm import providers as p
from app.llm.base import ToolCall, ToolSpec
from app.services import anomaly_service as an, demand_service as ds, inventory_service as inv, sales_service as ss

TOOLS = [ToolSpec("count_records", "Count", {"type": "object", "properties": {}})]
CONVO = [
    {"role": "user", "content": "how many?"},
    {"role": "assistant", "content": "checking", "tool_calls": [ToolCall("t1", "a", {"x": 1}), ToolCall("t2", "b", {})]},
    {"role": "tool", "tool_call_id": "t1", "name": "a", "content": '{"ok":true}', "is_error": False},
    {"role": "tool", "tool_call_id": "t2", "name": "b", "content": '{"ok":false}', "is_error": True},
]


def test_anthropic_conversion_merges_tool_results_into_one_user_turn():
    msgs = p.to_anthropic_messages(CONVO)
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert [b["type"] for b in msgs[1]["content"]] == ["text", "tool_use", "tool_use"]
    results = msgs[2]["content"]
    assert [r["tool_use_id"] for r in results] == ["t1", "t2"] and results[1]["is_error"] is True and "is_error" not in results[0]


def test_anthropic_payload_and_parse():
    payload = p.anthropic_payload("SYS", CONVO[:1], TOOLS, "m", 100, 0.0)
    assert payload["system"] == "SYS" and payload["tools"][0]["input_schema"]["type"] == "object" and payload["temperature"] == 0.0
    assert "tools" not in p.anthropic_payload("S", CONVO[:1], [], "m", 100, None)

    r = p.parse_anthropic({"content": [{"type": "text", "text": "hi "}, {"type": "tool_use", "id": "x", "name": "n", "input": {"a": 1}}],
                           "stop_reason": "tool_use", "usage": {"input_tokens": 3, "output_tokens": 4}})
    assert r.text == "hi" and r.tool_calls[0].arguments == {"a": 1} and r.usage == {"input_tokens": 3, "output_tokens": 4}


def test_openai_conversion_and_parse():
    msgs = p.to_openai_messages("SYS", CONVO)
    assert msgs[0] == {"role": "system", "content": "SYS"}
    assert msgs[2]["tool_calls"][0]["function"]["arguments"] == json.dumps({"x": 1})
    assert [m["role"] for m in msgs[3:]] == ["tool", "tool"]

    official = p.openai_payload("S", CONVO[:1], TOOLS, "m", 100, 0.0, official=True)
    local = p.openai_payload("S", CONVO[:1], TOOLS, "m", 100, 0.0, official=False)
    assert "max_completion_tokens" in official and "temperature" not in official
    assert local["max_tokens"] == 100 and local["temperature"] == 0.0

    r = p.parse_openai({"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "c1", "function": {"name": "n", "arguments": "{\"a\": 2}"}}]}, "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 6}})
    assert r.tool_calls[0].arguments == {"a": 2} and r.usage["output_tokens"] == 6

    bad = p.parse_openai({"choices": [{"message": {"tool_calls": [{"id": "c", "function": {"name": "n", "arguments": "{oops"}}]}}]})
    assert "_unparseable_arguments" in bad.tool_calls[0].arguments


# ---------------- aggregation ----------------
def test_weekly_demand_aggregation_with_credit_memos_and_zero_fill():
    inv_docs = [
        {"DocDate": "2026-01-05", "Cancelled": "tNO", "DocumentLines": [{"ItemCode": "A", "Quantity": 10}, {"ItemCode": "B", "Quantity": 1}]},
        {"DocDate": "2026-01-07", "Cancelled": "tNO", "DocumentLines": [{"ItemCode": "A", "Quantity": 5}]},
        {"DocDate": "2026-01-20", "Cancelled": "tNO", "DocumentLines": [{"ItemCode": "A", "Quantity": 7}]},
        {"DocDate": "2026-01-06", "Cancelled": "tYES", "DocumentLines": [{"ItemCode": "A", "Quantity": 999}]},
    ]
    credits = [{"DocDate": "2026-01-21", "Cancelled": "tNO", "DocumentLines": [{"ItemCode": "A", "Quantity": 2}]}]
    out = ds.aggregate_weekly(inv_docs, credits, date(2026, 1, 5), date(2026, 1, 25))
    assert out["A"] == [15.0, 0.0, 5.0] and out["B"] == [1.0, 0.0, 0.0]


def test_sales_summary_by_customer_item_month():
    inv_docs = [
        {"DocDate": "2026-01-05", "CardCode": "C1", "CardName": "One", "DocTotal": 116.0, "VatSum": 16.0, "Cancelled": "tNO",
         "DocumentLines": [{"ItemCode": "A", "ItemDescription": "Valve", "LineTotal": 100.0, "Quantity": 2}]},
        {"DocDate": "2026-02-05", "CardCode": "C2", "CardName": "Two", "DocTotal": 232.0, "VatSum": 32.0, "Cancelled": "tNO",
         "DocumentLines": [{"ItemCode": "A", "ItemDescription": "Valve", "LineTotal": 200.0, "Quantity": 4}]},
    ]
    credits = [{"DocDate": "2026-02-10", "CardCode": "C2", "CardName": "Two", "DocTotal": 58.0, "VatSum": 8.0, "Cancelled": "tNO",
                "DocumentLines": [{"ItemCode": "A", "LineTotal": 50.0, "Quantity": 1}]}]

    by_c = ss.summarize_sales(inv_docs, credits, "customer")
    assert by_c["total_net_sales"] == 250.0 and by_c["rows"][0]["key"] == "C2" and by_c["rows"][0]["net_sales"] == 150.0
    by_i = ss.summarize_sales(inv_docs, credits, "item")
    assert by_i["rows"][0]["net_sales"] == 250.0 and by_i["rows"][0]["quantity"] == 5.0
    assert [r["key"] for r in ss.summarize_sales(inv_docs, credits, "month")["rows"]] == ["2026-01", "2026-02"]


def test_stock_alerts():
    items = [{"ItemCode": "A", "ItemName": "Valve", "ItemWarehouseInfoCollection": [
        {"WarehouseCode": "W1", "InStock": 2, "MinimalStock": 10, "Committed": 1, "Ordered": 0},
        {"WarehouseCode": "W2", "InStock": 0, "MinimalStock": 0}]}]
    assert inv.build_alerts(items, "below_minimum")[0]["shortfall"] == 8.0
    assert [a["warehouse"] for a in inv.build_alerts(items, "zero")] == ["W2"]
    assert inv.build_alerts(items, "zero", "W1") == []


def test_anomaly_converters():
    docs = [{"DocNum": 7, "DocDate": "2026-01-01", "CardCode": "S", "DocCurrency": "USD", "Cancelled": "tNO",
             "DocumentLines": [{"ItemCode": "A", "Price": 5.0}, {"ItemCode": "B", "UnitPrice": 9.0, "Currency": "EUR"}]},
            {"DocNum": 8, "Cancelled": "tYES", "DocumentLines": [{"ItemCode": "A", "Price": 1}]}]
    lines = an.price_lines_from_docs(docs)
    assert [(l["item_code"], l["price"], l["currency"]) for l in lines] == [("A", 5.0, "USD"), ("B", 9.0, "EUR")]
    jl = an.journal_lines_from_entries([{"JdtNum": 1, "ReferenceDate": "2026-01-01",
                                         "JournalEntryLines": [{"AccountCode": "6000", "Debit": 50, "Credit": 0}]}])
    assert jl[0]["amount"] == 50


def test_forecast_series_feeds_planning_shape():
    r = forecast_series([5.0] * 30)
    assert r["forecast"] == 5.0 and r["sigma"] == 0.0 and r["reliable"]


def test_provider_and_base_url_mismatch_is_explained(monkeypatch):
    import pytest
    from app.core.config import settings
    from app.llm.base import LLMError
    from app.llm.providers import build_provider
    monkeypatch.setattr(settings, "LLM_API_KEY", "k")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "anthropic")
    monkeypatch.setattr(settings, "LLM_BASE_URL", "https://api.groq.com/openai/v1")
    with pytest.raises(LLMError, match="LLM_PROVIDER=openai"):
        build_provider()
