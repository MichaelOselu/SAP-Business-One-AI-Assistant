"""Turn a validated proposal into the exact Service Layer request.

build_request() returns a Request(endpoint, body, key_field, verify_entity):
  endpoint       where to POST (a path, or an action such as Invoices(5)/Cancel)
  body           JSON body
  key_field      which field of SAP's reply identifies the new record (DocEntry, JdtNum, CardCode...)
  verify_entity  entity to GET the new record from afterwards (None when SAP replies 204)
Entity and field names follow the SAP Business One Service Layer; adjust here if your patch level differs.
"""
from dataclasses import dataclass
from datetime import date, timedelta

from app.core.config import settings
from app.services import documents as docs
from app.services.validators import BP_TYPES, PAYMENT_SIDE

LEAD_TIME_KINDS = {"purchase_order", "purchase_request", "purchase_quotation"}


@dataclass
class Request:
    endpoint: str
    body: dict
    key_field: str | None = "DocEntry"
    verify_entity: str | None = None
    verify_key_type: str = "int"


def footer(pid: str, approver: str) -> str:
    return f"[AI Assistant proposal {pid}; approved by {approver}]"


def comments(payload: dict, pid: str, approver: str, field: str = "comments") -> str:
    base = (payload.get(field) or "").strip()
    return f"{base} {footer(pid, approver)}".strip()[:254]


def _yn(flag) -> str:
    return "tYES" if flag else "tNO"


def build_document(kind, payload, v, pid, approver, draft: bool) -> Request:
    dt = docs.DOC_TYPES[kind]
    today = date.today()
    doc_date = v.get("doc_date") or today.isoformat()

    due = v.get("due_date")
    if not due:
        lead = settings.DEFAULT_LEAD_TIME_DAYS if kind in LEAD_TIME_KINDS else 0
        due = (date.fromisoformat(doc_date) + timedelta(days=lead)).isoformat()

    base = v.get("base")
    base_type = docs.DOC_TYPES[base["document_type"]].obj_type if base else None

    lines = []
    for ln in v["lines"]:
        row: dict = {}
        if v.get("service"):
            row.update(AccountCode=ln["account_code"], ItemDescription=ln["description"], LineTotal=ln["line_total"])
        else:
            row.update(ItemCode=ln["item_code"], Quantity=ln["quantity"])
            if ln.get("unit_price") is not None:
                row["UnitPrice"] = ln["unit_price"]
            if ln.get("discount_percent"):
                row["DiscountPercent"] = ln["discount_percent"]
            if ln.get("warehouse_code"):
                row["WarehouseCode"] = ln["warehouse_code"]
        if base and ln.get("base_line") is not None:
            row.update(BaseType=base_type, BaseEntry=base["doc_entry"], BaseLine=ln["base_line"])
        lines.append(row)

    if dt.kind == "inventory_entry":
        body = {"DocDate": doc_date, "Comments": comments(payload, pid, approver), "DocumentLines": lines}
        if payload.get("reference"):
            body["Reference2"] = str(payload["reference"])[:100]
        return Request(dt.entity, body, "DocEntry", dt.entity)

    body = {"DocDate": doc_date, "DocDueDate": due, "TaxDate": doc_date,
            "Comments": comments(payload, pid, approver), "DocumentLines": lines}
    if v.get("partner"):
        body["CardCode"] = v["partner"]["code"]
    if payload.get("reference"):
        body["NumAtCard"] = str(payload["reference"])[:100]
    if payload.get("currency"):
        body["DocCurrency"] = payload["currency"]
    if v.get("service"):
        body["DocType"] = "dDocument_Service"

    if draft:
        body["DocObjectCode"] = dt.object_code
        return Request("Drafts", body, "DocEntry", "Drafts")
    return Request(dt.entity, body, "DocEntry", dt.entity)


def build_transfer(payload, v, pid, approver, draft: bool) -> Request:
    lines = [{"ItemCode": ln["item_code"], "Quantity": ln["quantity"],
              "FromWarehouseCode": v["from_warehouse"], "WarehouseCode": v["to_warehouse"]} for ln in v["lines"]]
    body = {"DocDate": date.today().isoformat(), "FromWarehouse": v["from_warehouse"], "ToWarehouse": v["to_warehouse"],
            "Comments": comments(payload, pid, approver), "StockTransferLines": lines}
    # A transfer REQUEST moves no stock: it is the safe 'draft'.
    entity = "InventoryTransferRequests" if draft else "StockTransfers"
    return Request(entity, body, "DocEntry", entity)


