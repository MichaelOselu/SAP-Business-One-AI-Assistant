"""v1.0: chat proposals always reach the panel; SAP document numbers are recorded; posting is crash-safe."""
import asyncio

import pytest

from app.agents.orchestrator import Orchestrator
from app.core.config import settings
from app.core.store import Store
from app.integrations.sap_service_layer import SAPServiceLayerError
from app.llm.base import LLMError
from app.services import execution_service as ex
from app.tools.definitions import build_registry
from app.tools.registry import ToolContext
from tests.helpers import FakeLLM, FakeSAP, say, sample_tables, tool_call

BUYER = {"username": "ben", "role": "buyer"}
ADMIN = {"username": "root", "role": "admin"}
PO = dict(document_type="purchase_order", partner_code="S100", rationale="Five days of cover, 14 day lead time",
          lines=[{"item_code": "A1", "quantity": 40, "unit_price": 12.5}])


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    monkeypatch.setattr(settings, "EXECUTION_MODE", "post")
    monkeypatch.setattr(settings, "ALLOW_DIRECT_POSTING", True)
    monkeypatch.setattr(settings, "ALLOW_SELF_APPROVAL", True)


def run(c):
    return asyncio.run(c)


def chat(script, message="Prepare a purchase order to S100 for 40 of A1", user=BUYER):
    sap, store = FakeSAP(sample_tables()), Store(":memory:")
    llm = FakeLLM(script)
    orch = Orchestrator(build_registry(), llm, store)
    res = run(orch.chat(ToolContext(sap=sap, store=store, user=user), message))
    return res, store, sap, llm


def stamp(sap, entry, comments):
    t = sap.tables["PurchaseOrders"]
    for r in (t.values() if isinstance(t, dict) else t):
        if r.get("DocEntry") == entry:
            r["Comments"] = comments


def make_posted():
    sap, store = FakeSAP(sample_tables()), Store(":memory:")
    ctx = ToolContext(sap=sap, store=store, user=BUYER)
    r = run(build_registry().execute("t", "propose_document", dict(PO), ctx))
    return sap, store, r.data["proposal_id"]


# ---------------- proposals created in chat always show up ----------------
def test_chat_reply_always_names_the_saved_proposal():
    res, store, _, _ = chat([tool_call("propose_document", **PO), say("Done, it is ready for you.")])
    pid = res.proposals[0]
    assert pid in res.answer and "Proposals" in res.answer
    assert res.proposal_cards[0]["label"] == "Purchase order" and res.proposal_cards[0]["mode"] == "post"
    assert run(store.get_proposal(pid))["conversation_id"] == res.conversation_id
    assert [p["id"] for p in run(store.list_proposals(conversation_id=res.conversation_id))] == [pid]


def test_model_claiming_a_proposal_that_was_refused_is_corrected():
    bad = dict(PO, partner_code="NOPE")
    res, store, _, llm = chat([
        tool_call("propose_document", **bad),
        say("I have created the proposal for you; it is waiting in the panel."),      # false
        say("Proposal created and waiting for approval."),                              # still false after repair
    ])
    assert res.proposals == [] and run(store.list_proposals()) == []
    assert "No proposal was created" in res.answer and "not found" in res.answer.lower()
    assert "No proposal was actually created" in llm.calls[2]["messages"][-1]["content"]


def test_repair_lets_the_model_tell_the_truth():
    bad = dict(PO, partner_code="NOPE")
    res, *_ = chat([tool_call("propose_document", **bad), say("The proposal has been created."),
                    say("I could not create it: supplier NOPE does not exist. Which supplier did you mean?")])
    assert res.answer.startswith("I could not create it") and "No proposal was created" not in res.answer


def test_invented_proposal_id_is_not_passed_off_as_real():
    res, *_ = chat([tool_call("propose_document", **PO), say("Proposal 0123456789ab is ready."),
                    say("Proposal 0123456789ab is ready.")])
    assert res.proposals and res.proposals[0] in res.answer


def test_proposal_survives_when_the_final_wording_call_fails():
    class Flaky(FakeLLM):
        async def complete(self, system, messages, tools):
            if not self.script:
                raise LLMError("rate limited (HTTP 429)")
            return await super().complete(system, messages, tools)
    sap, store = FakeSAP(sample_tables()), Store(":memory:")
    orch = Orchestrator(build_registry(), Flaky([tool_call("propose_document", **PO)]), store)
    res = run(orch.chat(ToolContext(sap=sap, store=store, user=BUYER), "Prepare a purchase order to S100 for 40 of A1"))
    assert len(res.proposals) == 1 and res.proposals[0] in res.answer


