import asyncio

import pytest

from app.core.config import settings
from app.core.store import Store
from app.services import execution_service as ex
from app.tools.definitions import build_registry
from app.tools.registry import ToolContext
from tests.helpers import FakeSAP, sample_tables

BUYER = {"username": "ben", "role": "buyer"}
SALES = {"username": "sam", "role": "sales"}
WAREHOUSE = {"username": "wes", "role": "warehouse"}
ACCOUNTANT = {"username": "amy", "role": "accountant"}
ADMIN = {"username": "root", "role": "admin"}

PO_ARGS = {"document_type": "purchase_order", "partner_code": "S100",
           "rationale": "Forecast 14/week, 5 days cover vs 14 day lead time",
           "lines": [{"item_code": "A1", "quantity": 40, "unit_price": 12.5}]}
RAT = "requested by the user in chat"


def setup(user=BUYER):
    sap, store = FakeSAP(sample_tables()), Store(":memory:")
    return sap, store, ToolContext(sap=sap, store=store, user=user)


def propose(ctx, args=None, tool="propose_document"):
    return asyncio.run(build_registry().execute("t", tool, args or PO_ARGS, ctx))


def approve(store, sap, r, user=ADMIN):
    return asyncio.run(ex.approve(store, sap, r.data["proposal_id"], user))


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    monkeypatch.setattr(settings, "EXECUTION_MODE", "post")
    monkeypatch.setattr(settings, "ALLOW_DIRECT_POSTING", True)
    monkeypatch.setattr(settings, "ALLOW_SELF_APPROVAL", True)


# ======================================================================
# lifecycle, using purchase orders
# ======================================================================
def test_proposal_is_stored_and_nothing_goes_to_sap():
    sap, store, ctx = setup()
    r = propose(ctx)
    assert r.ok and r.data["status"] == "pending" and r.data["validation"]["estimated_total"] == 500.0
    assert r.data["label"] == "Purchase order" and "POSTS" in r.data["on_approval"]
    assert sap.posts == []
    p = asyncio.run(store.get_proposal(r.data["proposal_id"]))
    assert p["status"] == "pending" and p["payload"]["partner_code"] == "S100"
    assert ctx.proposals_created == [r.data["proposal_id"]]


@pytest.mark.parametrize("patch,msg", [
    ({"partner_code": "NOPE"}, "not found"),
    ({"partner_code": "C100"}, "not a supplier"),
    ({"partner_code": "S900"}, "inactive"),
    ({"lines": [{"item_code": "ZZZ", "quantity": 1}]}, "not found"),
    ({"lines": [{"item_code": "X9", "quantity": 1}]}, "inactive"),
    ({"lines": [{"item_code": "A1", "quantity": 1, "warehouse_code": "WH9"}]}, "inactive"),
    ({"lines": [{"item_code": "A1", "quantity": 0}]}, "greater than zero"),
    ({"lines": [{"item_code": "A1", "quantity": 5_000_000}]}, "safety limit"),
    ({"lines": []}, "at least one line"),
    ({"due_date": "next week"}, "YYYY-MM-DD"),
    ({"due_date": "2000-01-01"}, "before the document date"),
])
def test_invalid_purchase_orders_are_refused_with_a_reason(patch, msg):
    _, store, ctx = setup()
    r = propose(ctx, {**PO_ARGS, **patch})
    assert not r.ok and msg in r.error
    assert asyncio.run(store.list_proposals()) == []


def test_analyst_cannot_propose():
    _, _, ctx = setup({"username": "ann", "role": "analyst"})
    r = propose(ctx)
    assert not r.ok and "not permitted" in r.error


def test_approve_in_post_mode_creates_a_real_document():
    sap, store, ctx = setup()
    r = propose(ctx)
    done = approve(store, sap, r, BUYER)
    endpoint, body = sap.posts[0]
    assert endpoint == "PurchaseOrders" and "DocObjectCode" not in body
    assert body["CardCode"] == "S100"
    assert body["DocumentLines"] == [{"ItemCode": "A1", "Quantity": 40.0, "UnitPrice": 12.5, "WarehouseCode": "WH1"}]
    assert f"proposal {r.data['proposal_id']}" in body["Comments"] and "approved by ben" in body["Comments"]
    assert done["status"] == "executed" and done["sap_result"]["doc_entry"] == 501
    assert done["sap_result"]["verified_in_sap"] is True and done["direct_post"] is True
    events = [a["event"] for a in asyncio.run(store.get_audit())]
    assert "proposal_approved" in events and "execution_ok" in events


