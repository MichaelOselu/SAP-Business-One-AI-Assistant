"""Pre-flight checks for every kind of proposal. Read-only: these only GET from SAP.

Each validator returns a dict:
    ok, errors[], warnings[], lines[], summary fields..., category (for actions)
and never raises for a business-rule problem; it reports it in `errors`.
Run once when the proposal is created and again when it is approved.
"""
import re
from datetime import date

from app.integrations import odata
from app.integrations.sap_service_layer import SAPServiceLayerError
from app.services import documents as docs

MAX_LINES = 50
MAX_QTY = 1_000_000
MAX_AMOUNT = 1_000_000_000
EPS = 0.005


# ----------------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------------
async def try_get(sap, entity: str, key, select: str | None = None, key_type: str = "str"):
    """Fetch one record by key; None if it does not exist."""
    if key is None or not str(key).strip():
        return None

    path = f"{entity}({odata.key_literal(str(key).strip(), key_type)})"

    try:
        return await sap.get(path, params={"$select": select} if select else None)
    except SAPServiceLayerError as exc:
        if exc.status_code == 404 or "no matching" in str(exc).lower():
            return None
        raise
    except odata.QueryError:
        return None


async def find_by_docnum(sap, entity: str, doc_num, select: str):
    """Find one document by its DocNum (the number people see in SAP)."""
    try:
        n = int(str(doc_num).strip())
    except (TypeError, ValueError):
        return None

    data = await sap.get(entity, params={"$filter": f"DocNum eq {n}", "$select": select, "$top": 5})
    for row in (data or {}).get("value", []):
        if str(row.get("DocNum")) == str(n):
            return row
    return None


def yes(value) -> bool:
    return str(value).lower() in {"tyes", "yes", "y", "true"}


def no(value) -> bool:
    """Explicit 'no'. A field SAP did not return is not treated as a no."""
    return str(value).lower() in {"tno", "no", "n", "false"}


def num(value, label, errors, *, positive=True, limit=MAX_QTY):
    try:
        n = float(value)
    except (TypeError, ValueError):
        errors.append(f"{label} must be a number")
        return None
    if positive and n <= 0:
        errors.append(f"{label} must be greater than zero")
        return None
    if n < 0:
        errors.append(f"{label} cannot be negative")
        return None
    if n > limit:
        errors.append(f"{label} exceeds the safety limit of {limit:,}")
        return None
    return n


def iso_date(value, label, errors):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        errors.append(f"{label} must be YYYY-MM-DD")
        return None


def _result(errors, warnings, **extra):
    return {"ok": not errors, "errors": errors, "warnings": warnings, **extra}


async def _account(sap, code, label, errors):
    acc = await try_get(sap, "ChartOfAccounts", code, "Code,Name,ActiveAccount,AccountType")
    if acc is None:
        errors.append(f"{label}: account '{code}' was not found in the chart of accounts.")
        return None
    if no(acc.get("ActiveAccount")):
        errors.append(f"{label}: account '{code}' is inactive.")
    return acc


async def _warehouse(sap, code, label, errors):
    w = await try_get(sap, "Warehouses", code, "WarehouseCode,WarehouseName,Inactive")
    if w is None:
        errors.append(f"{label}: warehouse '{code}' was not found.")
    elif yes(w.get("Inactive")):
        errors.append(f"{label}: warehouse '{code}' is inactive.")
    return w


def _available(item, wh):
    for w in item.get("ItemWarehouseInfoCollection") or []:
        if w.get("WarehouseCode") == wh:
            return float(w.get("InStock") or 0) - float(w.get("Committed") or 0)
    return None


async def _partner(sap, code, want, label, errors, warnings):
    bp = await try_get(sap, "BusinessPartners", code,
                       "CardCode,CardName,CardType,Valid,Frozen,Currency,CreditLimit,CurrentAccountBalance")
    if bp is None:
        errors.append(f"{label} '{code}' was not found in SAP.")
        return None

    wanted_type = {"customer": "cCustomer", "supplier": "cSupplier"}[want]
    if bp.get("CardType") != wanted_type:
        errors.append(f"'{bp.get('CardCode')}' is not a {want} (type {bp.get('CardType')}).")
    if no(bp.get("Valid")):
        errors.append(f"{label} '{bp.get('CardCode')}' is inactive.")
    if yes(bp.get("Frozen")):
        errors.append(f"{label} '{bp.get('CardCode')}' is frozen.")
    return bp


