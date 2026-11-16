"""Controlled ERP writes: validate -> propose -> human approval -> SAP.

The LLM can only call propose_* tools, which store a proposal and touch nothing in SAP.
A person with the right approval permission for the proposal's category (sales, purchasing,
inventory, finance, master data) approves it; only then is anything sent to SAP.

How it is sent:
  * documents SAP can hold as a draft (orders, invoices, ...) -> an SAP *draft* when
    EXECUTION_MODE=draft (or the proposal asked for as_draft), otherwise the real document
  * stock transfers -> an inventory transfer REQUEST in draft mode, a real transfer otherwise
  * payments, journal entries, goods receipt/issue, master data and close/cancel actions have
    no draft: they are posted for real on approval, and only if ALLOW_DIRECT_POSTING is on.

Lifecycle:  pending -> (rejected | approved -> executed | failed)
"""
import logging
from datetime import datetime, timedelta, timezone

from app.core import security
from app.core.config import settings
from app.integrations.sap_service_layer import SAPServiceLayerError
from app.services import builders, documents as docs, validators
from app.services.validators import MAX_LINES, MAX_QTY, find_by_docnum, try_get, yes  # noqa: F401  (re-exported)

log = logging.getLogger(__name__)

PO = "purchase_order"
TRANSFER = "stock_transfer"