def build_payment(kind, payload, v, pid, approver) -> Request:
    entity = docs.SPECIAL[kind][2]
    incoming = kind == "incoming_payment"
    body = {
        "CardCode": v["partner"]["code"],
        "DocType": "rCustomer" if incoming else "rSupplier",
        "DocDate": payload.get("doc_date") or date.today().isoformat(),
        "Remarks": comments(payload, pid, approver),
    }
    if payload.get("reference"):
        body["CounterReference"] = str(payload["reference"])[:100]

    if v["method"] == "cash":
        body.update(CashAccount=payload["account_code"], CashSum=v["total"])
    else:
        body.update(TransferAccount=payload["account_code"], TransferSum=v["total"],
                    TransferDate=body["DocDate"])

    if v["invoices"]:
        inv_type = "it_Invoice" if PAYMENT_SIDE[kind][1] == "sales_invoice" else "it_PurchaseInvoice"
        body["PaymentInvoices"] = [{"DocEntry": i["doc_entry"], "SumApplied": i["amount"], "InvoiceType": inv_type}
                                   for i in v["invoices"]]
    return Request(entity, body, "DocEntry", entity)


def build_journal(payload, v, pid, approver) -> Request:
    d = payload.get("doc_date") or date.today().isoformat()
    lines = []
    for ln in v["lines"]:
        row = {"AccountCode": ln["account_code"], "Debit": ln["debit"], "Credit": ln["credit"]}
        if ln.get("description"):
            row["LineMemo"] = str(ln["description"])[:50]
        if ln.get("partner_code"):
            row["ShortName"] = ln["partner_code"]
        lines.append(row)

    body = {"ReferenceDate": d, "DueDate": d, "TaxDate": d,
            "Memo": str(payload.get("memo") or "AI Assistant entry")[:50],
            "JournalEntryLines": lines}
    if payload.get("reference"):
        body["Reference"] = str(payload["reference"])[:100]
    body["Reference2"] = pid[:100]            # traceability back to the proposal (the Memo is only 50 chars)
    return Request("JournalEntries", body, "JdtNum", "JournalEntries")


def build_business_partner(payload, v, pid, approver) -> Request:
    body = {"CardName": v["card_name"], "CardType": BP_TYPES[v["card_type"]],
            "Notes": footer(pid, approver)}
    if v.get("card_code"):
        body["CardCode"] = v["card_code"]
    for src, dst in (("group_code", "GroupCode"), ("currency", "Currency"), ("phone", "Phone1"),
                     ("email", "EmailAddress"), ("payment_terms_code", "PayTermsGrpCode"),
                     ("federal_tax_id", "FederalTaxID")):
        if payload.get(src) not in (None, ""):
            body[dst] = payload[src]
    return Request("BusinessPartners", body, "CardCode", "BusinessPartners", "str")


def build_item(payload, v, pid, approver) -> Request:
    body = {"ItemCode": v["item_code"], "ItemName": v["item_name"][:100],
            "InventoryItem": _yn(payload.get("inventory_item", True)),
            "SalesItem": _yn(payload.get("sales_item", True)),
            "PurchaseItem": _yn(payload.get("purchase_item", True)),
            "User_Text": footer(pid, approver)}
    for src, dst in (("item_group_code", "ItemsGroupCode"), ("default_warehouse", "DefaultWarehouse")):
        if payload.get(src) not in (None, ""):
            body[dst] = payload[src]
    return Request("Items", body, "ItemCode", "Items", "str")


def build_action(payload, v, pid, approver) -> Request:
    action = payload["action"]
    if action == "post_draft":
        return Request(f"Drafts({int(v['doc_entry'])})/SaveDraftToDocument", {}, None, None)
    return Request(f"{v['entity']}({int(v['doc_entry'])})/{action.capitalize()}", {}, None, v["entity"])


def build_request(kind: str, payload: dict, v: dict, pid: str, approver: str, draft: bool) -> Request:
    if kind in docs.DOC_TYPES:
        return build_document(kind, payload, v, pid, approver, draft)
    if kind == "stock_transfer":
        return build_transfer(payload, v, pid, approver, draft)
    if kind in PAYMENT_SIDE:
        return build_payment(kind, payload, v, pid, approver)
    if kind == "journal_entry":
        return build_journal(payload, v, pid, approver)
    if kind == "business_partner":
        return build_business_partner(payload, v, pid, approver)
    if kind == "item":
        return build_item(payload, v, pid, approver)
    if kind == docs.ACTION:
        return build_action(payload, v, pid, approver)
    raise KeyError(kind)