# ----------------------------------------------------------------------
# marketing documents + goods receipt / issue
# ----------------------------------------------------------------------
async def _load_base(sap, dt, copy_from, errors):
    """Resolve copy_from -> (base_type_key, base_header) or (None, None)."""
    if not copy_from:
        return None, None

    key = copy_from.get("document_type")
    base_dt = docs.DOC_TYPES.get(key)

    if base_dt is None:
        errors.append(f"copy_from: unknown document type '{key}'.")
        return None, None
    if key not in docs.BASE_ALLOWED.get(dt.key, set()):
        allowed = ", ".join(sorted(docs.BASE_ALLOWED.get(dt.key, set()))) or "none"
        errors.append(f"A {dt.label} cannot be created from a {base_dt.label} (allowed: {allowed}).")
        return None, None

    head = await find_by_docnum(sap, base_dt.entity, copy_from.get("doc_num"),
                                "DocEntry,DocNum,CardCode,DocumentStatus,Cancelled,DocumentLines")
    if head is None:
        errors.append(f"{base_dt.label} no. {copy_from.get('doc_num')} was not found.")
        return None, None
    if yes(head.get("Cancelled")):
        errors.append(f"{base_dt.label} {head.get('DocNum')} is cancelled.")
    if str(head.get("DocumentStatus")) == "bost_Close":
        errors.append(f"{base_dt.label} {head.get('DocNum')} is already closed (nothing left to copy).")
    return base_dt, head


def _remaining(bl):
    for k in ("RemainingOpenQuantity", "OpenQuantity"):
        if bl.get(k) is not None:
            return float(bl[k])
    return float(bl.get("Quantity") or 0)