def test_panel_list_has_no_hidden_cap_and_search_finds_by_id():
    sap, store = FakeSAP(sample_tables()), Store(":memory:")
    ctx = ToolContext(sap=sap, store=store, user=ADMIN)
    pids = [run(store.create_proposal("purchase_order", "root", {"n": i}, {}, "r")) for i in range(130)]
    assert len(run(store.list_proposals(limit=200))) == 130
    assert [p["id"] for p in run(store.list_proposals(search=pids[7]))] == [pids[7]]
    assert run(store.count_proposals("pending")) == 130 and ctx


def test_existing_databases_are_upgraded_in_place(tmp_path):
    import sqlite3
    f = tmp_path / "old.db"
    c = sqlite3.connect(f)
    c.executescript("""CREATE TABLE proposals (id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
        created_by TEXT NOT NULL, created_at TEXT NOT NULL, conversation_id TEXT, rationale TEXT, payload_json TEXT NOT NULL,
        validation_json TEXT, decided_by TEXT, decided_at TEXT, decision_note TEXT, sap_result_json TEXT);
        INSERT INTO proposals VALUES('abc','purchase_order','executed','ben','2026-01-01',NULL,'r','{}','{}',NULL,NULL,NULL,'{}');""")
    c.commit(); c.close()
    st = Store(str(f))
    assert run(st.get_proposal("abc"))["sap_doc_num"] is None
    run(st.finish_proposal("abc", "executed", {"doc_num": 77, "doc_entry": 5}))
    assert run(st.get_proposal("abc"))["sap_doc_num"] == 77


# ---------------- SAP document numbers ----------------
def test_posted_proposal_records_the_sap_document_number():
    sap, store, pid = make_posted()
    done = run(ex.approve(store, sap, pid, ADMIN))
    assert done["status"] == "executed" and done["sap_doc_num"] == 9501 and done["sap_doc_entry"] == 501
    assert done["sap"]["number"] == 9501 and "Purchase order no. 9501" in done["sap"]["text"]
    assert done["sap_result"]["verified_in_sap"] is True and done["executed_at"]
    # findable by number, entry or proposal id
    for q in ("9501", "501", pid):
        assert [p["id"] for p in run(store.list_proposals(search=q))] == [pid]


def test_draft_mode_number_is_labelled_as_a_draft(monkeypatch):
    monkeypatch.setattr(settings, "EXECUTION_MODE", "draft")
    sap, store, pid = make_posted()
    done = run(ex.approve(store, sap, pid, ADMIN))
    assert done["sap_result"]["mode"] == "draft" and done["sap"]["text"].startswith("Draft purchase order no.")


def test_missing_docnum_in_the_post_reply_is_read_from_sap():
    sap, store, pid = make_posted()
    orig = sap.post

    async def terse(endpoint, payload=None):
        rec = await orig(endpoint, payload)
        return {"DocEntry": rec["DocEntry"]}                 # SAP answered without DocNum
    sap.post = terse
    done = run(ex.approve(store, sap, pid, ADMIN))
    assert done["sap_doc_num"] == 9501


def test_master_data_records_its_key():
    sap, store = FakeSAP(sample_tables()), Store(":memory:")
    pid = run(store.create_proposal("business_partner", "amy", {"card_name": "New Co", "card_type": "customer",
                                                                "card_code": "C777"},
                                    {"ok": True, "card_name": "New Co", "card_type": "customer", "card_code": "C777"}, "r"))
    done = run(ex.approve(store, sap, pid, ADMIN))
    assert done["status"] == "executed" and done["sap_result"]["key"] == "C777"
    assert done["sap"]["number"] == "C777" and "C777" in done["sap"]["text"]


def test_audit_carries_the_reference():
    sap, store, pid = make_posted()
    run(ex.approve(store, sap, pid, ADMIN))
    ev = run(store.get_audit(event="execution_ok"))[0]
    assert ev["detail"]["doc_num"] == 9501 and "reference" in ev["detail"]


# ---------------- hardening ----------------
def test_timeout_after_sap_created_the_document_is_recovered_not_failed():
    sap, store, pid = make_posted()
    orig = sap.post

    async def post_then_lose_reply(endpoint, payload=None):
        rec = await orig(endpoint, payload)
        # SAP stored it, but the reply never came back; the stored row carries our stamp
        stamp(sap, rec["DocEntry"], payload["Comments"])
        raise SAPServiceLayerError("SAP request timed out.")
    sap.post = post_then_lose_reply
    done = run(ex.approve(store, sap, pid, ADMIN))
    assert done["status"] == "executed" and done["sap_result"].get("recovered") is True
    assert done["sap_doc_entry"] == 501 and len(sap.posts) == 1


