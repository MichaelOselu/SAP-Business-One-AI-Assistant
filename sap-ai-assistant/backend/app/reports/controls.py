"""Controls and fraud indicators. These reports point at things worth a human look; none of them proves wrongdoing."""
import re
from collections import defaultdict
from difflib import SequenceMatcher

from app.reports.engine import HEADER_FIELDS, Out, Param, group, num, parse_date, pct, r2, report, top_chart
from app.reports.profit import names
from app.reports.sales import P_TOP

AUDIT_FIELDS = ",UserSign,CreationDate,DocTime"
DOC_SOURCES = (("Invoices", "A/R invoice", 1), ("CreditNotes", "A/R credit memo", -1), ("PurchaseInvoices", "A/P invoice", 1), ("PurchaseCreditNotes", "A/P credit memo", -1))
P_NOTE = "Indicators only: each flagged item may have a perfectly good reason."


def _uname(users: dict, sign) -> str:
    if sign in (None, ""):
        return "(unknown)"
    return users.get(str(sign)) or f"User {sign}"


def _dates(text: str) -> set:
    out = set()
    for t in re.split(r"[,;\s]+", text or ""):
        d = parse_date(t)
        if d:
            out.add(d)
    return out


# ----------------------------------------------------------------------
@report("controls.after_hours", "Documents posted outside business hours", "controls",
        "Invoices and credit memos created at night, on weekends or on holidays, by user: a classic fraud and control check.",
        params=[Param("start_hour", "Business day starts (hour)", "int", 7, minimum=0, maximum=23), Param("end_hour", "Business day ends (hour)", "int", 19, minimum=1, maximum=24),
                Param("weekend", "Weekend", "choice", "sat_sun", (("sat_sun", "Saturday and Sunday"), ("sun", "Sunday only"), ("none", "No weekend check"))),
                Param("holidays", "Public holidays (dates, comma separated)", "text", help="e.g. 2026-12-25, 2026-12-26"), P_TOP],
        period="last_90_days", tags=("after hours", "weekend", "holiday", "fraud", "audit", "unusual timing", "controls", "segregation"))
async def after_hours(ctx, out: Out):
    users = await names(ctx, "Users", "InternalKey", "UserName")
    hol = _dates(ctx.p.get("holidays"))
    wk = {"sat_sun": {5, 6}, "sun": {6}, "none": set()}[ctx.p["weekend"] or "sat_sun"]
    h0, h1 = ctx.p["start_hour"], ctx.p["end_hour"]
    amount_of = lambda d: num(d.get("DocTotal")) - num(d.get("VatSum"))
    checked, rows, by_hour, no_time = 0, [], [0] * 24, 0
    for entity, label, _sign in DOC_SOURCES:
        for d in await ctx.docs(entity, start=ctx.start, end=ctx.end, select=HEADER_FIELDS + AUDIT_FIELDS, tag=entity):
            checked += 1
            created = parse_date(d.get("CreationDate")) or parse_date(d.get("DocDate"))
            t = str(d.get("DocTime") or "")
            hour = int(t[:2]) if re.match(r"^\d{2}:", t) else None
            if hour is None:
                no_time += 1
            else:
                by_hour[hour] += 1
            why = []
            if hour is not None and (hour < h0 or hour >= h1):
                why.append(f"At {t[:5]}")
            if created and created.weekday() in wk:
                why.append("Weekend")
            if created and created in hol:
                why.append("Holiday")
            if why:
                rows.append({"type": label, "doc": d.get("DocNum"), "date": created.isoformat() if created else d.get("DocDate"), "time": t[:5] or None, "partner": d.get("CardName") or d.get("CardCode"),
                             "user": _uname(users, d.get("UserSign")), "amount": r2(amount_of(d)), "why": ", ".join(why), "after": any(w.startswith("At") for w in why),
                             "weekend": any(w in ("Weekend", "Holiday") for w in why)})
    rows.sort(key=lambda r: (-r["amount"]))
    out.kpi("Documents checked", checked, "int")
    out.kpi("Flagged", len(rows), "int", hint=f"{pct(len(rows), checked) or 0}% of documents")
    out.kpi("Outside business hours", sum(1 for r in rows if r["after"]), "int")
    out.kpi("Weekend or holiday", sum(1 for r in rows if r["weekend"]), "int")
    out.kpi("Value flagged", r2(sum(r["amount"] for r in rows)), "money")
    out.chart("bar", "Documents by hour created", [f"{h:02d}" for h in range(24)], {"Documents": by_hour})
    gu = group(rows, lambda r: r["user"])
    urows = sorted(({"user": k, "n": len(v), "after": sum(1 for x in v if x["after"]), "weekend": sum(1 for x in v if x["weekend"]), "value": r2(sum(x["amount"] for x in v))} for k, v in gu.items()),
                   key=lambda r: -r["n"])
    top_chart(out, "Flagged documents by user", urows, "user", "n", n=10)
    out.table("By user", [("user", "Entered by", "text"), ("n", "Flagged", "int"), ("after", "Outside hours", "int"), ("weekend", "Weekend / holiday", "int"), ("value", "Value", "money")], urows)
    for r in rows:
        r.pop("after"), r.pop("weekend")
    out.table("Flagged documents", [("type", "Type", "text"), ("doc", "No.", "int"), ("date", "Entered", "date"), ("time", "Time", "text"), ("partner", "Customer / supplier", "text"),
                                    ("user", "User", "text"), ("amount", "Net amount", "money"), ("why", "Why flagged", "text")], rows[: ctx.p["top"] * 4])
    if no_time:
        out.note(f"{no_time} documents carry no creation time, so only the weekend and holiday checks apply to them.")
    out.note("Time and date are when the document was created in SAP. " + P_NOTE)