async def validate_document(sap, kind: str, payload: dict, direct: bool = False) -> dict:
    dt = docs.DOC_TYPES[kind]
    errors: list[str] = []
    warnings: list[str] = []
    lines_in = list(payload.get("lines") or [])
    service = bool(payload.get("service"))
    is_entry = dt.kind == "inventory_entry"

    if service and is_entry:
        errors.append(f"A {dt.label} cannot be a service document.")

    # ---- dates
    today = date.today()
    doc_date = iso_date(payload.get("doc_date"), "doc_date", errors) or today
    due = iso_date(payload.get("due_date"), "due_date", errors)
    if due and due < doc_date:
        errors.append("due_date is before the document date.")

    # ---- base document (copy from)
    base_dt, base = await _load_base(sap, dt, payload.get("copy_from"), errors)
    base_lines = {}
    if base:
        base_lines = {int(bl.get("LineNum", i)): bl for i, bl in enumerate(base.get("DocumentLines") or [])}
        if not lines_in:           # copy everything that is still open
            for n, bl in base_lines.items():
                rem = _remaining(bl)
                if str(bl.get("LineStatus")) != "bost_Close" and rem > 0:
                    lines_in.append({"base_line": n, "quantity": rem})
            if not lines_in:
                errors.append("The base document has no open lines to copy.")

    # ---- partner
    party = None
    code = payload.get("partner_code") or (base or {}).get("CardCode")
    if dt.party:
        if not code:
            errors.append(f"A {dt.label} needs a {dt.party} (partner_code).")
        else:
            party = await _partner(sap, code, dt.party, dt.party.capitalize(), errors, warnings)
            if party and base and base.get("CardCode") != party.get("CardCode"):
                errors.append(f"The base document belongs to {base.get('CardCode')}, not {party.get('CardCode')}.")
    elif code:
        warnings.append(f"A {dt.label} has no business partner; partner_code was ignored.")

    # ---- lines
    if not lines_in:
        errors.append(f"A {dt.label} needs at least one line.")
    if len(lines_in) > MAX_LINES:
        errors.append(f"Too many lines (max {MAX_LINES}).")

    resolved, seen, total, priced_all = [], set(), 0.0, True
    needs_flag = {"customer": "SalesItem", "supplier": "PurchaseItem"}.get(dt.party or "")
    if dt.key == "purchase_request":
        needs_flag = "PurchaseItem"

    for i, ln in enumerate(lines_in[:MAX_LINES], start=1):
        label = f"Line {i}"
        row = {"item_code": None, "item_name": None, "quantity": None, "unit_price": None, "discount_percent": None,
               "warehouse_code": None, "account_code": None, "description": ln.get("description"),
               "line_total": None, "base_line": None}
        bl = None

        if ln.get("base_line") is not None:
            if not base:
                errors.append(f"{label}: base_line given but no copy_from document.")
                continue
            bl = base_lines.get(int(ln["base_line"]))
            if bl is None:
                errors.append(f"{label}: the base document has no line {ln['base_line']}.")
                continue
            row["base_line"] = int(ln["base_line"])
        elif base:
            errors.append(f"{label}: when copying from a document every line needs base_line.")
            continue

        # -- service line
        if service:
            acc = ln.get("account_code")
            amount = num(ln.get("line_total"), f"{label} line_total", errors, limit=MAX_AMOUNT)
            if not acc:
                errors.append(f"{label}: a service line needs account_code.")
            else:
                await _account(sap, acc, label, errors)
            if not ln.get("description"):
                errors.append(f"{label}: a service line needs a description.")
            row.update(account_code=acc, line_total=amount)
            if amount:
                total += amount
            resolved.append(row)
            continue

        # -- item line
        item_code = ln.get("item_code") or (bl or {}).get("ItemCode")
        qty = num(ln.get("quantity"), f"{label} quantity", errors)
        if bl and qty is not None and qty - _remaining(bl) > 1e-9:
            errors.append(f"{label}: only {_remaining(bl):g} of {item_code} is still open on the base document "
                          f"(requested {qty:g}).")
        if bl and ln.get("item_code") and ln["item_code"] != bl.get("ItemCode"):
            errors.append(f"{label}: base line {row['base_line']} is item {bl.get('ItemCode')}, not {ln['item_code']}.")

        price = None
        if ln.get("unit_price") is not None:
            price = num(ln["unit_price"], f"{label} unit_price", errors, positive=False, limit=MAX_AMOUNT)
        disc = None
        if ln.get("discount_percent") is not None:
            disc = num(ln["discount_percent"], f"{label} discount_percent", errors, positive=False, limit=100)

        if item_code in seen and not bl:
            warnings.append(f"{label}: item {item_code} appears more than once.")
        seen.add(item_code)

        item = await try_get(sap, "Items", item_code,
                             "ItemCode,ItemName,Valid,Frozen,SalesItem,PurchaseItem,InventoryItem,"
                             "ManageBatchNumbers,ManageSerialNumbers,DefaultWarehouse,ItemWarehouseInfoCollection")
        if item is None:
            errors.append(f"{label}: item '{item_code}' was not found.")
            continue
        if no(item.get("Valid")) or yes(item.get("Frozen")):
            errors.append(f"{label}: item '{item_code}' is inactive or frozen.")
        if needs_flag and no(item.get(needs_flag)):
            errors.append(f"{label}: item '{item_code}' is not flagged as a {'sales' if needs_flag == 'SalesItem' else 'purchase'} item.")
        if dt.stock and no(item.get("InventoryItem")):
            errors.append(f"{label}: item '{item_code}' is not an inventory item, so it cannot move stock.")

        # warehouse
        whs = ln.get("warehouse_code") or (bl or {}).get("WarehouseCode") or item.get("DefaultWarehouse") or None
        if ln.get("warehouse_code"):
            await _warehouse(sap, ln["warehouse_code"], label, errors)
        if not whs and (dt.stock or is_entry) and not bl:
            (errors if is_entry else warnings).append(
                f"{label}: no warehouse given and the item has no default warehouse.")

        # stock out: availability
        if dt.stock == "out" and whs and qty and not bl:
            avail = _available(item, whs)
            if avail is not None and qty > avail:
                (errors if is_entry else warnings).append(
                    f"{label}: only {avail:g} of {item_code} is available in {whs} (requested {qty:g}).")

        # batch / serial items need numbers SAP cannot take from a chat request
        if dt.stock and not bl and (yes(item.get("ManageBatchNumbers")) or yes(item.get("ManageSerialNumbers"))):
            msg = f"{label}: {item_code} is batch/serial managed; assign the numbers in SAP"
            if direct or is_entry:
                errors.append(msg + ", this document cannot be posted directly from here.")
            else:
                warnings.append(msg + " before posting the draft.")

        if dt.price_required and price is None:
            errors.append(f"{label}: a unit_price is required for a {dt.label}.")
        if price is None:
            priced_all = False
            if not is_entry:
                warnings.append(f"{label}: no unit price given; SAP will use the partner's price list.")
        elif qty:
            total += qty * price * (1 - (disc or 0) / 100)

        row.update(item_code=item_code, item_name=item.get("ItemName"), quantity=qty, unit_price=price,
                   discount_percent=disc, warehouse_code=whs)
        resolved.append(row)

    # ---- credit limit (customers)
    if party and dt.party == "customer" and dt.key in {"sales_order", "delivery", "sales_invoice"} and total:
        limit = float(party.get("CreditLimit") or 0)
        bal = float(party.get("CurrentAccountBalance") or 0)
        if limit and bal + total > limit:
            warnings.append(f"Credit limit: balance {bal:,.2f} + this document {total:,.2f} exceeds the limit {limit:,.2f}.")

    return _result(
        errors, warnings,
        document_type=kind, doc_date=doc_date.isoformat(), due_date=due.isoformat() if due else None,
        partner={"code": (party or {}).get("CardCode"), "name": (party or {}).get("CardName"),
                 "currency": (party or {}).get("Currency")} if party else None,
        base={"document_type": base_dt.key, "doc_num": base.get("DocNum"), "doc_entry": base.get("DocEntry")} if base else None,
        lines=resolved, service=service,
        estimated_total=round(total, 2) if resolved and (priced_all or service) and total else None,
    )