class ProposalError(Exception):
    """A rule was broken (permission, state, validation). Message is safe to show."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


# ----------------------------------------------------------------------
# mode
# ----------------------------------------------------------------------
def as_draft(kind: str, payload: dict) -> bool:
    """True when approval will create an SAP draft / transfer request rather than a posted document."""
    if not docs.is_draftable(kind, payload):
        return False
    return bool(payload.get("as_draft")) or settings.EXECUTION_MODE != "post" or not settings.ALLOW_DIRECT_POSTING


def posts_directly(kind: str, payload: dict) -> bool:
    return not as_draft(kind, payload)


def _category(kind, payload, validation=None):
    return docs.category_of(kind, payload) or (validation or {}).get("draft_category")


# ----------------------------------------------------------------------
# Creating proposals (called by the propose_* tools; never writes to SAP)
# ----------------------------------------------------------------------
async def create_proposal(ctx, kind: str, payload: dict, rationale: str) -> dict:
    if kind not in docs.all_kinds():
        raise ProposalError(f"Unsupported proposal kind {kind!r}")

    direct = posts_directly(kind, payload)
    if direct and not settings.ALLOW_DIRECT_POSTING:
        raise ProposalError("Direct posting is switched off (ALLOW_DIRECT_POSTING=false), and this kind of "
                            "transaction cannot be saved as a draft.", 403)

    validation = await validators.validate(ctx.sap, kind, payload, direct)
    if not validation["ok"]:
        raise ProposalError("Proposal not created: " + " ".join(validation["errors"]))

    stored = dict(payload)
    if kind == docs.ACTION and validation.get("draft_category"):
        stored["draft_category"] = validation["draft_category"]        # lets approval check the right category

    category = _category(kind, stored, validation)
    need = security.CATEGORY_PROPOSE.get(category)
    if need is None or not security.has_permission(ctx.user["role"], need):
        raise ProposalError(f"Your role is not allowed to prepare {docs.label_of(kind, stored).lower()} "
                            f"(needs {category or 'unknown'} rights).", 403)

    warnings = list(validation["warnings"])
    for p in await ctx.store.list_proposals(status="pending", limit=200):
        if p["kind"] == kind and p["payload"] == stored:
            warnings.append(f"An identical proposal ({p['id']}) is already waiting for approval.")
            break

    validation["warnings"] = warnings
    validation["mode"] = "draft" if as_draft(kind, stored) else "post"

    pid = await ctx.store.create_proposal(kind, ctx.user["username"], stored, validation, rationale, ctx.conversation_id)
    await ctx.store.audit(ctx.user["username"], "proposal_created", pid,
                          {"kind": kind, "payload": stored, "warnings": warnings, "mode": validation["mode"]})
    ctx.proposals_created.append(pid)

    return {
        "proposal_id": pid,
        "kind": kind,
        "label": docs.label_of(kind, stored),
        "status": "pending",
        "on_approval": "creates a draft in SAP" if validation["mode"] == "draft" else "POSTS to SAP immediately",
        "validation": {"warnings": warnings, "estimated_total": validation.get("estimated_total")},
        "lines": validation.get("lines", []),
        "next_step": "NOT sent to SAP. A person must review and approve this proposal before anything is created.",
        "tell_the_user": f"Proposal {pid} ({docs.label_of(kind, stored)}) is saved and is waiting in the Proposals panel. "
                         "Nothing has been sent to SAP yet.",
    }


# ----------------------------------------------------------------------
# What the UI shows for a proposal
# ----------------------------------------------------------------------
def _money(x):
    return f"{x:,.2f}" if isinstance(x, (int, float)) else x


def view_of(kind: str, payload: dict, v: dict) -> dict:
    """Generic, kind-independent description: facts (key/value) and a table."""
    facts: list[list] = []
    cols: list[str] = []
    rows: list[list] = []

    def add(k, val):
        if val not in (None, "", []):
            facts.append([k, val])

    if kind in docs.DOC_TYPES:
        p = v.get("partner") or {}
        add("Partner", f"{p.get('code')} · {p.get('name')}" if p.get("code") else None)
        add("Document date", v.get("doc_date"))
        add("Due / delivery", v.get("due_date") or payload.get("due_date"))
        if v.get("base"):
            b = v["base"]
            add("Copied from", f"{docs.DOC_TYPES[b['document_type']].label} {b['doc_num']}")
        add("Reference", payload.get("reference"))
        add("Estimated total", _money(v.get("estimated_total")))
        if v.get("service"):
            cols = ["Account", "Description", "Amount"]
            rows = [[ln.get("account_code"), ln.get("description"), _money(ln.get("line_total"))] for ln in v["lines"]]
        else:
            cols = ["Item", "Qty", "Price", "Warehouse"]
            rows = [[f"{ln.get('item_code')} {ln.get('item_name') or ''}".strip(), ln.get("quantity"),
                     _money(ln.get("unit_price")) if ln.get("unit_price") is not None else "list price",
                     ln.get("warehouse_code") or "-"] for ln in v["lines"]]
    elif kind == TRANSFER:
        add("From", v.get("from_warehouse"))
        add("To", v.get("to_warehouse"))
        cols = ["Item", "Qty", "Available at source"]
        rows = [[f"{ln['item_code']} {ln.get('item_name') or ''}".strip(), ln["quantity"],
                 ln.get("available_at_source") if ln.get("available_at_source") is not None else "?"] for ln in v["lines"]]
    elif kind in validators.PAYMENT_SIDE:
        p = v.get("partner") or {}
        add("Partner", f"{p.get('code')} · {p.get('name')}")
        add("Method", (v.get("method") or "").replace("_", " "))
        add("Account", payload.get("account_code"))
        add("Total", _money(v.get("total")))
        cols = ["Invoice", "Open balance", "Paying"]
        rows = [[i["doc_num"], _money(i["open_balance"]), _money(i["amount"])] for i in v.get("invoices", [])]
    elif kind == "journal_entry":
        add("Date", payload.get("doc_date"))
        add("Memo", payload.get("memo"))
        add("Total", _money(v.get("total_debit")))
        cols = ["Account", "Debit", "Credit"]
        rows = [[f"{ln['account_code']} {ln.get('account_name') or ''}".strip(),
                 _money(ln["debit"]) if ln["debit"] else "", _money(ln["credit"]) if ln["credit"] else ""]
                for ln in v["lines"]]
    elif kind == "business_partner":
        for k, key in (("Code", "card_code"), ("Name", "card_name"), ("Type", "card_type"), ("Currency", "currency"),
                       ("Phone", "phone"), ("Email", "email")):
            add(k, payload.get(key))
    elif kind == "item":
        for k, key in (("Code", "item_code"), ("Name", "item_name"), ("Group", "item_group_code"),
                       ("Default warehouse", "default_warehouse")):
            add(k, payload.get(key))
        add("Flags", ", ".join(n for n, f in (("inventory", "inventory_item"), ("sales", "sales_item"),
                                              ("purchase", "purchase_item")) if payload.get(f, True)))
    elif kind == docs.ACTION:
        add("Action", docs.ACTION_LABEL.get(payload.get("action")))
        add("Document", payload.get("doc_num") or payload.get("doc_entry"))
        add("Partner", (v.get("partner") or {}).get("code"))
        add("Reason", payload.get("reason"))

    return {"facts": facts, "columns": cols, "rows": rows}


def decorate(p: dict, user: dict | None = None) -> dict:
    """Add display fields to a stored proposal."""
    kind, payload, v = p["kind"], p.get("payload") or {}, p.get("validation") or {}
    category = _category(kind, payload, v)
    draft = as_draft(kind, payload)
    approvable = bool(user) and security.has_permission(user["role"], security.CATEGORY_APPROVE.get(category, "")) \
        and (settings.ALLOW_SELF_APPROVAL or p["created_by"] != user["username"])
    return {**p, "label": docs.label_of(kind, payload), "category": category, "direct_post": not draft,
            "mode": "draft" if draft else "post", "approvable": approvable, "view": view_of(kind, payload, v),
            "sap": sap_block(p)}


def sap_block(p: dict) -> dict | None:
    """What to look for in SAP: the number a person types into SAP's Find box."""
    r = p.get("sap_result") or {}
    if not r or r.get("error"):
        return None
    return {"number": r.get("doc_num") if r.get("doc_num") is not None else r.get("key"),
            "doc_entry": r.get("doc_entry"), "object": r.get("object"), "mode": r.get("mode"),
            "text": r.get("reference"), "verified": r.get("verified_in_sap"),
            "posted_at": p.get("executed_at"), "total": r.get("sap_total")}


