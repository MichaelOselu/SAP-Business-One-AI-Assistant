"""Catalogue of everything the assistant can PREPARE for approval, and how each kind maps to SAP.

Three groups:
  * marketing documents (sales / purchasing) and goods receipts/issues  -> DocType
  * stock transfers, payments, journal entries, master data             -> special kinds
  * actions on existing documents (close, cancel, save a draft as real)  -> "document_action"

Every kind belongs to a CATEGORY (sales, purchasing, inventory, finance, masterdata); roles are
granted propose/approve rights per category (core/security.py).
"""
from dataclasses import dataclass

SALES, PURCHASING, INVENTORY, FINANCE, MASTERDATA = "sales", "purchasing", "inventory", "finance", "masterdata"
CATEGORIES = (SALES, PURCHASING, INVENTORY, FINANCE, MASTERDATA)


@dataclass(frozen=True)
class DocType:
    key: str
    label: str
    category: str
    entity: str                 # Service Layer entity used to create / read it
    object_code: str | None     # DocObjectCode for Drafts; None = SAP offers no draft through this route
    party: str | None           # "customer" | "supplier" | None
    obj_type: int | None        # SAP object type, used as BaseType when copying from another document
    stock: str | None = None    # "in" | "out": the document moves inventory
    kind: str = "marketing"     # "marketing" | "inventory_entry"
    price_required: bool = False

    @property
    def draftable(self) -> bool:
        return self.object_code is not None


def _d(*a, **k):
    return DocType(*a, **k)


DOC_TYPES: dict[str, DocType] = {t.key: t for t in [
    # ---- sales ----
    _d("sales_quotation", "Sales quotation", SALES, "Quotations", "oQuotations", "customer", 23),
    _d("sales_order", "Sales order", SALES, "Orders", "oOrders", "customer", 17),
    _d("delivery", "Delivery", SALES, "DeliveryNotes", "oDeliveryNotes", "customer", 15, "out"),
    _d("sales_invoice", "A/R invoice", SALES, "Invoices", "oInvoices", "customer", 13, "out"),
    _d("sales_return", "Sales return", SALES, "Returns", "oReturns", "customer", 16, "in"),
    _d("sales_credit_memo", "A/R credit memo", SALES, "CreditNotes", "oCreditNotes", "customer", 14, "in"),
    _d("sales_down_payment", "A/R down payment invoice", SALES, "DownPayments", "oDownPayments", "customer", 203),
    # ---- purchasing ----
    _d("purchase_request", "Purchase request", PURCHASING, "PurchaseRequests", "oPurchaseRequest", None, 1470000113),
    _d("purchase_quotation", "Purchase quotation", PURCHASING, "PurchaseQuotations", "oPurchaseQuotations", "supplier", 540000006),
    _d("purchase_order", "Purchase order", PURCHASING, "PurchaseOrders", "oPurchaseOrders", "supplier", 22),
    _d("goods_receipt_po", "Goods receipt PO", PURCHASING, "PurchaseDeliveryNotes", "oPurchaseDeliveryNotes", "supplier", 20, "in"),
    _d("purchase_invoice", "A/P invoice", PURCHASING, "PurchaseInvoices", "oPurchaseInvoices", "supplier", 18, "in"),
    _d("goods_return", "Goods return", PURCHASING, "PurchaseReturns", "oPurchaseReturns", "supplier", 21, "out"),
    _d("purchase_credit_memo", "A/P credit memo", PURCHASING, "PurchaseCreditNotes", "oPurchaseCreditNotes", "supplier", 19, "out"),
    _d("purchase_down_payment", "A/P down payment invoice", PURCHASING, "PurchaseDownPayments", "oPurchaseDownPayments", "supplier", 204),
    # ---- inventory (no draft route: posted directly after approval) ----
    _d("goods_receipt", "Goods receipt", INVENTORY, "InventoryGenEntries", None, None, 59, "in", "inventory_entry", True),
    _d("goods_issue", "Goods issue", INVENTORY, "InventoryGenExits", None, None, 60, "out", "inventory_entry"),
]}

# Which documents may be copied into which (SAP's document flow).
BASE_ALLOWED: dict[str, set[str]] = {
    "sales_order": {"sales_quotation"},
    "delivery": {"sales_order", "sales_quotation"},
    "sales_invoice": {"delivery", "sales_order", "sales_quotation", "sales_down_payment"},
    "sales_return": {"delivery", "sales_invoice"},
    "sales_credit_memo": {"sales_invoice", "sales_return", "delivery"},
    "purchase_quotation": {"purchase_request"},
    "purchase_order": {"purchase_request", "purchase_quotation"},
    "goods_receipt_po": {"purchase_order", "purchase_quotation"},
    "purchase_invoice": {"goods_receipt_po", "purchase_order", "purchase_down_payment"},
    "goods_return": {"goods_receipt_po", "purchase_invoice"},
    "purchase_credit_memo": {"purchase_invoice", "goods_return", "goods_receipt_po"},
}

# Special (non-DocType) kinds: key -> (label, category, entity, can_draft)
SPECIAL: dict[str, tuple[str, str, str, bool]] = {
    "stock_transfer": ("Stock transfer", INVENTORY, "StockTransfers", True),      # draft = transfer REQUEST
    "incoming_payment": ("Incoming payment", FINANCE, "IncomingPayments", False),
    "outgoing_payment": ("Outgoing payment", FINANCE, "VendorPayments", False),
    "journal_entry": ("Journal entry", FINANCE, "JournalEntries", False),
    "business_partner": ("Business partner", MASTERDATA, "BusinessPartners", False),
    "item": ("Item master data", MASTERDATA, "Items", False),
}
ACTION = "document_action"
ACTIONS = ("close", "cancel", "post_draft")
ACTION_LABEL = {"close": "Close", "cancel": "Cancel", "post_draft": "Post draft as real document"}


def all_kinds() -> list[str]:
    return [*DOC_TYPES, *SPECIAL, ACTION]


def label_of(kind: str, payload: dict | None = None) -> str:
    if kind in DOC_TYPES:
        return DOC_TYPES[kind].label
    if kind in SPECIAL:
        return SPECIAL[kind][0]
    if kind == ACTION:
        act = (payload or {}).get("action")
        target = (payload or {}).get("document_type")
        tl = DOC_TYPES[target].label if target in DOC_TYPES else ("Draft" if target == "draft" else "document")
        return f"{ACTION_LABEL.get(act, 'Action')} · {tl}"
    return kind


def category_of(kind: str, payload: dict | None = None) -> str | None:
    if kind in DOC_TYPES:
        return DOC_TYPES[kind].category
    if kind in SPECIAL:
        return SPECIAL[kind][1]
    if kind == ACTION:
        target = (payload or {}).get("document_type")
        if target in DOC_TYPES:
            return DOC_TYPES[target].category
        return (payload or {}).get("draft_category")     # set during validation for drafts
    return None


def is_draftable(kind: str, payload: dict | None = None) -> bool:
    """True when approval creates something reviewable (a draft or a transfer request) instead of posting."""
    if kind in DOC_TYPES:
        return DOC_TYPES[kind].draftable
    if kind in SPECIAL:
        return SPECIAL[kind][3]
    return False        # actions act on SAP directly


def draft_object_codes() -> dict[str, str]:
    """DocObjectCode -> doc type key (to recognise what a draft in SAP is)."""
    return {t.object_code: t.key for t in DOC_TYPES.values() if t.object_code}