# ----------------------------------------------------------------------
# stock transfer
# ----------------------------------------------------------------------
async def validate_stock_transfer(sap, payload: dict, direct: bool = False) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    src, dst = payload.get("from_warehouse", ""), payload.get("to_warehouse", "")
    lines_in = payload.get("lines") or []

    if not lines_in:
        errors.append("A transfer needs at least one line.")
    if len(lines_in) > MAX_LINES:
        errors.append(f"Too many lines (max {MAX_LINES}).")
    if src == dst:
        errors.append("Source and destination warehouses must differ.")

    for label, code in (("Source", src), ("Destination", dst)):
        await _warehouse(sap, code, label, errors)

    resolved = []
    for i, ln in enumerate(lines_in[:MAX_LINES], start=1):
        label = f"Line {i}"
        code = ln.get("item_code", "")
        qty = num(ln.get("quantity"), f"{label} quantity", errors)

        item = await try_get(sap, "Items", code,
                             "ItemCode,ItemName,Valid,InventoryItem,ManageBatchNumbers,ManageSerialNumbers,"
                             "ItemWarehouseInfoCollection")
        if item is None:
            errors.append(f"{label}: item '{code}' was not found.")
            continue
        if no(item.get("Valid")):
            errors.append(f"{label}: item '{code}' is inactive.")
        if no(item.get("InventoryItem")):
            errors.append(f"{label}: item '{code}' is not an inventory item.")

        avail = _available(item, src)
        if qty and avail is not None and qty > avail:
            (errors if direct else warnings).append(
                f"{label}: {code} has only {avail:g} available in {src} (requested {qty:g}).")
        elif avail is None and not errors:
            warnings.append(f"{label}: could not read stock of {code} in {src}.")

        if direct and (yes(item.get("ManageBatchNumbers")) or yes(item.get("ManageSerialNumbers"))):
            errors.append(f"{label}: {code} is batch/serial managed; post this transfer from SAP, or use draft mode.")

        resolved.append({"item_code": code, "item_name": item.get("ItemName"), "quantity": qty,
                         "available_at_source": avail})

    return _result(errors, warnings, from_warehouse=src, to_warehouse=dst, lines=resolved)