# ----------------------------------------------------------------------
# Decisions
# ----------------------------------------------------------------------
async def _load(store, pid):
    proposal = await store.get_proposal(pid)
    if proposal is None:
        raise ProposalError("Proposal not found.", 404)
    return proposal


def _require_permission(user: dict, proposal: dict):
    category = _category(proposal["kind"], proposal["payload"], proposal.get("validation"))
    need = security.CATEGORY_APPROVE.get(category)
    if need is None or not security.has_permission(user["role"], need):
        raise ProposalError("Your role is not allowed to decide this kind of proposal.", 403)


async def reject(store, pid: str, user: dict, note: str | None = None) -> dict:
    proposal = await _load(store, pid)
    _require_permission(user, proposal)

    if not await store.claim_proposal(pid, "rejected", user["username"], note):
        raise ProposalError(f"Proposal is already {proposal['status']}.", 409)

    await store.audit(user["username"], "proposal_rejected", pid, {"note": note})
    return decorate(await store.get_proposal(pid), user)


# ----------------------------------------------------------------------
# Reading the result back from SAP, and tracing it
# ----------------------------------------------------------------------
def _select_for(req: builders.Request) -> str:
    if req.verify_entity == "JournalEntries":
        return "JdtNum,Number"
    if req.key_field in ("CardCode", "ItemCode"):
        return req.key_field
    return "DocEntry,DocNum,DocTotal"


