"""Gemini provider: wire format, schema clean-up, thought signatures, Groq fallback."""
import asyncio

import pytest

from app.core.config import settings
from app.llm import providers
from app.llm.base import LLMError, LLMResponse, ToolCall, ToolSpec
from app.llm.providers import (FallbackProvider, build_provider, gemini_payload, gemini_schema,
                               parse_gemini, to_gemini_contents)


def test_schema_is_reduced_to_what_gemini_accepts():
    out = gemini_schema({
        "type": "object", "additionalProperties": False, "required": ["a"],
        "properties": {
            "a": {"type": "string", "maxLength": 20, "pattern": "^x", "format": "date", "default": "z", "enum": ["p", "q"]},
            "b": {"type": ["integer", "null"], "minimum": 1},
            "c": {"type": "array", "items": {"type": "object", "properties": {"d": {"type": "number"}}, "additionalProperties": False}},
        }})
    assert out["type"] == "OBJECT" and "additionalProperties" not in out
    a = out["properties"]["a"]
    assert a == {"type": "STRING", "maxLength": 20, "enum": ["p", "q"]}
    assert out["properties"]["b"] == {"type": "INTEGER", "nullable": True, "minimum": 1}
    assert out["properties"]["c"]["items"]["properties"]["d"]["type"] == "NUMBER"
    assert "additionalProperties" not in out["properties"]["c"]["items"]


def test_real_tool_schemas_convert_cleanly():
    from app.tools.definitions import registry
    for spec in registry.specs_for("admin"):
        decl = gemini_schema(spec.input_schema)
        flat = str(decl)
        for bad in ("additionalProperties", "'default'", "'pattern'", "'format'"):
            assert bad not in flat, (spec.name, bad)


def test_payload_shape_and_parameterless_tool():
    tools = [ToolSpec("ping", "no args", {"type": "object", "properties": {}}),
             ToolSpec("find", "with args", {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]})]
    p = gemini_payload("SYS", [{"role": "user", "content": "hi"}], tools, "m", 100, 0.0)
    assert p["systemInstruction"]["parts"][0]["text"] == "SYS"
    assert p["generationConfig"] == {"maxOutputTokens": 100, "temperature": 0.0}
    decls = p["tools"][0]["functionDeclarations"]
    assert "parameters" not in decls[0] and decls[1]["parameters"]["required"] == ["q"]
    assert "tools" not in gemini_payload("S", [], [], "m", 1, None)


def test_tool_round_trip_contents_and_signature():
    calls = [ToolCall("a", "count_records", {"entity": "x"}, {"thoughtSignature": "SIG"}), ToolCall("b", "get_record", {"k": 1})]
    msgs = [
        {"role": "user", "content": "how many?"},
        {"role": "assistant", "content": "", "tool_calls": calls},
        {"role": "tool", "tool_call_id": "a", "name": "count_records", "content": '{"ok": true, "data": {"count": 5}}'},
        {"role": "tool", "tool_call_id": "b", "name": "get_record", "content": "plain text", "is_error": True},
    ]
    c = to_gemini_contents(msgs)
    assert [x["role"] for x in c] == ["user", "model", "user"]
    assert c[1]["parts"][0] == {"functionCall": {"name": "count_records", "args": {"entity": "x"}}, "thoughtSignature": "SIG"}
    assert "thoughtSignature" not in c[1]["parts"][1]
    resp = c[2]["parts"]
    assert len(resp) == 2 and resp[0]["functionResponse"]["response"]["ok"] is True
    assert resp[1]["functionResponse"]["response"] == {"error": {"result": "plain text"}}
    assert "id" not in resp[0]["functionResponse"]

    with pytest.raises(LLMError):
        to_gemini_contents([{"role": "tool", "tool_call_id": "x", "content": "{}"}])


def test_parse_text_call_signature_and_thoughts():
    data = {"candidates": [{"finishReason": "STOP", "content": {"parts": [
        {"text": "thinking...", "thought": True},
        {"text": "Checking. "},
        {"functionCall": {"name": "count_records", "args": {"entity": "orders"}}, "thoughtSignature": "S1"}]}}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 4}}
    r = parse_gemini(data)
    assert r.text == "Checking." and r.usage == {"input_tokens": 10, "output_tokens": 4}
    tc = r.tool_calls[0]
    assert tc.name == "count_records" and tc.arguments == {"entity": "orders"} and tc.extra == {"thoughtSignature": "S1"} and tc.id


def test_parse_blocked_or_empty_is_a_clear_error():
    with pytest.raises(LLMError, match="blocked: SAFETY"):
        parse_gemini({"promptFeedback": {"blockReason": "SAFETY"}})
    assert parse_gemini({"candidates": [{"finishReason": "MAX_TOKENS", "content": {}}]}).text == ""


def test_gemini_request_uses_header_not_url(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "SECRETKEY")
    monkeypatch.setattr(settings, "GEMINI_MODEL", "gemini-test")
    seen = {}

    async def fake_post(self, url, headers, payload):
        seen.update(url=url, headers=headers)
        return {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}

    monkeypatch.setattr(providers._HTTPProvider, "_post", fake_post)
    r = asyncio.run(providers.GeminiProvider().complete("s", [{"role": "user", "content": "x"}], []))
    assert r.text == "ok"
    assert "SECRETKEY" not in seen["url"] and seen["headers"]["x-goog-api-key"] == "SECRETKEY"
    assert seen["url"].endswith("/gemini-test:generateContent")