def test_draft_mode_creates_an_sap_draft(monkeypatch):
    monkeypatch.setattr(settings, "EXECUTION_MODE", "draft")
    sap, store, ctx = setup()
    r = propose(ctx)
    assert "draft" in r.data["on_approval"]
    done = approve(store, sap, r, BUYER)
    endpoint, body = sap.posts[0]
    assert endpoint == "Drafts" and body["DocObjectCode"] == "oPurchaseOrders"
    assert done["sap_result"]["mode"] == "draft" and done["direct_post"] is False


def test_as_draft_flag_overrides_post_mode():
    sap, store, ctx = setup()
    r = propose(ctx, {**PO_ARGS, "as_draft": True})
    approve(store, sap, r, BUYER)
    assert sap.posts[0][0] == "Drafts"


def test_double_approval_posts_once_and_reports_conflict():
    sap, store, ctx = setup()
    r = propose(ctx)
    approve(store, sap, r, BUYER)
    with pytest.raises(ex.ProposalError) as e:
        approve(store, sap, r, ADMIN)
    assert e.value.status_code == 409 and len(sap.posts) == 1


def test_segregation_of_duties(monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_SELF_APPROVAL", False)
    sap, store, ctx = setup()
    r = propose(ctx)
    with pytest.raises(ex.ProposalError) as e:
        approve(store, sap, r, BUYER)
    assert e.value.status_code == 403 and sap.posts == []
    assert approve(store, sap, r, ADMIN)["status"] == "executed"      # a different person may approve


def test_role_without_approval_right_is_refused():
    sap, store, ctx = setup()
    r = propose(ctx)
    with pytest.raises(ex.ProposalError) as e:
        approve(store, sap, r, {"username": "v", "role": "viewer"})
    assert e.value.status_code == 403 and sap.posts == []


def test_sap_failure_marks_proposal_failed_and_is_audited():
    sap, store, ctx = setup()
    r = propose(ctx)
    sap.fail_post = "Item A1 is frozen"
    done = approve(store, sap, r, BUYER)
    assert done["status"] == "failed" and "frozen" in done["sap_result"]["error"]
    assert asyncio.run(store.get_audit(event="execution_failed"))


def test_revalidation_at_approval_catches_changes_since_proposal():
    sap, store, ctx = setup()
    r = propose(ctx)
    sap.tables["BusinessPartners"]["S100"]["Valid"] = "tNO"       # supplier deactivated meanwhile
    with pytest.raises(ex.ProposalError) as e:
        approve(store, sap, r, BUYER)
    assert e.value.status_code == 422 and sap.posts == []


def test_reject_and_cannot_reject_twice():
    sap, store, ctx = setup()
    r = propose(ctx)
    assert asyncio.run(ex.reject(store, r.data["proposal_id"], BUYER, "wrong supplier"))["status"] == "rejected"
    with pytest.raises(ex.ProposalError):
        asyncio.run(ex.reject(store, r.data["proposal_id"], BUYER))
    with pytest.raises(ex.ProposalError):
        approve(store, sap, r, BUYER)
    assert sap.posts == []


def test_identical_pending_proposal_gets_a_warning():
    _, _, ctx = setup()
    propose(ctx)
    r = propose(ctx)
    assert any("identical proposal" in w for w in r.data["validation"]["warnings"])


def test_decorated_proposal_tells_the_ui_what_it_is():
    sap, store, ctx = setup()
    r = propose(ctx)
    p = ex.decorate(asyncio.run(store.get_proposal(r.data["proposal_id"])), BUYER)
    assert p["label"] == "Purchase order" and p["category"] == "purchasing" and p["direct_post"] and p["approvable"]
    assert ["Estimated total", "500.00"] in p["view"]["facts"] and p["view"]["rows"][0][1] == 40.0
    assert not ex.decorate(asyncio.run(store.get_proposal(r.data["proposal_id"])), SALES)["approvable"]


# ======================================================================
# permissions per category
# ======================================================================
def test_roles_can_only_prepare_their_own_categories():
    _, _, sales_ctx = setup(SALES)
    order = {"document_type": "sales_order", "partner_code": "C100", "rationale": RAT,
             "lines": [{"item_code": "A1", "quantity": 2, "unit_price": 20}]}
    assert propose(sales_ctx, order).ok
    r = propose(sales_ctx, PO_ARGS)
    assert not r.ok and "not allowed" in r.error

    _, _, acc_ctx = setup(ACCOUNTANT)
    assert not propose(acc_ctx, order).ok


def test_buyer_can_propose_but_not_approve_stock_transfers():
    sap, store, ctx = setup()
    r = propose(ctx, {"from_warehouse": "WH1", "to_warehouse": "WH2", "rationale": "balance stock levels",
                      "lines": [{"item_code": "A1", "quantity": 5}]}, "propose_stock_transfer")
    assert r.ok
    with pytest.raises(ex.ProposalError):
        approve(store, sap, r, BUYER)
    done = approve(store, sap, r, WAREHOUSE)
    assert sap.posts[0][0] == "StockTransfers" and done["status"] == "executed"       # post mode


def test_transfer_validation_and_draft_request(monkeypatch):
    _, _, ctx = setup()
    base = {"rationale": "balance stock levels", "lines": [{"item_code": "A1", "quantity": 5}]}
    assert "must differ" in propose(ctx, {**base, "from_warehouse": "WH1", "to_warehouse": "WH1"}, "propose_stock_transfer").error
    assert "inactive" in propose(ctx, {**base, "from_warehouse": "WH1", "to_warehouse": "WH9"}, "propose_stock_transfer").error

    # posting directly refuses to go below available stock; a request only warns
    big = {**base, "lines": [{"item_code": "A1", "quantity": 50}], "from_warehouse": "WH1", "to_warehouse": "WH2"}
    assert "only 8 available" in propose(ctx, big, "propose_stock_transfer").error
    r = propose(ctx, {**big, "as_draft": True}, "propose_stock_transfer")
    assert r.ok and any("only 8 available" in w for w in r.data["validation"]["warnings"])


def test_stock_transfer_request_in_draft_mode(monkeypatch):
    monkeypatch.setattr(settings, "EXECUTION_MODE", "draft")
    sap, store, ctx = setup()
    r = propose(ctx, {"from_warehouse": "WH1", "to_warehouse": "WH2", "rationale": "balance stock levels",
                      "lines": [{"item_code": "A1", "quantity": 5}]}, "propose_stock_transfer")
    approve(store, sap, r, WAREHOUSE)
    endpoint, body = sap.posts[0]
    assert endpoint == "InventoryTransferRequests" and body["StockTransferLines"][0]["FromWarehouseCode"] == "WH1"


# ======================================================================
# sales documents
# ======================================================================
def sales_args(**kw):
    return {"document_type": "sales_order", "partner_code": "C100", "rationale": RAT,
            "lines": [{"item_code": "A1", "quantity": 2, "unit_price": 20, "discount_percent": 10}], **kw}


def test_sales_order_body_and_customer_rules():
    sap, store, ctx = setup(SALES)
    r = propose(ctx, sales_args(reference="PO-77", currency="USD", comments="rush"))
    assert r.data["validation"]["estimated_total"] == 36.0
    approve(store, sap, r, SALES)
    endpoint, body = sap.posts[0]
    assert endpoint == "Orders" and body["CardCode"] == "C100" and body["NumAtCard"] == "PO-77"
    assert body["DocCurrency"] == "USD" and body["DocumentLines"][0]["DiscountPercent"] == 10

    assert "not a customer" in propose(ctx, sales_args(partner_code="S100")).error
    sap.tables["BusinessPartners"]["C100"]["Frozen"] = "tYES"
    assert "frozen" in propose(ctx, sales_args()).error


@pytest.mark.parametrize("dtype,entity", [
    ("sales_quotation", "Quotations"), ("sales_order", "Orders"), ("delivery", "DeliveryNotes"),
    ("sales_invoice", "Invoices"), ("sales_return", "Returns"), ("sales_credit_memo", "CreditNotes"),
    ("sales_down_payment", "DownPayments"),
])
def test_every_sales_document_posts_to_its_entity_or_draft(dtype, entity, monkeypatch):
    sap, store, ctx = setup(SALES)
    r = propose(ctx, sales_args(document_type=dtype))
    assert r.ok, getattr(r, "error", None)
    approve(store, sap, r, SALES)
    assert sap.posts[0][0] == entity

    monkeypatch.setattr(settings, "EXECUTION_MODE", "draft")
    sap2, store2, ctx2 = setup(SALES)
    approve(store2, sap2, propose(ctx2, sales_args(document_type=dtype)), SALES)
    endpoint, body = sap2.posts[0]
    assert endpoint == "Drafts" and body["DocObjectCode"].startswith("o")


@pytest.mark.parametrize("dtype,entity", [
    ("purchase_quotation", "PurchaseQuotations"), ("purchase_order", "PurchaseOrders"),
    ("goods_receipt_po", "PurchaseDeliveryNotes"), ("purchase_invoice", "PurchaseInvoices"),
    ("goods_return", "PurchaseReturns"), ("purchase_credit_memo", "PurchaseCreditNotes"),
    ("purchase_down_payment", "PurchaseDownPayments"),
])
def test_every_purchasing_document_posts_to_its_entity(dtype, entity):
    sap, store, ctx = setup(BUYER)
    r = propose(ctx, {**PO_ARGS, "document_type": dtype})
    assert r.ok, getattr(r, "error", None)
    approve(store, sap, r, BUYER)
    assert sap.posts[0][0] == entity


def test_purchase_request_has_no_partner():
    sap, store, ctx = setup(BUYER)
    r = propose(ctx, {"document_type": "purchase_request", "rationale": RAT, "due_date": "2099-01-01",
                      "lines": [{"item_code": "A1", "quantity": 3}]})
    assert r.ok
    approve(store, sap, r, BUYER)
    endpoint, body = sap.posts[0]
    assert endpoint == "PurchaseRequests" and "CardCode" not in body


def test_service_invoice_needs_accounts_and_amounts():
    sap, store, ctx = setup(SALES)
    ok = {"document_type": "sales_invoice", "partner_code": "C100", "service": True, "rationale": RAT,
          "lines": [{"account_code": "4000", "description": "Consulting, March", "line_total": 1500}]}
    r = propose(ctx, ok)
    assert r.ok and r.data["validation"]["estimated_total"] == 1500.0
    approve(store, sap, r, SALES)
    body = sap.posts[0][1]
    assert body["DocType"] == "dDocument_Service"
    assert body["DocumentLines"] == [{"AccountCode": "4000", "ItemDescription": "Consulting, March", "LineTotal": 1500.0}]

    bad = propose(ctx, {**ok, "lines": [{"account_code": "9999", "description": "x", "line_total": 5}]})
    assert "inactive" in bad.error
    assert "needs account_code" in propose(ctx, {**ok, "lines": [{"description": "x", "line_total": 5}]}).error


def test_credit_limit_is_a_warning_not_a_block():
    sap, store, ctx = setup(SALES)
    sap.tables["BusinessPartners"]["C100"].update(CreditLimit=100, CurrentAccountBalance=90)
    r = propose(ctx, sales_args())
    assert r.ok and any("Credit limit" in w for w in r.data["validation"]["warnings"])


# ---------------------------------------------------------------- document flow
def test_delivery_copied_from_sales_order_uses_open_lines_and_base_reference():
    sap, store, ctx = setup(SALES)
    r = propose(ctx, {"document_type": "delivery", "rationale": RAT,
                      "copy_from": {"document_type": "sales_order", "doc_num": 110}})
    assert r.ok, getattr(r, "error", None)
    assert [(ln["item_code"], ln["quantity"]) for ln in r.data["lines"]] == [("A1", 5.0), ("B2", 1.0)]
    approve(store, sap, r, SALES)
    endpoint, body = sap.posts[0]
    assert endpoint == "DeliveryNotes" and body["CardCode"] == "C100"
    assert body["DocumentLines"][0]["BaseType"] == 17 and body["DocumentLines"][0]["BaseEntry"] == 10
    assert [ln["BaseLine"] for ln in body["DocumentLines"]] == [0, 1]


def test_partial_copy_and_quantity_limits():
    _, _, ctx = setup(SALES)
    base = {"document_type": "delivery", "rationale": RAT, "copy_from": {"document_type": "sales_order", "doc_num": 110}}
    ok = propose(ctx, {**base, "lines": [{"base_line": 0, "quantity": 2}]})
    assert ok.ok and ok.data["lines"][0]["quantity"] == 2.0

    over = propose(ctx, {**base, "lines": [{"base_line": 1, "quantity": 3}]})
    assert "only 1 of B2 is still open" in over.error
    assert "no line 9" in propose(ctx, {**base, "lines": [{"base_line": 9, "quantity": 1}]}).error
    assert "every line needs base_line" in propose(ctx, {**base, "lines": [{"item_code": "A1", "quantity": 1}]}).error


def test_document_flow_rules_are_enforced():
    _, _, ctx = setup(SALES)
    r = propose(ctx, {"document_type": "sales_quotation", "rationale": RAT,
                      "copy_from": {"document_type": "sales_order", "doc_num": 110}})
    assert "cannot be created from" in r.error

    closed = propose(ctx, {"document_type": "delivery", "rationale": RAT,
                           "copy_from": {"document_type": "sales_order", "doc_num": 111}})
    assert "already closed" in closed.error
    assert "was not found" in propose(ctx, {"document_type": "delivery", "rationale": RAT,
                                            "copy_from": {"document_type": "sales_order", "doc_num": 999}}).error
    other = propose(ctx, {"document_type": "delivery", "partner_code": "C100", "rationale": RAT,
                          "copy_from": {"document_type": "sales_order", "doc_num": 110}})
    assert other.ok
    sap, _, ctx2 = setup(SALES)
    sap.tables["BusinessPartners"]["C999"] = {**sap.tables["BusinessPartners"]["C100"], "CardCode": "C999"}
    mism = propose(ctx2, {"document_type": "delivery", "partner_code": "C999", "rationale": RAT,
                          "copy_from": {"document_type": "sales_order", "doc_num": 110}})
    assert "belongs to C100" in mism.error


def test_purchase_flow_po_to_grpo():
    sap, store, ctx = setup(BUYER)
    r = propose(ctx, {"document_type": "goods_receipt_po", "rationale": RAT,
                      "copy_from": {"document_type": "purchase_order", "doc_num": 220}})
    assert r.ok
    approve(store, sap, r, BUYER)
    line = sap.posts[0][1]["DocumentLines"][0]
    assert sap.posts[0][0] == "PurchaseDeliveryNotes" and line["BaseType"] == 22 and line["BaseEntry"] == 20


# ======================================================================
# goods receipt / issue
# ======================================================================
def test_goods_receipt_needs_a_price_and_posts_directly(monkeypatch):
    sap, store, ctx = setup(WAREHOUSE)
    args = {"document_type": "goods_receipt", "rationale": RAT, "lines": [{"item_code": "A1", "quantity": 10}]}
    assert "unit_price is required" in propose(ctx, args).error

    r = propose(ctx, {**args, "lines": [{"item_code": "A1", "quantity": 10, "unit_price": 4}]})
    assert r.ok and "POSTS" in r.data["on_approval"]
    approve(store, sap, r, WAREHOUSE)
    assert sap.posts[0][0] == "InventoryGenEntries"

    monkeypatch.setattr(settings, "EXECUTION_MODE", "draft")        # no draft route exists: still posts directly
    assert ex.posts_directly("goods_receipt", {}) is True


def test_goods_issue_cannot_exceed_available_stock():
    sap, store, ctx = setup(WAREHOUSE)
    bad = propose(ctx, {"document_type": "goods_issue", "rationale": RAT, "lines": [{"item_code": "A1", "quantity": 50}]})
    assert "only 8 of A1 is available" in bad.error
    ok = propose(ctx, {"document_type": "goods_issue", "rationale": RAT, "lines": [{"item_code": "A1", "quantity": 3}]})
    approve(store, sap, ok, WAREHOUSE)
    assert sap.posts[0][0] == "InventoryGenExits"


def test_batch_managed_items_cannot_be_posted_directly_from_chat():
    sap, _, ctx = setup(WAREHOUSE)
    sap.tables["Items"]["A1"]["ManageBatchNumbers"] = "tYES"
    r = propose(ctx, {"document_type": "goods_issue", "rationale": RAT, "lines": [{"item_code": "A1", "quantity": 1}]})
    assert "batch/serial managed" in r.error

    _, _, sctx = setup(SALES)
    sctx.sap.tables["Items"]["A1"]["ManageBatchNumbers"] = "tYES"
    r2 = propose(sctx, {"document_type": "delivery", "partner_code": "C100", "rationale": RAT, "as_draft": True,
                        "lines": [{"item_code": "A1", "quantity": 1}]})
    assert r2.ok and any("batch/serial" in w for w in r2.data["validation"]["warnings"])
    r3 = propose(sctx, {"document_type": "delivery", "partner_code": "C100", "rationale": RAT,
                        "lines": [{"item_code": "A1", "quantity": 1}]})
    assert not r3.ok and "batch/serial" in r3.error


# ======================================================================
# payments
# ======================================================================
def pay(**kw):
    return {"direction": "incoming", "partner_code": "C100", "account_code": "1000", "rationale": RAT,
            "invoices": [{"doc_num": 1003}], **kw}


def test_incoming_payment_settles_the_open_balance():
    sap, store, ctx = setup(ACCOUNTANT)
    r = propose(ctx, pay(reference="TRX-9"), "propose_payment")
    assert r.ok and r.data["validation"]["warnings"] == []
    approve(store, sap, r, ACCOUNTANT)
    endpoint, body = sap.posts[0]
    assert endpoint == "IncomingPayments" and body["DocType"] == "rCustomer"
    assert body["TransferAccount"] == "1000" and body["TransferSum"] == 300.0
    assert body["PaymentInvoices"] == [{"DocEntry": 3, "SumApplied": 300.0, "InvoiceType": "it_Invoice"}]


def test_payment_rules():
    _, _, ctx = setup(ACCOUNTANT)
    assert "more than the open balance" in propose(ctx, pay(invoices=[{"doc_num": 1003, "amount": 999}]), "propose_payment").error
    assert "was not found" in propose(ctx, pay(invoices=[{"doc_num": 4242}]), "propose_payment").error
    assert "not a customer" in propose(ctx, pay(partner_code="S100"), "propose_payment").error
    assert "inactive" in propose(ctx, pay(account_code="9999"), "propose_payment").error
    assert "listed twice" in propose(ctx, pay(invoices=[{"doc_num": 1003}, {"doc_num": 1003}]), "propose_payment").error

    part = propose(ctx, pay(invoices=[{"doc_num": 1003, "amount": 100}]), "propose_payment")
    assert part.ok and any("partial payment" in w for w in part.data["validation"]["warnings"])

    acct = propose(ctx, pay(invoices=[], amount=50), "propose_payment")
    assert acct.ok and any("on account" in w for w in acct.data["validation"]["warnings"])
    assert not propose(ctx, pay(invoices=[]), "propose_payment").ok


def test_outgoing_payment_uses_open_balance_and_supplier_side():
    sap, store, ctx = setup(ACCOUNTANT)
    r = propose(ctx, {"direction": "outgoing", "partner_code": "S100", "account_code": "1000", "method": "cash",
                      "rationale": RAT, "invoices": [{"doc_num": 330}]}, "propose_payment")
    assert r.ok
    approve(store, sap, r, ACCOUNTANT)
    endpoint, body = sap.posts[0]
    assert endpoint == "VendorPayments" and body["DocType"] == "rSupplier" and body["CashSum"] == 400.0
    assert body["PaymentInvoices"][0]["InvoiceType"] == "it_PurchaseInvoice"

    paid = propose(ctx, {"direction": "outgoing", "partner_code": "S100", "account_code": "1000", "rationale": RAT,
                         "invoices": [{"doc_num": 331}]}, "propose_payment")
    assert "nothing left to pay" in paid.error


def test_payments_are_refused_when_direct_posting_is_off(monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_DIRECT_POSTING", False)
    _, store, ctx = setup(ACCOUNTANT)
    r = propose(ctx, pay(), "propose_payment")
    assert not r.ok and "Direct posting is switched off" in r.error


def test_direct_posting_off_turns_documents_into_drafts(monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_DIRECT_POSTING", False)
    sap, store, ctx = setup()
    r = propose(ctx)
    approve(store, sap, r, BUYER)
    assert sap.posts[0][0] == "Drafts"


def test_switching_direct_posting_off_after_proposing_blocks_approval(monkeypatch):
    sap, store, ctx = setup(ACCOUNTANT)
    r = propose(ctx, pay(), "propose_payment")
    monkeypatch.setattr(settings, "ALLOW_DIRECT_POSTING", False)
    with pytest.raises(ex.ProposalError) as e:
        approve(store, sap, r, ACCOUNTANT)
    assert e.value.status_code == 403 and sap.posts == []


# ======================================================================
# journal entries
# ======================================================================
def je(**kw):
    return {"rationale": RAT, "memo": "Accrue consulting", "doc_date": "2026-03-31",
            "lines": [{"account_code": "6000", "debit": 250}, {"account_code": "1000", "credit": 250}], **kw}


def test_balanced_journal_entry_posts():
    sap, store, ctx = setup(ACCOUNTANT)
    r = propose(ctx, je(), "propose_journal_entry")
    assert r.ok
    done = approve(store, sap, r, ACCOUNTANT)
    endpoint, body = sap.posts[0]
    assert endpoint == "JournalEntries" and body["ReferenceDate"] == "2026-03-31"
    assert body["JournalEntryLines"][1] == {"AccountCode": "1000", "Debit": 0.0, "Credit": 250.0}
    assert done["sap_result"]["key"] == 501 and done["sap_result"]["verified_in_sap"] is True


def test_journal_entry_rules():
    _, _, ctx = setup(ACCOUNTANT)
    unbalanced = je(lines=[{"account_code": "6000", "debit": 250}, {"account_code": "1000", "credit": 200}])
    assert "not balanced" in propose(ctx, unbalanced, "propose_journal_entry").error
    both = je(lines=[{"account_code": "6000", "debit": 5, "credit": 5}, {"account_code": "1000", "credit": 0}])
    assert "either a debit or a credit" in propose(ctx, both, "propose_journal_entry").error
    ghost = je(lines=[{"account_code": "7777", "debit": 5}, {"account_code": "1000", "credit": 5}])
    assert "not found in the chart" in propose(ctx, ghost, "propose_journal_entry").error
    closed = je(lines=[{"account_code": "9999", "debit": 5}, {"account_code": "1000", "credit": 5}])
    assert "inactive" in propose(ctx, closed, "propose_journal_entry").error
    assert "bad.partner" not in propose(ctx, je(lines=[{"account_code": "6000", "debit": 5, "partner_code": "NOPE"},
                                                      {"account_code": "1000", "credit": 5}]), "propose_journal_entry").error


def test_journal_entry_is_finance_only():
    _, _, ctx = setup(SALES)
    assert not propose(ctx, je(), "propose_journal_entry").ok


# ======================================================================
# master data
# ======================================================================
def test_create_business_partner_and_item_as_admin():
    sap, store, ctx = setup(ADMIN)
    bp = propose(ctx, {"record_type": "business_partner", "card_code": "C200", "card_name": "New Co",
                       "card_type": "customer", "currency": "USD", "email": "a@b.co", "rationale": RAT},
                 "propose_master_data")
    assert bp.ok
    done = approve(store, sap, bp, ADMIN)
    endpoint, body = sap.posts[0]
    assert endpoint == "BusinessPartners" and body["CardType"] == "cCustomer" and body["EmailAddress"] == "a@b.co"
    assert done["sap_result"]["key"] == "C200" and done["sap_result"]["verified_in_sap"] is True

    item = propose(ctx, {"record_type": "item", "item_code": "N1", "item_name": "New Valve", "sales_item": False,
                         "default_warehouse": "WH1", "rationale": RAT}, "propose_master_data")
    approve(store, sap, item, ADMIN)
    body = sap.posts[1][1]
    assert sap.posts[1][0] == "Items" and body["SalesItem"] == "tNO" and body["PurchaseItem"] == "tYES"


def test_master_data_rules_and_permissions():
    _, _, ctx = setup(ADMIN)
    dup = propose(ctx, {"record_type": "business_partner", "card_code": "C100", "card_name": "X",
                        "card_type": "customer", "rationale": RAT}, "propose_master_data")
    assert "already exists" in dup.error
    assert "card_type" in propose(ctx, {"record_type": "business_partner", "card_name": "X", "rationale": RAT},
                                  "propose_master_data").error
    assert "already exists" in propose(ctx, {"record_type": "item", "item_code": "A1", "item_name": "X", "rationale": RAT},
                                       "propose_master_data").error
    assert "email" in propose(ctx, {"record_type": "business_partner", "card_name": "X", "card_type": "lead",
                                    "email": "nope", "rationale": RAT}, "propose_master_data").error

    _, _, sales_ctx = setup(SALES)
    r = propose(sales_ctx, {"record_type": "item", "item_code": "N2", "item_name": "X", "rationale": RAT}, "propose_master_data")
    assert not r.ok and "not allowed" in r.error


# ======================================================================
# actions on existing documents
# ======================================================================
def action(**kw):
    return {"action": "close", "document_type": "sales_order", "doc_num": 110, "reason": "customer cancelled", "rationale": RAT, **kw}


def test_close_a_sales_order_and_verify_status():
    sap, store, ctx = setup(SALES)
    r = propose(ctx, action(), "propose_document_action")
    assert r.ok and r.data["label"] == "Close · Sales order"
    done = approve(store, sap, r, SALES)
    assert sap.posts[0] == ("Orders(10)/Close", {}) and done["sap_result"]["verified_in_sap"] is True
    assert "Orders(10)" not in done["sap_result"]["endpoint"]                  # only the entity is stored


def test_close_and_cancel_rules():
    _, _, ctx = setup(SALES)
    assert "already closed" in propose(ctx, action(doc_num=111), "propose_document_action").error
    assert "was not found" in propose(ctx, action(doc_num=1), "propose_document_action").error
    assert "reason is required" in propose(ctx, action(reason=""), "propose_document_action").error
    assert "cannot be closed" in propose(ctx, action(document_type="goods_receipt"), "propose_document_action").error
    assert not propose(ctx, action(document_type="purchase_order", doc_num=220), "propose_document_action").ok   # purchasing right missing


def test_cancel_an_invoice_warns_about_reversal():
    sap, store, ctx = setup(SALES)
    r = propose(ctx, action(action="cancel", document_type="sales_invoice", doc_num=1002), "propose_document_action")
    assert r.ok and any("reversing document" in w for w in r.data["validation"]["warnings"])
    done = approve(store, sap, r, SALES)
    assert sap.posts[0][0] == "Invoices(2)/Cancel" and done["sap_result"]["verified_in_sap"] is True


def test_cancel_payment_belongs_to_finance():
    sap, store, ctx = setup(ACCOUNTANT)
    sap.tables["IncomingPayments"] = [{"DocEntry": 40, "DocNum": 440, "CardCode": "C100", "Cancelled": "tNO"}]
    r = propose(ctx, action(action="cancel", document_type="incoming_payment", doc_num=440), "propose_document_action")
    assert r.ok
    approve(store, sap, r, ACCOUNTANT)
    assert sap.posts[0][0] == "IncomingPayments(40)/Cancel"


def test_post_an_sap_draft_as_a_real_document():
    sap, store, ctx = setup(SALES)
    r = propose(ctx, {"action": "post_draft", "doc_entry": 7, "rationale": RAT}, "propose_document_action")
    assert r.ok and any("real, posted document" in w for w in r.data["validation"]["warnings"])
    p = asyncio.run(store.get_proposal(r.data["proposal_id"]))
    assert p["payload"]["draft_category"] == "sales"

    with pytest.raises(ex.ProposalError):                                      # the buyer may not approve a sales draft
        approve(store, sap, r, BUYER)
    done = approve(store, sap, r, SALES)
    assert sap.posts[0] == ("Drafts(7)/SaveDraftToDocument", {}) and done["status"] == "executed"
    assert done["sap_result"]["verified_in_sap"] is None


def test_post_draft_rules():
    _, _, ctx = setup(SALES)
    assert "was not found" in propose(ctx, {"action": "post_draft", "doc_entry": 99, "rationale": RAT}, "propose_document_action").error
    assert "unsupported type" in propose(ctx, {"action": "post_draft", "doc_entry": 8, "rationale": RAT}, "propose_document_action").error