def _trace_field(req: builders.Request) -> str | None:
    """Which SAP field carries our proposal id (so a posting can be found again)."""
    ent = req.endpoint.split("(")[0]
    if ent == "JournalEntries":
        return "Reference2"
    if ent == "BusinessPartners":
        return "Notes"
    if ent == "Items":
        return "User_Text"
    if ent in ("IncomingPayments", "VendorPayments"):
        return "Remarks"
    if ent.endswith("Actions") or "(" in req.endpoint:
        return None
    return "Comments"


async def _read_back(sap, req: builders.Request, key) -> dict | None:
    lit = f"'{key}'" if req.verify_key_type == "str" else str(int(key))
    try:
        return await sap.get(f"{req.verify_entity}({lit})", params={"$select": _select_for(req)})
    except SAPServiceLayerError:
        return await sap.get(f"{req.verify_entity}({lit})", params={"$select": req.key_field})   # older patch levels


async def _verify(sap, req: builders.Request, created: dict, payload: dict):
    """Read the result back from SAP -> (verified, row). verified None = nothing to check (SAP replied 204)."""
    if req.verify_entity is None:
        return None, None

    if req.key_field is None:                    # close / cancel: check the document's new state
        entry = req.endpoint.split("(")[1].split(")")[0]
        row = await sap.get(f"{req.verify_entity}({entry})", params={"$select": "DocEntry,DocumentStatus,Cancelled"})
        if payload.get("action") == "close":
            return str(row.get("DocumentStatus")) == "bost_Close", row
        return (yes(row.get("Cancelled")) or str(row.get("DocumentStatus")) == "bost_Close"), row

    key = created.get(req.key_field)
    if key is None:
        return False, None
    row = await _read_back(sap, req, key)
    return str(row.get(req.key_field)) == str(key), row


async def find_posted(sap, req: builders.Request, pid: str) -> dict | None:
    """Did a posting for this proposal already reach SAP? Looks for the proposal id we stamp in every
    document. Used after a timeout and before a retry, so nothing is ever posted twice."""
    field = _trace_field(req)
    if field is None or req.verify_entity is None or req.key_field is None:
        return None
    sel = f"{req.key_field},{field}" if req.key_field != field else field
    try:
        res = await sap.get(req.verify_entity, params={
            "$select": sel, "$filter": f"contains({field},'{pid}')", "$orderby": f"{req.key_field} desc", "$top": 5})
    except SAPServiceLayerError:
        return None
    for row in (res or {}).get("value", []):
        if pid in str(row.get(field) or ""):
            return row
    return None


def _result(kind: str, payload: dict, req: builders.Request, mode: str, created: dict, row: dict | None,
            verified, validation: dict) -> dict:
    """Everything worth knowing about what SAP now holds, in one place."""
    row = {**(created or {}), **(row or {})}
    entity = req.endpoint.split("(")[0]
    label = docs.label_of(kind, payload)
    doc_entry, doc_num = row.get("DocEntry"), row.get("DocNum")
    key = row.get(req.key_field) if req.key_field else None

    if kind == "journal_entry":
        doc_entry = row.get("JdtNum")
        doc_num = row.get("Number") if row.get("Number") is not None else row.get("JdtNum")
        ref = f"Journal entry no. {doc_num}" + (f" (TransId {doc_entry})" if doc_entry not in (None, doc_num) else "")
    elif kind in ("business_partner", "item"):
        doc_entry = doc_num = None
        ref = f"{label}: {key}"
    elif kind == docs.ACTION:
        act = payload.get("action")
        ref = f"{docs.ACTION_LABEL.get(act, 'Action')} done on " + str(payload.get("doc_num") or payload.get("doc_entry"))
        doc_entry = payload.get("doc_entry") if payload.get("doc_entry") is not None else doc_entry
    else:
        what = ("Draft " + label.lower()) if mode == "draft" and kind in docs.DOC_TYPES else label
        if mode == "draft" and kind == "stock_transfer":
            what = "Inventory transfer request"
        ref = f"{what} no. {doc_num}" if doc_num is not None else f"{what} (entry {doc_entry})"
        if doc_num is not None and doc_entry is not None:
            ref += f" (DocEntry {doc_entry})"

    out = {"endpoint": entity, "object": label, "mode": mode, "doc_entry": doc_entry, "doc_num": doc_num,
           "key": key, "reference": ref, "verified_in_sap": verified}
    total, est = row.get("DocTotal"), (validation or {}).get("estimated_total")
    if isinstance(total, (int, float)):
        out["sap_total"] = total
        if isinstance(est, (int, float)) and est and abs(total - est) > max(0.01, abs(est) * 0.01):
            out["total_differs"] = f"SAP total {total:,.2f} differs from the estimate {est:,.2f} (prices, tax or discounts)."
    return out