# ----------------------------------------------------------------------
OBJ_TYPES = {"13": "A/R invoice", "14": "A/R credit memo", "15": "Delivery", "17": "Sales order", "23": "Sales quotation", "18": "A/P invoice", "19": "A/P credit memo",
             "20": "Goods receipt PO", "22": "Purchase order", "1470000113": "Purchase request", "540000006": "Purchase quotation"}
APPROVED = {"Y", "ARDSAPPROVED", "APPROVED"}


@report("controls.self_approval", "Same user creating and approving", "controls",
        "Approval requests that were approved by the person who created the document: the approval control was bypassed.",
        params=[P_TOP], period="last_90_days", tags=("approval", "segregation of duties", "self approval", "authorization", "fraud", "controls", "maker checker"))
async def self_approval(ctx, out: Out):
    users = await names(ctx, "Users", "InternalKey", "UserName")
    reqs = await ctx.docs("ApprovalRequests", start=ctx.start, end=ctx.end, date_field="CreationDate", include_cancelled=True,
                           select="Code,ObjectType,ObjectEntry,OriginatorID,Status,CreationDate,ApprovalRequestDecisions", tag="approval requests")
    rows = []
    for r in reqs:
        origin = str(r.get("OriginatorID"))
        decs = r.get("ApprovalRequestDecisions") or []
        selfd = [d for d in decs if str(d.get("ApproverUserCode")) == origin and str(d.get("Status")).upper() in APPROVED]
        if selfd:
            rows.append({"request": r.get("Code"), "type": OBJ_TYPES.get(str(r.get("ObjectType")), str(r.get("ObjectType"))), "doc": r.get("ObjectEntry"), "user": _uname(users, r.get("OriginatorID")),
                         "date": r.get("CreationDate"), "approvers": ", ".join(sorted({_uname(users, d.get("ApproverUserCode")) for d in decs}))})
    rows.sort(key=lambda r: str(r["date"]), reverse=True)
    out.kpi("Approval requests", len(reqs), "int")
    out.kpi("Approved by their own creator", len(rows), "int")
    out.kpi("Share of requests", pct(len(rows), len(reqs)), "pct")
    out.kpi("Users involved", len({r["user"] for r in rows}), "int")
    gu = group(rows, lambda r: r["user"])
    urows = sorted(({"user": k, "n": len(v)} for k, v in gu.items()), key=lambda r: -r["n"])
    top_chart(out, "Self-approvals by user", urows, "user", "n", n=10)
    out.table("Self-approved requests", [("request", "Request", "int"), ("type", "Document type", "text"), ("doc", "Document key", "int"), ("user", "Created and approved by", "text"), ("date", "Date", "date"),
                                         ("approvers", "All approvers", "text")], rows[: ctx.p["top"] * 4])
    out.note("Looks for approval decisions made by the same SAP user who originated the request. " + P_NOTE)