# ----------------------------------------------------------------------
# payments
# ----------------------------------------------------------------------
PAYMENT_SIDE = {
    "incoming_payment": ("customer", "sales_invoice", "Invoices"),
    "outgoing_payment": ("supplier", "purchase_invoice", "PurchaseInvoices"),
}


async def validate_payment(sap, kind: str, payload: dict, direct: bool = True) -> dict:
    party_kind, inv_kind, inv_entity = PAYMENT_SIDE[kind]
    errors: list[str] = []
    warnings: list[str] = []

    bp = await _partner(sap, payload.get("partner_code"), party_kind, party_kind.capitalize(), errors, warnings)
    method = payload.get("method") or "bank_transfer"
    if method not in {"bank_transfer", "cash"}:
        errors.append("method must be bank_transfer or cash.")
    if payload.get("account_code"):
        await _account(sap, payload["account_code"], "Payment account", errors)
    else:
        errors.append("account_code (the bank or cash G/L account) is required.")
    iso_date(payload.get("doc_date"), "doc_date", errors)

    applied, total = [], 0.0
    inv_in = payload.get("invoices") or []
    if len(inv_in) > MAX_LINES:
        errors.append(f"Too many invoices (max {MAX_LINES}).")

    seen = set()
    for i, ln in enumerate(inv_in[:MAX_LINES], start=1):
        label = f"Invoice {i}"
        n = ln.get("doc_num")
        if n in seen:
            errors.append(f"{label}: invoice {n} is listed twice.")
        seen.add(n)

        inv = await find_by_docnum(sap, inv_entity, n, "DocEntry,DocNum,CardCode,DocTotal,PaidToDate,DocumentStatus,Cancelled")
        if inv is None:
            errors.append(f"{label}: {docs.DOC_TYPES[inv_kind].label} no. {n} was not found.")
            continue
        if yes(inv.get("Cancelled")):
            errors.append(f"{label}: invoice {n} is cancelled.")
        if bp and inv.get("CardCode") != bp.get("CardCode"):
            errors.append(f"{label}: invoice {n} belongs to {inv.get('CardCode')}, not {bp.get('CardCode')}.")

        balance = round(float(inv.get("DocTotal") or 0) - float(inv.get("PaidToDate") or 0), 2)
        amount = ln.get("amount")
        amount = balance if amount is None else num(amount, f"{label} amount", errors, limit=MAX_AMOUNT)
        if balance <= 0:
            errors.append(f"{label}: invoice {n} has nothing left to pay.")
        elif amount is not None and amount - balance > EPS:
            errors.append(f"{label}: {amount:,.2f} is more than the open balance {balance:,.2f} of invoice {n}.")
        elif amount is not None and amount < balance - EPS:
            warnings.append(f"{label}: partial payment ({amount:,.2f} of {balance:,.2f}).")

        if amount:
            total += amount
        applied.append({"doc_entry": inv.get("DocEntry"), "doc_num": inv.get("DocNum"),
                        "open_balance": balance, "amount": amount})

    if not inv_in:
        amt = num(payload.get("amount"), "amount", errors, limit=MAX_AMOUNT) if payload.get("amount") is not None else None
        if amt is None and not errors:
            errors.append("Give either invoices to settle or an amount (payment on account).")
        elif amt:
            total = amt
            warnings.append("No invoices selected: this will be posted as a payment on account.")
    elif payload.get("amount") is not None:
        extra = num(payload["amount"], "amount", errors, limit=MAX_AMOUNT)
        if extra is not None and abs(extra - total) > EPS:
            errors.append(f"amount {extra:,.2f} does not match the invoices total {total:,.2f}; give invoices only.")

    return _result(errors, warnings, partner={"code": (bp or {}).get("CardCode"), "name": (bp or {}).get("CardName")},
                   method=method, invoices=applied, total=round(total, 2), lines=applied)