def _unknown_outcome(exc: Exception) -> bool:
    """True when we cannot tell whether SAP processed the request (timeout / connection lost / 5xx)."""
    code = getattr(exc, "status_code", None)
    return not isinstance(exc, SAPServiceLayerError) or code is None or code >= 500


async def _finish_ok(store, user_name, pid, result, recovered=False):
    if recovered:
        result["recovered"] = True
    await store.finish_proposal(pid, "executed", result)
    await store.audit(user_name, "execution_ok", pid, result)


async def approve(store, sap, pid: str, user: dict, note: str | None = None) -> dict:
    proposal = await _load(store, pid)
    kind, payload = proposal["kind"], proposal["payload"]
    _require_permission(user, proposal)

    if not settings.ALLOW_SELF_APPROVAL and proposal["created_by"] == user["username"]:
        await store.audit(user["username"], "approval_denied", pid, {"reason": "self-approval"}, ok=False)
        raise ProposalError("Segregation of duties: you cannot approve your own proposal.", 403)

    if proposal["status"] != "pending":
        raise ProposalError(f"Proposal is already {proposal['status']}.", 409)

    draft = as_draft(kind, payload)
    if not draft and not settings.ALLOW_DIRECT_POSTING:
        raise ProposalError("Direct posting is switched off (ALLOW_DIRECT_POSTING=false).", 403)

    # SAP may have changed since the proposal was made: validate again.
    validation = await validators.validate(sap, kind, payload, not draft)
    if not validation["ok"]:
        raise ProposalError("Proposal no longer valid: " + " ".join(validation["errors"]), 422)

    # Atomic claim: two simultaneous approvals cannot both post.
    if not await store.claim_proposal(pid, "approved", user["username"], note):
        raise ProposalError("Proposal was just decided by someone else.", 409)

    mode = "draft" if draft else "post"
    req = builders.build_request(kind, payload, validation, pid, user["username"], draft)
    await store.audit(user["username"], "proposal_approved", pid, {"endpoint": req.endpoint, "mode": mode, "kind": kind})

    try:
        # a previous attempt may have reached SAP without us hearing back: never post twice
        existing = await find_posted(sap, req, pid) if proposal.get("sap_result") else None
        if existing:
            created, recovered = {req.key_field: existing.get(req.key_field)}, True
        else:
            created, recovered = await sap.post(req.endpoint, req.body), False
        try:
            verified, row = await _verify(sap, req, created, payload)
        except SAPServiceLayerError:
            verified, row = False, None

        await _finish_ok(store, user["username"], pid,
                         _result(kind, payload, req, mode, created, row, verified, validation), recovered)

    except Exception as exc:                                  # SAP refused, or the outcome is unknown
        endpoint = req.endpoint.split("(")[0]
        result = {"endpoint": endpoint, "mode": mode, "error": str(exc) if isinstance(exc, SAPServiceLayerError)
                  else "Unexpected error while posting; check SAP before retrying."}
        if not isinstance(exc, SAPServiceLayerError):
            log.exception("Posting proposal %s crashed", pid)
        if _unknown_outcome(exc):
            found = None
            try:
                found = await find_posted(sap, req, pid)
            except Exception:                                 # SAP still unreachable
                log.warning("Could not check SAP for proposal %s after a failed post", pid)
            if found:                                         # it did go through: record it
                try:
                    verified, row = await _verify(sap, req, {req.key_field: found.get(req.key_field)}, payload)
                except Exception:
                    verified, row = False, None
                await _finish_ok(store, user["username"], pid, _result(
                    kind, payload, req, mode, {req.key_field: found.get(req.key_field)}, row, verified, validation),
                    recovered=True)
                return decorate(await store.get_proposal(pid), user)
            result["unknown_outcome"] = True
            result["error"] += " SAP did not confirm whether the document was created. " \
                               "MIKE checked and found nothing, but verify in SAP (search the comments for " \
                               f"{pid}) before retrying."
        await store.finish_proposal(pid, "failed", result)
        await store.audit(user["username"], "execution_failed", pid, result, ok=False)

    return decorate(await store.get_proposal(pid), user)