# ----------------------------------------------------------------------
@report("controls.credit_notes_by_user", "Credit memos by user", "controls",
        "Who issues credit memos, how much, and how that compares with the invoices they raise: unusual credit habits stand out.",
        params=[P_TOP], period="last_90_days", tags=("credit notes", "credit memos", "refunds", "fraud", "users", "controls", "write off"))
async def credit_notes_by_user(ctx, out: Out):
    users = await names(ctx, "Users", "InternalKey", "UserName")
    inv, crd = defaultdict(float), defaultdict(lambda: {"n": 0, "v": 0.0})
    for d in await ctx.docs("Invoices", start=ctx.start, end=ctx.end, select=HEADER_FIELDS + AUDIT_FIELDS, tag="A/R invoices"):
        inv[_uname(users, d.get("UserSign"))] += num(d.get("DocTotal")) - num(d.get("VatSum"))
    big = []
    for d in await ctx.docs("CreditNotes", start=ctx.start, end=ctx.end, select=HEADER_FIELDS + AUDIT_FIELDS, tag="A/R credit memos"):
        u = _uname(users, d.get("UserSign"))
        v = num(d.get("DocTotal")) - num(d.get("VatSum"))
        crd[u]["n"] += 1
        crd[u]["v"] += v
        big.append({"date": d.get("DocDate"), "doc": d.get("DocNum"), "customer": d.get("CardName") or d.get("CardCode"), "user": u, "amount": r2(v), "memo": d.get("Comments")})
    tot_inv, tot_crd = sum(inv.values()), sum(c["v"] for c in crd.values())
    avg = div_(tot_crd, tot_inv)
    rows = []
    for u in sorted(set(inv) | set(crd)):
        c = crd.get(u, {"n": 0, "v": 0.0})
        ratio = div_(c["v"], inv.get(u, 0.0))
        rows.append({"user": u, "credits": c["n"], "credit_value": r2(c["v"]), "invoiced": r2(inv.get(u, 0.0)), "ratio": r2(ratio * 100) if ratio is not None else None,
                     "flag": "Well above company average" if (ratio is not None and avg and ratio > 2 * avg and c["n"] >= 3) else ("Credits but no invoices" if (c["n"] and not inv.get(u)) else "")})
    rows.sort(key=lambda r: -r["credit_value"])
    out.kpi("Credit memos", sum(c["n"] for c in crd.values()), "int")
    out.kpi("Credit value", r2(tot_crd), "money")
    out.kpi("Credits as % of invoicing", r2(avg * 100) if avg is not None else None, "pct")
    out.kpi("Users issuing credits", len(crd), "int")
    top_chart(out, "Credit value by user", rows, "user", "credit_value", n=10)
    out.table("By user", [("user", "User", "text"), ("credits", "Credit memos", "int"), ("credit_value", "Credit value", "money"), ("invoiced", "Invoiced by same user", "money"),
                          ("ratio", "Credits % of invoiced", "pct"), ("flag", "Note", "text")], rows)
    big.sort(key=lambda r: -r["amount"])
    out.table("Largest credit memos", [("date", "Date", "date"), ("doc", "No.", "int"), ("customer", "Customer", "text"), ("user", "User", "text"), ("amount", "Net amount", "money"), ("memo", "Remarks", "text")],
              big[: ctx.p["top"]])
    out.note("Flag: a user whose credits are more than twice the company's credit-to-invoice ratio (at least 3 credits). " + P_NOTE)


def div_(a, b):
    return (a / b) if b else None


# ----------------------------------------------------------------------
@report("controls.price_and_credit_overrides", "Price and credit-limit overrides", "controls",
        "Invoice lines priced differently from the price list, and sales posted to customers who were already over their credit limit, by user.",
        params=[Param("price_list", "Price list number", "int", 1, minimum=1, maximum=999), Param("tolerance", "Price difference tolerated (%)", "int", 2, minimum=0, maximum=50), P_TOP],
        period="last_90_days", tags=("price override", "credit limit", "overrides", "controls", "fraud", "pricing", "exceptions"))