def test_timeout_with_nothing_in_sap_fails_with_a_clear_unknown_outcome_note_then_retry_posts_once():
    sap, store, pid = make_posted()
    state = {"n": 0}
    orig = sap.post

    async def flaky(endpoint, payload=None):
        state["n"] += 1
        if state["n"] == 1:
            raise SAPServiceLayerError("SAP request timed out.")
        return await orig(endpoint, payload)
    sap.post = flaky
    done = run(ex.approve(store, sap, pid, ADMIN))
    assert done["status"] == "failed" and done["sap_result"]["unknown_outcome"] is True and pid in done["sap_result"]["error"]
    again = run(ex.retry(store, sap, pid, ADMIN))
    assert again["status"] == "executed" and len(sap.posts) == 1 and again["sap_doc_num"]
    with pytest.raises(ex.ProposalError):
        run(ex.retry(store, sap, pid, ADMIN))                # only failed proposals can be retried


def test_retry_after_a_real_refusal_works_once_fixed():
    sap, store, pid = make_posted()
    sap.fail_post = "Item A1 is frozen"
    assert run(ex.approve(store, sap, pid, ADMIN))["status"] == "failed"
    sap.fail_post = None
    assert run(ex.retry(store, sap, pid, ADMIN))["status"] == "executed"
    assert [a["event"] for a in run(store.get_audit(event="proposal_retry"))] == ["proposal_retry"]


def test_unexpected_crash_does_not_leave_the_proposal_stuck_in_approved():
    sap, store, pid = make_posted()

    async def boom(endpoint, payload=None):
        raise RuntimeError("driver exploded")
    sap.post = boom
    done = run(ex.approve(store, sap, pid, ADMIN))
    assert done["status"] == "failed" and "driver exploded" not in done["sap_result"]["error"]


def test_restart_recovery_resolves_interrupted_postings():
    sap, store, pid = make_posted()
    # simulate: approved, SAP got it, process died before recording the result
    assert run(store.claim_proposal(pid, "approved", "root"))
    sap.tables.setdefault("PurchaseOrders", []).append(
        {"DocEntry": 777, "DocNum": 9777, "Comments": f"x [AI Assistant proposal {pid}; approved by root]"})
    run(store._run(store._exec, "UPDATE proposals SET decided_at='2020-01-01T00:00:00+00:00' WHERE id=?", (pid,)))
    assert run(ex.recover_stuck(store, sap)) == 1
    p = run(store.get_proposal(pid))
    assert p["status"] == "executed" and p["sap_doc_entry"] == 777

    sap2, store2, pid2 = make_posted()
    run(store2.claim_proposal(pid2, "approved", "root"))
    run(store2._run(store2._exec, "UPDATE proposals SET decided_at='2020-01-01T00:00:00+00:00' WHERE id=?", (pid2,)))
    assert run(ex.recover_stuck(store2, sap2)) == 1
    assert run(store2.get_proposal(pid2))["status"] == "failed"      # nothing in SAP: safe to retry


def test_proposal_status_tool_returns_the_sap_number():
    sap, store, pid = make_posted()
    run(ex.approve(store, sap, pid, ADMIN))
    out = run(build_registry().execute("t", "proposal_status", {"search": "9501"}, ToolContext(sap=sap, store=store, user=BUYER)))
    assert out.ok and out.data["proposals"][0]["sap_document_number"] == 9501
    assert out.data["proposals"][0]["proposal_id"] == pid


def test_posted_ledger_and_csv():
    from types import SimpleNamespace

    from app.api import ai
    sap, store, pid = make_posted()
    run(ex.approve(store, sap, pid, ADMIN))
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(store=store, sap_client=sap)))
    rows = run(ai.posted_documents(req, "9501", 50, ADMIN))
    assert rows["count"] == 1 and rows["documents"][0]["sap_number"] == 9501
    out = run(ai.list_proposals(req, "executed", ADMIN))
    assert out["proposals"][0]["sap"]["number"] == 9501 and out["pending"] == 0


# ---------------- regression: describing abilities is not a claim ----------------
CAPS = [
    "I can look things up in SAP and, when you ask, prepare a proposal that waits in the Proposals panel for approval.",
    "Hi! I can answer questions, build reports and prepare proposals (sales orders, payments). Nothing is posted until a person approves the proposal.",
    "Proposals you create are saved in the Proposals panel and wait for approval.",
]


@pytest.mark.parametrize("text", CAPS)
def test_capability_answers_are_never_replaced(text):
    res, _, _, llm = chat([say(text)], message="Hey Mike, what can you do?")
    assert res.answer == text and len(llm.calls) == 1


def test_claiming_a_proposal_without_ever_calling_the_tool_is_still_caught():
    res, *_ = chat([say("I've created the proposal for that order."), say("Done, the proposal was created.")],
                   message="Prepare a purchase order to S100 for 40 of A1")
    assert res.proposals == [] and "No proposal was created" in res.answer