async def retry(store, sap, pid: str, user: dict, note: str | None = None) -> dict:
    """Try a failed proposal again. Checks SAP first so a document that did arrive is never posted twice."""
    proposal = await _load(store, pid)
    _require_permission(user, proposal)
    if proposal["status"] != "failed":
        raise ProposalError(f"Only failed proposals can be retried (this one is {proposal['status']}).", 409)

    kind, payload = proposal["kind"], proposal["payload"]
    draft = as_draft(kind, payload)
    try:
        validation = await validators.validate(sap, kind, payload, not draft)
        req = builders.build_request(kind, payload, validation, pid, user["username"], draft) if validation["ok"] else None
        found = await find_posted(sap, req, pid) if req else None
    except SAPServiceLayerError:
        found, req, validation = None, None, {}
    if found and req:
        if not await store.set_proposal_status(pid, "failed", "approved"):
            raise ProposalError("Proposal was just changed by someone else.", 409)
        verified, row = await _verify(sap, req, {req.key_field: found.get(req.key_field)}, payload)
        await _finish_ok(store, user["username"], pid, _result(
            kind, payload, req, "draft" if draft else "post", {req.key_field: found.get(req.key_field)}, row, verified,
            validation), recovered=True)
        await store.audit(user["username"], "proposal_recovered", pid, {"found": found})
        return decorate(await store.get_proposal(pid), user)

    if not await store.set_proposal_status(pid, "failed", "pending"):
        raise ProposalError("Proposal was just changed by someone else.", 409)
    await store.audit(user["username"], "proposal_retry", pid, {})
    return await approve(store, sap, pid, user, note)


async def recover_stuck(store, sap, older_than_minutes: int = 3) -> int:
    """A restart or crash during posting leaves a proposal 'approved' forever. Resolve each one by asking SAP."""
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=older_than_minutes)).isoformat(timespec="seconds")
    fixed = 0
    for p in await store.stuck_proposals(cutoff):
        kind, payload = p["kind"], p["payload"]
        draft = as_draft(kind, payload)
        mode = "draft" if draft else "post"
        try:
            validation = await validators.validate(sap, kind, payload, not draft)
            req = builders.build_request(kind, payload, validation, p["id"], p.get("decided_by") or "system", draft)
            found = await find_posted(sap, req, p["id"])
        except Exception:
            continue                                           # SAP unreachable: try again next time
        if found:
            verified, row = await _verify(sap, req, {req.key_field: found.get(req.key_field)}, payload)
            await _finish_ok(store, p.get("decided_by") or "system", p["id"], _result(
                kind, payload, req, mode, {req.key_field: found.get(req.key_field)}, row, verified, validation), True)
        else:
            res = {"mode": mode, "unknown_outcome": False,
                   "error": "Posting was interrupted before SAP replied, and nothing was found in SAP. Safe to retry."}
            await store.finish_proposal(p["id"], "failed", res)
            await store.audit("system", "execution_failed", p["id"], res, ok=False)
        fixed += 1
    return fixed