async def overrides(ctx, out: Out):
    users = await names(ctx, "Users", "InternalKey", "UserName")
    items = await ctx.lookup("Items", "ItemCode", "ItemCode,ItemName,ItemPrices")
    plist, tol = str(ctx.p["price_list"]), (ctx.p["tolerance"] or 0) / 100
    invs = await ctx.docs("Invoices", start=ctx.start, end=ctx.end, lines=True, select=HEADER_FIELDS + AUDIT_FIELDS, tag="A/R invoices")
    stat = defaultdict(lambda: {"lines": 0, "over": 0, "below": 0, "impact": 0.0})
    rows = []
    for d in invs:
        u = _uname(users, d.get("UserSign"))
        for ln in d.get("DocumentLines") or []:
            code, q = ln.get("ItemCode"), num(ln.get("Quantity"))
            lp = next((num(p.get("Price")) for p in (items.get(code) or {}).get("ItemPrices") or [] if str(p.get("PriceList")) == plist), 0.0)
            if not code or q <= 0 or lp <= 0:
                continue
            up = num(ln.get("UnitPrice"))
            stat[u]["lines"] += 1
            if up and abs(up - lp) / lp > tol:
                stat[u]["over"] += 1
                stat[u]["impact"] += (up - lp) * q
                if up < lp:
                    stat[u]["below"] += 1
                rows.append({"date": d.get("DocDate"), "doc": d.get("DocNum"), "customer": d.get("CardName") or d.get("CardCode"), "item": (items.get(code) or {}).get("ItemName") or code,
                             "list": r2(lp), "sold": r2(up), "diff": r2((up - lp) * q), "user": u})
    srows = sorted(({"user": u, "lines": s["lines"], "over": s["over"], "rate": pct(s["over"], s["lines"]), "below": s["below"], "impact": r2(s["impact"])} for u, s in stat.items()), key=lambda r: r["impact"])
    bps = await ctx.lookup("BusinessPartners", "CardCode", "CardCode,CardName,CreditLimit,CurrentAccountBalance,OpenOrdersBalance", filter="CardType eq 'cCustomer'")
    over = {c: b for c, b in bps.items() if num(b.get("CreditLimit")) > 0 and num(b.get("CurrentAccountBalance")) > num(b.get("CreditLimit"))}
    posted = defaultdict(lambda: {"n": 0, "v": 0.0, "users": set()})
    for d in invs:
        c = d.get("CardCode")
        if c in over:
            posted[c]["n"] += 1
            posted[c]["v"] += num(d.get("DocTotal")) - num(d.get("VatSum"))
            posted[c]["users"].add(_uname(users, d.get("UserSign")))
    crows = sorted(({"customer": over[c].get("CardName") or c, "limit": r2(num(over[c].get("CreditLimit"))), "balance": r2(num(over[c].get("CurrentAccountBalance"))),
                     "excess": r2(num(over[c].get("CurrentAccountBalance")) - num(over[c].get("CreditLimit"))), "n": posted[c]["n"], "v": r2(posted[c]["v"]),
                     "users": ", ".join(sorted(posted[c]["users"]))} for c in over), key=lambda r: -r["excess"])
    out.kpi("Invoice lines checked", sum(s["lines"] for s in stat.values()), "int")
    out.kpi("Priced off the list", sum(s["over"] for s in stat.values()), "int", hint=f"more than {ctx.p['tolerance']}% different")
    out.kpi("Net price impact", r2(sum(s["impact"] for s in stat.values())), "money", hint="negative = sold below list")
    out.kpi("Customers over credit limit", len(crows), "int")
    out.kpi("Sold to them in period", r2(sum(r["v"] for r in crows)), "money")
    top_chart(out, "Price impact by user (negative = giveaway)", srows, "user", "impact", n=10)
    out.table("Price overrides by user", [("user", "User", "text"), ("lines", "Lines", "int"), ("over", "Priced off list", "int"), ("rate", "% of lines", "pct"), ("below", "Below list", "int"),
                                          ("impact", "Net impact", "money")], srows)
    out.table("Customers over their credit limit", [("customer", "Customer", "text"), ("limit", "Credit limit", "money"), ("balance", "Balance", "money"), ("excess", "Over by", "money"),
                                                    ("n", "Invoices in period", "int"), ("v", "Invoiced in period", "money"), ("users", "Posted by", "text")], crows[: ctx.p["top"]])
    out.table("Largest price differences", [("date", "Date", "date"), ("doc", "Invoice", "int"), ("customer", "Customer", "text"), ("item", "Item", "text"), ("list", "List price", "money"),
                                            ("sold", "Sold at", "money"), ("diff", "Difference", "money"), ("user", "User", "text")], sorted(rows, key=lambda r: r["diff"])[: ctx.p["top"]])
    out.note("SAP does not log an 'override' event, so this compares what was invoiced with the price list and with the customer's current balance. Customers over limit uses today's balance. " + P_NOTE)


