"""Route handlers called directly (no HTTP server), so the wiring between
auth, store, orchestrator and services is tested without needing a running app."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.agents.orchestrator import Orchestrator
from app.api import ai, auth
from app.core import security
from app.core.config import settings
from app.core.store import Store
from app.tools.definitions import build_registry
from tests.helpers import FakeLLM, FakeSAP, say, sample_tables, tool_call


def make_request(llm_script=None, bearer=None):
    store, sap = Store(":memory:"), FakeSAP(sample_tables())
    orch = Orchestrator(build_registry(), FakeLLM(llm_script), store) if llm_script is not None else None
    state = SimpleNamespace(store=store, sap_client=sap, orchestrator=orch, llm_error=None if orch else "No LLM is configured.")
    headers = {"authorization": f"Bearer {bearer}"} if bearer else {}
    return SimpleNamespace(app=SimpleNamespace(state=state), headers=headers), store, sap


def run(coro):
    return asyncio.run(coro)


def add_user(store, name, role, password="correct-horse-battery"):
    run(store.create_user(name, security.hash_password(password), role))


def http_error(coro):
    with pytest.raises(HTTPException) as e:
        run(coro)
    return e.value


def test_login_success_failure_and_lockout():
    auth._FAILS.clear()
    req, store, _ = make_request()
    add_user(store, "ann", "analyst")

    ok = run(auth.login(auth.LoginRequest(username="ann", password="correct-horse-battery"), req))
    assert ok["role"] == "analyst" and "analytics" in ok["permissions"]
    assert security.decode_token(ok["access_token"])["sub"] == "ann"

    for _ in range(auth.MAX_FAILS):
        assert http_error(auth.login(auth.LoginRequest(username="ann", password="nope"), req)).status_code == 401
    assert http_error(auth.login(auth.LoginRequest(username="ann", password="correct-horse-battery"), req)).status_code == 429
    assert http_error(auth.login(auth.LoginRequest(username="ghost", password="x"), req)).status_code == 401
    assert run(store.get_audit(event="login_locked"))
    auth._FAILS.clear()


def test_current_user_reads_role_from_the_database_not_the_token():
    req, store, _ = make_request()
    add_user(store, "bob", "admin")
    token = security.create_token("bob", "admin")
    req.headers = {"authorization": f"Bearer {token}"}
    assert run(auth.current_user(req)) == {"username": "bob", "role": "admin"}

    run(store.set_user_active("bob", False))
    assert http_error(auth.current_user(req)).status_code == 401           # disabled account

    req.headers = {}
    assert http_error(auth.current_user(req)).status_code == 401           # no token
    req.headers = {"authorization": "Bearer garbage"}
    assert http_error(auth.current_user(req)).status_code == 401


def test_require_blocks_roles_without_permission():
    req, store, _ = make_request()
    add_user(store, "vic", "viewer")
    req.headers = {"authorization": "Bearer " + security.create_token("vic", "viewer")}
    dep = auth.require(security.AUDIT_VIEW)
    user = run(auth.current_user(req))
    assert http_error(dep(user)).status_code == 403
    assert run(auth.require(security.READ)(user)) == user


def test_admin_creates_users_with_validation():
    req, store, _ = make_request()
    admin = {"username": "root", "role": "admin"}
    out = run(auth.create_user(auth.NewUser(username="new.user", password="long-enough-pw", role="buyer"), req, admin))
    assert out["role"] == "buyer" and run(store.get_user("new.user"))
    assert http_error(auth.create_user(auth.NewUser(username="new.user", password="long-enough-pw", role="buyer"), req, admin)).status_code == 409
    assert http_error(auth.create_user(auth.NewUser(username="other", password="long-enough-pw", role="root"), req, admin)).status_code == 422
    with pytest.raises(Exception):
        auth.NewUser(username="x", password="short", role="buyer")


def test_chat_handler_returns_the_full_result():
    req, store, _ = make_request([tool_call("count_records", entity="sales-invoices"), say("There are 12 invoices.")])
    user = {"username": "ann", "role": "analyst"}
    out = run(ai.chat(ai.ChatRequest(message="How many invoices do we have?"), req, user))
    assert out["answer"] == "There are 12 invoices." and out["grounding"]["verdict"] == "verified" and out["evidence"]

    msgs = run(ai.messages(out["conversation_id"], req, user))
    assert [m["role"] for m in msgs["messages"]] == ["user", "assistant"]
    assert http_error(ai.messages(out["conversation_id"], req, {"username": "eve", "role": "admin"})).status_code == 404
    assert run(ai.conversations(req, user))["conversations"][0]["id"] == out["conversation_id"]


def test_chat_without_llm_is_503_and_unknown_conversation_404():
    req, *_ = make_request(None)
    assert http_error(ai.chat(ai.ChatRequest(message="hi"), req, {"username": "a", "role": "admin"})).status_code == 503

    req, *_ = make_request([say("x")])
    err = http_error(ai.chat(ai.ChatRequest(message="hi", conversation_id="nope"), req, {"username": "a", "role": "admin"}))
    assert err.status_code == 404


def test_llm_failure_becomes_502():
    from app.llm.base import LLMError

    class Down(FakeLLM):
        async def complete(self, *a):
            raise LLMError("anthropic request failed (HTTP 529)")

    req, store, _ = make_request([])
    req.app.state.orchestrator = Orchestrator(build_registry(), Down([]), store)
    err = http_error(ai.chat(ai.ChatRequest(message="hi"), req, {"username": "a", "role": "admin"}))
    assert err.status_code == 502 and "529" in err.detail


def test_proposal_endpoints_visibility_and_decisions():
    req, store, sap = make_request([
        tool_call("propose_document", document_type="purchase_order", partner_code="S100", rationale="Five days of cover, 14 day lead time",
                  lines=[{"item_code": "A1", "quantity": 40}]),
        say("Proposal prepared; it needs approval."),
    ])
    ben, ann = {"username": "ben", "role": "buyer"}, {"username": "ann", "role": "analyst"}
    out = run(ai.chat(ai.ChatRequest(message="Prepare a purchase order to S100 for 40 of A1"), req, ben))
    pid = out["proposals"][0]

    assert run(ai.list_proposals(req, "pending", ben))["count"] == 1
    assert run(ai.list_proposals(req, None, ann))["count"] == 0                    # analyst sees only their own
    assert http_error(ai.get_proposal(pid, req, ann)).status_code == 404

    assert http_error(ai.approve(pid, ai.Decision(), req, ann)).status_code == 403   # no approval right
    done = run(ai.approve(pid, ai.Decision(note="ok"), req, ben))
    assert done["status"] == "executed" and sap.posts[0][0] in {"PurchaseOrders", "Drafts"} and "label" in done
    assert http_error(ai.approve(pid, ai.Decision(), req, ben)).status_code == 409
    assert http_error(ai.reject("missing", ai.Decision(), req, ben)).status_code == 404


def test_status_and_tools_reflect_the_role():
    req, *_ = make_request([say("x")])
    s = run(ai.status(req, {"username": "a", "role": "viewer"}))
    assert s["llm_configured"] and s["execution_mode"] == settings.EXECUTION_MODE
    names = {t["name"] for t in run(ai.tools({"username": "a", "role": "viewer"}))["tools"]}
    assert names == {"list_entities", "describe_entity", "query_records", "count_records", "get_record",
                     "aggregate_records", "create_chart"}


def test_audit_endpoint_lists_events():
    req, store, _ = make_request([say("hello")])
    run(ai.chat(ai.ChatRequest(message="hello"), req, {"username": "ann", "role": "viewer"}))
    out = run(ai.audit(req, None, "chat", 50, {"username": "root", "role": "admin"}))
    assert out["count"] == 1 and out["events"][0]["detail"]["agent"] == "general"