# ----------------------------------------------------------------------
# journal entry
# ----------------------------------------------------------------------
async def validate_journal_entry(sap, payload: dict, direct: bool = True) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    lines_in = payload.get("lines") or []
    iso_date(payload.get("doc_date"), "doc_date", errors)

    if len(lines_in) < 2:
        errors.append("A journal entry needs at least two lines.")
    if len(lines_in) > MAX_LINES:
        errors.append(f"Too many lines (max {MAX_LINES}).")

    dr = cr = 0.0
    resolved = []
    for i, ln in enumerate(lines_in[:MAX_LINES], start=1):
        label = f"Line {i}"
        d = float(ln.get("debit") or 0)
        c = float(ln.get("credit") or 0)
        if d < 0 or c < 0 or max(d, c) > MAX_AMOUNT:
            errors.append(f"{label}: amounts must be between 0 and {MAX_AMOUNT:,}.")
        if (d > 0) == (c > 0):
            errors.append(f"{label}: give either a debit or a credit amount, not both or neither.")
        dr += d
        cr += c

        acc = await _account(sap, ln.get("account_code"), label, errors)
        if ln.get("partner_code") and await try_get(sap, "BusinessPartners", ln["partner_code"], "CardCode") is None:
            errors.append(f"{label}: business partner '{ln['partner_code']}' was not found.")
        resolved.append({"account_code": ln.get("account_code"), "account_name": (acc or {}).get("Name"),
                         "debit": d, "credit": c, "partner_code": ln.get("partner_code"),
                         "description": ln.get("description")})

    if abs(dr - cr) > EPS:
        errors.append(f"Entry is not balanced: debits {dr:,.2f} vs credits {cr:,.2f}.")
    if not payload.get("memo"):
        warnings.append("No memo given; add one so the entry can be understood later.")

    return _result(errors, warnings, lines=resolved, total_debit=round(dr, 2), total_credit=round(cr, 2))


# ----------------------------------------------------------------------
# master data
# ----------------------------------------------------------------------
BP_TYPES = {"customer": "cCustomer", "supplier": "cSupplier", "lead": "cLid"}


async def validate_business_partner(sap, payload: dict, direct: bool = True) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    name = (payload.get("card_name") or "").strip()
    code = (payload.get("card_code") or "").strip()

    if not name:
        errors.append("card_name is required.")
    if payload.get("card_type") not in BP_TYPES:
        errors.append("card_type must be customer, supplier or lead.")
    if code:
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,15}", code):
            errors.append("card_code must be 1-15 letters, digits, '-' or '_'.")
        elif await try_get(sap, "BusinessPartners", code, "CardCode") is not None:
            errors.append(f"A business partner with code '{code}' already exists.")
    else:
        warnings.append("No card_code given; SAP will number it from the series.")

    if name:
        safe = name.replace("'", "''")
        try:
            data = await sap.get("BusinessPartners", params={"$filter": f"CardName eq '{safe}'",
                                                             "$select": "CardCode,CardName", "$top": 3})
            same = [r.get("CardCode") for r in (data or {}).get("value", [])
                    if str(r.get("CardName", "")).lower() == name.lower()]
            if same:
                warnings.append(f"A partner with the same name already exists ({', '.join(same)}).")
        except SAPServiceLayerError:
            warnings.append("Could not check for duplicate names.")

    if payload.get("email") and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", payload["email"]):
        errors.append("email does not look valid.")

    return _result(errors, warnings, card_code=code or None, card_name=name, card_type=payload.get("card_type"), lines=[])


async def validate_item(sap, payload: dict, direct: bool = True) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    code = (payload.get("item_code") or "").strip()
    name = (payload.get("item_name") or "").strip()

    if not name:
        errors.append("item_name is required.")
    if not code:
        errors.append("item_code is required.")
    elif not re.fullmatch(r"[A-Za-z0-9_\-./]{1,50}", code):
        errors.append("item_code may only contain letters, digits and - _ . /")
    elif await try_get(sap, "Items", code, "ItemCode") is not None:
        errors.append(f"Item '{code}' already exists.")

    if payload.get("default_warehouse"):
        await _warehouse(sap, payload["default_warehouse"], "default_warehouse", errors)
    if not any(payload.get(f, True) for f in ("inventory_item", "sales_item", "purchase_item")):
        errors.append("The item must be at least an inventory, sales or purchase item.")

    return _result(errors, warnings, item_code=code, item_name=name, lines=[])