# ----------------------------------------------------------------------
_LEGAL = re.compile(r"\b(ltd|limited|inc|incorporated|llc|llp|plc|gmbh|sa|sarl|co|company|corp|corporation|pty|bv|nv|ag|the)\b")


def _norm_name(s: str) -> str:
    s = re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower())
    return re.sub(r"\s+", " ", _LEGAL.sub(" ", s)).strip()


def _alnum(s) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(s or "")).upper()


@report("controls.duplicate_suppliers", "Duplicate suppliers (or customers)", "controls",
        "Business partners that share a tax ID, bank account, e-mail or phone, or have near-identical names: ghost-vendor and duplicate checks.",
        params=[Param("kind", "Check", "choice", "supplier", (("supplier", "Suppliers"), ("customer", "Customers"))), Param("similarity", "Name similarity needed (%)", "int", 90, minimum=70, maximum=100), P_TOP],
        tags=("duplicates", "ghost vendor", "duplicate suppliers", "fraud", "master data", "bank account", "tax id", "vendor fraud"))
async def duplicate_partners(ctx, out: Out):
    kind = ctx.p["kind"] or "supplier"
    flt = "CardType eq 'cSupplier'" if kind == "supplier" else "CardType eq 'cCustomer'"
    sel = "CardCode,CardName,CardType,FederalTaxID,DefaultAccount,DefaultIBAN,EmailAddress,Phone1,Valid,Frozen"
    bps = [b for b in (await ctx.rows("BusinessPartners", select=sel, filter=flt, tag="business partners")) if b.get("CardType") in (None, "cSupplier" if kind == "supplier" else "cCustomer")]
    keys = {"Same tax ID": lambda b: _alnum(b.get("FederalTaxID")), "Same bank account": lambda b: _alnum(b.get("DefaultIBAN")) or _alnum(b.get("DefaultAccount")),
            "Same e-mail": lambda b: (b.get("EmailAddress") or "").strip().lower(), "Same phone": lambda b: re.sub(r"\D", "", str(b.get("Phone1") or ""))}
    found, seen = [], set()
    for reason, fn in keys.items():
        g = defaultdict(list)
        for b in bps:
            k = fn(b)
            if k and len(k) >= (7 if reason == "Same phone" else 4):
                g[k].append(b)
        for k, v in g.items():
            if len(v) > 1:
                codes = tuple(sorted(x["CardCode"] for x in v))
                found.append({"reason": reason, "detail": k, "partners": ", ".join(f"{x['CardName']} ({x['CardCode']})" for x in v), "count": len(v), "_codes": codes})
                seen.add((reason, codes))
    thr = (ctx.p["similarity"] or 90) / 100
    blocks = defaultdict(list)
    for b in bps:
        n = _norm_name(b.get("CardName"))
        if n:
            blocks[n[:3]].append((n, b))
    for v in blocks.values():
        v = v[:400]
        for i in range(len(v)):
            for j in range(i + 1, len(v)):
                (a, ba), (c, bc) = v[i], v[j]
                if abs(len(a) - len(c)) > max(3, len(a) // 3):
                    continue
                r = SequenceMatcher(None, a, c).ratio()
                if r >= thr:
                    found.append({"reason": "Similar name" if r < 1 else "Same name (ignoring Ltd/Inc)", "detail": f"{round(r * 100)}% alike",
                                  "partners": f"{ba['CardName']} ({ba['CardCode']}), {bc['CardName']} ({bc['CardCode']})", "count": 2, "_codes": tuple(sorted((ba['CardCode'], bc['CardCode'])))})
    rank = {"Same bank account": 0, "Same tax ID": 1, "Same name (ignoring Ltd/Inc)": 2, "Same e-mail": 3, "Same phone": 4, "Similar name": 5}
    found.sort(key=lambda r: (rank.get(r["reason"], 9), -r["count"]))
    involved = {c for r in found for c in r["_codes"]}
    for r in found:
        r.pop("_codes")
    word = "suppliers" if kind == "supplier" else "customers"
    out.kpi(f"{word.capitalize()} checked", len(bps), "int")
    out.kpi("Possible duplicate groups", len(found), "int")
    out.kpi(f"{word.capitalize()} involved", len(involved), "int")
    out.kpi("Sharing a bank account", sum(1 for r in found if r["reason"] == "Same bank account"), "int", hint="the strongest warning sign")
    cnt = defaultdict(int)
    for r in found:
        cnt[r["reason"]] += 1
    out.chart("bar", "Findings by reason", list(cnt), {"Groups": list(cnt.values())})
    out.table("Possible duplicates", [("reason", "Reason", "text"), ("detail", "Match", "text"), ("partners", word.capitalize(), "text"), ("count", "Records", "int")], found[: ctx.p["top"] * 4])
    out.note("Names are compared ignoring punctuation and words like Ltd, Inc and Company. Matching bank details under different names is the pattern most worth checking. " + P_NOTE)


# ----------------------------------------------------------------------
@report("controls.round_and_threshold", "Round-amount and just-below-limit invoices", "controls",
        "Invoices with suspiciously round totals, or totals just under an approval limit.",
        params=[Param("side", "Invoices", "choice", "ap", (("ap", "Supplier invoices"), ("ar", "Customer invoices"))), Param("round_base", "Round means a multiple of", "int", 1000, minimum=10, maximum=1000000),
                Param("limit", "Approval limit (optional)", "text", help="e.g. 50000"), Param("band", "Just below = within (%)", "int", 5, minimum=1, maximum=30), P_TOP],
        period="last_12_months", tags=("round amounts", "approval limit", "threshold", "splitting", "fraud", "benford", "invoices", "controls"))
async def round_and_threshold(ctx, out: Out):
    users = await names(ctx, "Users", "InternalKey", "UserName")
    ap = (ctx.p["side"] or "ap") == "ap"
    docs = await ctx.docs("PurchaseInvoices" if ap else "Invoices", start=ctx.start, end=ctx.end, select=HEADER_FIELDS + AUDIT_FIELDS, tag="invoices")
    base = ctx.p["round_base"]
    try:
        limit = float(str(ctx.p.get("limit") or "0").replace(",", ""))
    except ValueError:
        limit = 0.0
    band = ctx.p["band"] / 100
    rows = []
    for d in docs:
        tot = num(d.get("DocTotal"))
        why = []
        if tot >= base and abs(tot / base - round(tot / base)) < 1e-9:
            why.append(f"Round ({base:,} multiple)")
        if limit and limit * (1 - band) <= tot < limit:
            why.append(f"Within {ctx.p['band']}% under limit")
        if why:
            rows.append({"date": d.get("DocDate"), "doc": d.get("DocNum"), "partner": d.get("CardName") or d.get("CardCode"), "code": d.get("CardCode"), "user": _uname(users, d.get("UserSign")),
                         "total": r2(tot), "why": ", ".join(why), "below": any(w.startswith("Within") for w in why)})
    rows.sort(key=lambda r: -r["total"])
    out.kpi("Invoices checked", len(docs), "int")
    n_round = sum(1 for r in rows if "Round" in r["why"])
    out.kpi("Round amounts", n_round, "int", hint=f"{pct(n_round, len(docs)) or 0}% of invoices")
    if limit:
        out.kpi("Just below the limit", sum(1 for r in rows if r["below"]), "int")
    out.kpi("Value flagged", r2(sum(r["total"] for r in rows)), "money")
    gp = group(rows, lambda r: r["partner"])
    prow = sorted(({"partner": k, "n": len(v), "value": r2(sum(x["total"] for x in v))} for k, v in gp.items()), key=lambda r: -r["n"])
    top_chart(out, "Flagged invoices by " + ("supplier" if ap else "customer"), prow, "partner", "n", n=10)
    out.table("By " + ("supplier" if ap else "customer"), [("partner", "Supplier" if ap else "Customer", "text"), ("n", "Flagged invoices", "int"), ("value", "Total", "money")], prow[: ctx.p["top"]])
    for r in rows:
        r.pop("below")
    out.table("Flagged invoices", [("date", "Date", "date"), ("doc", "No.", "int"), ("partner", "Supplier" if ap else "Customer", "text"), ("user", "Entered by", "text"), ("total", "Total", "money"),
                                   ("why", "Why flagged", "text")], rows[: ctx.p["top"] * 4])
    out.note("Totals include VAT. Several invoices just under a limit from the same supplier can mean one purchase split to avoid approval. " + P_NOTE)


# ----------------------------------------------------------------------
WATCHED = (("CreditLimit", "Credit limit", True), ("DefaultAccount", "Bank account", True), ("DefaultIBAN", "IBAN", True), ("FederalTaxID", "Tax ID", True),
           ("PayTermsGrpCode", "Payment terms", False), ("PriceListNum", "Price list", False), ("CardName", "Name", False))


@report("controls.master_changes", "Changes to business partner master data", "controls",
        "Who changed a customer's or supplier's bank account, tax ID, credit limit, payment terms or name, and from what to what.",
        params=[P_TOP], period="last_90_days", tags=("master data changes", "audit trail", "bank account change", "credit limit change", "vendor bank", "fraud", "change log"))
async def master_changes(ctx, out: Out):
    users = await names(ctx, "Users", "InternalKey", "UserName")
    sel = "CardCode,LogInstance,UpdateDate,UserSign,CardName,CreditLimit,DefaultAccount,DefaultIBAN,FederalTaxID,PayTermsGrpCode,PriceListNum"
    audit = await ctx.sql_rows("BusinessPartnersAudit", select=sel, filter=f"UpdateDate le '{ctx.end.isoformat()}'", tag="business partner change log")
    by = defaultdict(list)
    for a in audit:
        by[a.get("CardCode")].append(a)
    rows = []
    for code, vs in by.items():
        vs.sort(key=lambda a: num(a.get("LogInstance")))
        for prev, cur in zip(vs, vs[1:]):
            d = parse_date(cur.get("UpdateDate"))
            if d is None or d < ctx.start or d > ctx.end:
                continue
            for field, label, sensitive in WATCHED:
                a, b = prev.get(field), cur.get(field)
                if field not in cur or str(a or "").strip() == str(b or "").strip():
                    continue
                rows.append({"date": d.isoformat(), "code": code, "name": cur.get("CardName") or code, "user": _uname(users, cur.get("UserSign")), "field": label,
                             "old": "" if a in (None, "") else str(a), "new": "" if b in (None, "") else str(b), "sensitive": sensitive})
    rows.sort(key=lambda r: r["date"], reverse=True)
    out.kpi("Changes in period", len(rows), "int")
    out.kpi("Bank / tax ID changes", sum(1 for r in rows if r["field"] in ("Bank account", "IBAN", "Tax ID")), "int", hint="check each one")
    out.kpi("Credit limit changes", sum(1 for r in rows if r["field"] == "Credit limit"), "int")
    out.kpi("Users making changes", len({r["user"] for r in rows}), "int")
    gu = group(rows, lambda r: r["user"])
    urows = sorted(({"user": k, "n": len(v), "sens": sum(1 for x in v if x["sensitive"])} for k, v in gu.items()), key=lambda r: -r["n"])
    top_chart(out, "Changes by user", urows, "user", "n", n=10)
    out.table("By user", [("user", "User", "text"), ("n", "Changes", "int"), ("sens", "Sensitive fields", "int")], urows)
    for r in rows:
        r["flag"] = "Sensitive" if r.pop("sensitive") else ""
    out.table("Changes", [("date", "Date", "date"), ("code", "Code", "text"), ("name", "Business partner", "text"), ("field", "Field", "text"), ("old", "Was", "text"), ("new", "Now", "text"),
                          ("user", "Changed by", "text"), ("flag", "", "text")], rows[: ctx.p["top"] * 8])
    out.note("Compares each saved version of the business partner with the one before it, from SAP's change log, which needs direct SQL Server access. Item price changes are not in this log. " + P_NOTE)