# ---------------- fallback ----------------
class Stub:
    def __init__(self, name, fail=False):
        self.name, self.model, self.fail, self.calls = name, name + "-model", fail, 0

    async def complete(self, system, messages, tools):
        self.calls += 1
        if self.fail:
            raise LLMError(f"{self.name} down")
        return LLMResponse(text=f"from {self.name}")

    async def aclose(self):
        pass


def test_fallback_used_then_primary_skipped_during_cooldown():
    g, q = Stub("gemini", fail=True), Stub("groq")
    fb = FallbackProvider(g, q, cooldown=60)
    assert asyncio.run(fb.complete("s", [], [])).text == "from groq"
    assert fb.last_provider == "groq" and fb.last_model == "groq-model"
    asyncio.run(fb.complete("s", [], []))
    assert g.calls == 1 and q.calls == 2           # no repeated retry delay on every question

    fb._skip_until = 0                              # cool-down over; primary recovered
    g.fail = False
    assert asyncio.run(fb.complete("s", [], [])).text == "from gemini" and fb.last_provider == "gemini"


def test_fallback_both_fail_reports_both():
    fb = FallbackProvider(Stub("gemini", True), Stub("groq", True))
    with pytest.raises(LLMError) as e:
        asyncio.run(fb.complete("s", [], []))
    assert "gemini down" in str(e.value) and "groq down" in str(e.value)


def test_primary_not_skipped_error_when_no_fallback_attempt_needed():
    fb = FallbackProvider(Stub("gemini"), Stub("groq", True))
    assert asyncio.run(fb.complete("s", [], [])).text == "from gemini"


# ---------------- factory ----------------
def test_factory(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        build_provider()
    assert not settings.llm_configured

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "g")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    assert isinstance(build_provider(), providers.GeminiProvider) and not settings.llm_has_fallback

    monkeypatch.setattr(settings, "GROQ_API_KEY", "q")
    fb = build_provider()
    assert isinstance(fb, FallbackProvider) and isinstance(fb.fallback, providers.OpenAICompatibleProvider)
    assert fb.fallback.api_key == "q" and fb.fallback.base_url.endswith("/openai/v1") and settings.llm_has_fallback
    assert settings.llm_configured and settings.active_llm_model == settings.GEMINI_MODEL


def test_malformed_function_call_triggers_fallback_instead_of_empty_answer():
    with pytest.raises(LLMError, match="MALFORMED_FUNCTION_CALL"):
        parse_gemini({"candidates": [{"finishReason": "MALFORMED_FUNCTION_CALL"}]})


# ---------------- rate limits and prompt size ----------------
class FakeResp:
    def __init__(self, status, text="", headers=None):
        self.status_code, self.text, self.headers = status, text, headers or {}

    def json(self):
        import json
        return json.loads(self.text)


def test_retry_after_parsing():
    from app.llm.providers import retry_after_seconds
    assert retry_after_seconds(FakeResp(429, headers={"retry-after": "3"}), "x", 1.5) == 3.5
    assert abs(retry_after_seconds(FakeResp(429), "Please try again in 9.615s. Need more", 1.5) - 10.115) < 1e-6
    assert retry_after_seconds(FakeResp(429), "try again in 1m2.5s", 1.5) == 63.0
    assert retry_after_seconds(FakeResp(429), "nothing useful", 1.5) == 1.5


def test_429_waits_the_requested_time_then_succeeds(monkeypatch):
    sleeps, replies = [], [FakeResp(429, '{"error": {"message": "try again in 2s"}}'), FakeResp(200, '{"ok": 1}')]

    class Http:
        async def post(self, *a, **k):
            return replies.pop(0)

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(providers.asyncio, "sleep", fake_sleep)
    p = providers._HTTPProvider("m"); p.http = Http()
    assert asyncio.run(p._post("u", {}, {})) == {"ok": 1} and sleeps == [2.5]


def test_long_429_waits_are_not_waited_out(monkeypatch):
    class Http:
        async def post(self, *a, **k):
            return FakeResp(429, '{"error": {"message": "Rate limit. Please try again in 14m3s"}}')

    async def boom(s):
        raise AssertionError("should not sleep")

    monkeypatch.setattr(providers.asyncio, "sleep", boom)
    p = providers._HTTPProvider("m"); p.http = Http()
    with pytest.raises(LLMError, match="429"):
        asyncio.run(p._post("u", {}, {}))


def test_prompt_plus_tools_stay_small_enough_for_free_tiers():
    import json
    from app.agents.profiles import PROFILES, build_system_prompt
    from app.tools.definitions import registry
    for name, prof in PROFILES.items():
        specs = registry.specs_for("admin", set(prof.tools))
        chars = len(build_system_prompt(prof, "u", "admin")) + sum(len(json.dumps(s.input_schema)) + len(s.description) for s in specs)
        assert chars / 4 < 4200, (name, chars / 4)           # ~tokens per model call


def test_unknown_entity_suggests_slugs():
    from app.services.query_service import UnknownEntity, resolve
    with pytest.raises(UnknownEntity, match="sales-orders"):
        resolve("sales-order")
    with pytest.raises(UnknownEntity, match="list_entities"):
        resolve("zzzzzz")