# ----------------------------------------------------------------------
# actions on existing documents
# ----------------------------------------------------------------------
CANCELLABLE_SPECIAL = {"incoming_payment": ("IncomingPayments", docs.FINANCE),
                       "outgoing_payment": ("VendorPayments", docs.FINANCE)}


async def validate_action(sap, payload: dict, direct: bool = True) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    action = payload.get("action")
    target = payload.get("document_type")
    extra: dict = {}

    if action not in docs.ACTIONS:
        errors.append(f"action must be one of {', '.join(docs.ACTIONS)}.")
        return _result(errors, warnings, lines=[])

    if not (payload.get("reason") or "").strip() and action != "post_draft":
        errors.append("A reason is required for close/cancel.")

    # ---- post a draft as a real document
    if action == "post_draft":
        entry = payload.get("doc_entry")
        d = await try_get(sap, "Drafts", entry, "DocEntry,DocNum,DocObjectCode,CardCode,DocTotal,DocumentStatus",
                          key_type="int")
        if d is None:
            errors.append(f"Draft {entry} was not found.")
            return _result(errors, warnings, lines=[])
        key = docs.draft_object_codes().get(str(d.get("DocObjectCode")))
        if key is None:
            errors.append(f"Draft {entry} is of an unsupported type ({d.get('DocObjectCode')}).")
        else:
            extra.update(draft_category=docs.DOC_TYPES[key].category, draft_type=key)
            warnings.append(f"This will turn draft {entry} ({docs.DOC_TYPES[key].label}, "
                            f"{d.get('CardCode') or 'no partner'}, total {d.get('DocTotal')}) into a real, posted document.")
        return _result(errors, warnings, entity="Drafts", doc_entry=d.get("DocEntry"), lines=[], **extra)

    # ---- close / cancel a document
    if target in docs.DOC_TYPES:
        dt = docs.DOC_TYPES[target]
        if dt.kind == "inventory_entry":
            errors.append(f"A {dt.label} cannot be {action}d here; reverse it with a document in SAP.")
        entity, category = dt.entity, dt.category
    elif target in CANCELLABLE_SPECIAL and action == "cancel":
        entity, category = CANCELLABLE_SPECIAL[target]
    else:
        errors.append("document_type must be one of the supported document types "
                      "(or incoming_payment / outgoing_payment for cancel).")
        return _result(errors, warnings, lines=[])

    head = await find_by_docnum(sap, entity, payload.get("doc_num"), "DocEntry,DocNum,CardCode,DocumentStatus,Cancelled,DocTotal")
    if head is None:
        errors.append(f"Document no. {payload.get('doc_num')} was not found.")
        return _result(errors, warnings, lines=[])

    if yes(head.get("Cancelled")):
        errors.append("The document is already cancelled.")
    elif action == "close" and str(head.get("DocumentStatus")) == "bost_Close":
        errors.append("The document is already closed.")
    if action == "cancel":
        warnings.append("Cancelling creates a reversing document in SAP and cannot be undone here.")
    else:
        warnings.append("Closing stops the remaining open quantities from being delivered or invoiced.")

    return _result(errors, warnings, entity=entity, doc_entry=head.get("DocEntry"), doc_num=head.get("DocNum"),
                   partner={"code": head.get("CardCode")}, draft_category=category, lines=[])


# ----------------------------------------------------------------------
# dispatch
# ----------------------------------------------------------------------
async def validate(sap, kind: str, payload: dict, direct: bool = False) -> dict:
    if kind in docs.DOC_TYPES:
        return await validate_document(sap, kind, payload, direct)
    if kind == "stock_transfer":
        return await validate_stock_transfer(sap, payload, direct)
    if kind in PAYMENT_SIDE:
        return await validate_payment(sap, kind, payload)
    if kind == "journal_entry":
        return await validate_journal_entry(sap, payload)
    if kind == "business_partner":
        return await validate_business_partner(sap, payload)
    if kind == "item":
        return await validate_item(sap, payload)
    if kind == docs.ACTION:
        return await validate_action(sap, payload)
    raise KeyError(kind)
