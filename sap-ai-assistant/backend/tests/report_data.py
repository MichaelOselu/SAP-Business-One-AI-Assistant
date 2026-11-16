"""Deterministic ~18 months of SAP-like data so every report has something to chew on."""
import random
from datetime import date, timedelta

TODAY = date(2026, 6, 30)
CUSTOMERS = [("C100", "Big Customer", "USD"), ("C200", "Mid Co", "USD"), ("C300", "Euro Buyer", "EUR"), ("C400", "Small Shop", "USD"), ("C500", "Lapsed Ltd", "USD")]
SUPPLIERS = [("S100", "Acme Aero", "USD"), ("S200", "Seal Works", "USD"), ("S300", "Euro Parts", "EUR")]
ITEMS = [("A1", "Valve", 100.0, 60.0, 1), ("B2", "Seal", 20.0, 8.0, 1), ("C3", "Pump", 450.0, 300.0, 2), ("D4", "Gasket", 5.0, 2.0, 2), ("E5", "Slow Widget", 80.0, 50.0, 2)]
WHS = ["WH1", "WH2"]


def d(days_ago):
    return (TODAY - timedelta(days=days_ago)).isoformat()


def _doc(entry, num, card, name, cur, days_ago, lines, *, status="bost_Close", paid=None, due_in=30, cost_pct=0.6, buyer=1, ref=None, rate=None):
    total = round(sum(l["LineTotal"] for l in lines) * 1.16, 2)
    vat = round(total - total / 1.16, 2)
    for l in lines:
        l.setdefault("GrossProfit", round(l["LineTotal"] * (1 - cost_pct), 2))
    return {"DocEntry": entry, "DocNum": num, "DocDate": d(days_ago), "DocDueDate": d(days_ago - due_in), "CardCode": card, "CardName": name,
            "DocCurrency": cur, "DocRate": rate or (1.1 if cur == "EUR" else 1.0), "DocTotal": total, "VatSum": vat, "Cancelled": "tNO",
            "DocumentStatus": status, "PaidToDate": total if paid is None else paid, "SalesPersonCode": buyer, "NumAtCard": ref or f"R{num}",
            "Comments": "", "DocumentLines": lines}


def build(seed=7):
    rnd = random.Random(seed)
    t = {}
    t["BusinessPartners"] = {}
    for c, n, cur in CUSTOMERS:
        t["BusinessPartners"][c] = {"CardCode": c, "CardName": n, "CardType": "cCustomer", "Valid": "tYES", "Frozen": "tNO", "Currency": cur, "GroupCode": 100 + len(c) % 2,
                                    "CreateDate": d(400), "EmailAddress": "a@b.c" if c != "C400" else None, "Phone1": "1", "PayTermsGrpCode": 1, "CreditLimit": 50000,
                                    "CurrentAccountBalance": 1200.0, "City": "Nairobi" if c < "C300" else "Berlin", "Country": "KE" if c < "C300" else "DE", "SalesPersonCode": 1 + len(n) % 2}
    for c, n, cur in SUPPLIERS:
        t["BusinessPartners"][c] = {"CardCode": c, "CardName": n, "CardType": "cSupplier", "Valid": "tYES", "Frozen": "tNO", "Currency": cur, "GroupCode": 200,
                                    "CreateDate": d(30), "EmailAddress": "s@b.c", "Phone1": "2", "PayTermsGrpCode": 1}
    t["BusinessPartnerGroups"] = [{"Code": 100, "Name": "Retail"}, {"Code": 101, "Name": "Wholesale"}, {"Code": 200, "Name": "Vendors"}]
    t["ItemGroups"] = [{"Number": 1, "GroupName": "Hydraulics"}, {"Number": 2, "GroupName": "Misc"}]
    t["Warehouses"] = [{"WarehouseCode": w, "WarehouseName": w} for w in WHS]
    t["SalesPersons"] = [{"SalesEmployeeCode": 1, "SalesEmployeeName": "Alice"}, {"SalesEmployeeCode": 2, "SalesEmployeeName": "Bob"}]
    t["Items"] = {}
    for code, name, price, cost, grp in ITEMS:
        t["Items"][code] = {"ItemCode": code, "ItemName": name, "ItemsGroupCode": grp, "Valid": "tYES", "Frozen": "tNO", "InventoryItem": "tYES", "SalesItem": "tYES",
                            "PurchaseItem": "tYES", "LastPurchasePrice": cost, "MovingAveragePrice": cost, "DefaultWarehouse": "WH1", "QuantityOnStock": 0,
                            "ItemPrices": [{"PriceList": 1, "Price": price}],
                            "ItemWarehouseInfoCollection": [{"WarehouseCode": "WH1", "InStock": 0 if code == "B2" else 40, "Committed": 5, "Ordered": 10, "MinimalStock": 20,
                                                              "MaximalStock": 60, "StandardAveragePrice": cost},
                                                             {"WarehouseCode": "WH2", "InStock": 300 if code == "E5" else 3, "Committed": 0, "Ordered": 0, "MinimalStock": 0,
                                                              "MaximalStock": 0, "StandardAveragePrice": cost}]}
    t["PriceLists"] = [{"PriceListNo": 1, "PriceListName": "Base"}]

    inv, crd, dln, ordr, qt = [], [], [], [], []
    n = 1
    for i in range(520):                                   # ~17 months, about one a day
        ago = rnd.randint(0, 520)
        c, name, cur = rnd.choice(CUSTOMERS[:4] if ago < 400 else CUSTOMERS)
        if c == "C500" and ago < 200:
            c, name, cur = CUSTOMERS[0]
        lines = []
        for _ in range(rnd.randint(1, 3)):
            code, iname, price, cost, grp = rnd.choice(ITEMS[:4])
            qty = rnd.randint(1, 20)
            disc = rnd.choice([0, 0, 5, 10])
            lines.append({"ItemCode": code, "ItemDescription": iname, "Quantity": qty, "UnitPrice": price, "DiscountPercent": disc,
                          "LineTotal": round(qty * price * (1 - disc / 100), 2), "WarehouseCode": rnd.choice(WHS), "GrossProfit": round(qty * (price * (1 - disc / 100) - cost), 2)})
        open_ = ago < 100 and rnd.random() < 0.4
        inv.append(_doc(n, 1000 + n, c, name, cur, ago, lines, status="bost_Open" if open_ else "bost_Close", paid=0 if open_ else None, buyer=1 + n % 2))
        n += 1
    for i in range(12):
        src = inv[i * 7]
        crd.append(_doc(2000 + i, 3000 + i, src["CardCode"], src["CardName"], src["DocCurrency"], max(0, 5 + i * 20), [dict(src["DocumentLines"][0], LineTotal=40.0, Quantity=1)], paid=0, status="bost_Open" if i % 3 == 0 else "bost_Close"))
    for i in range(60):
        ago = rnd.randint(0, 300)
        c, name, cur = rnd.choice(CUSTOMERS[:4])
        code, iname, price, cost, grp = rnd.choice(ITEMS)
        qty = rnd.randint(1, 10)
        dd = _doc(4000 + i, 5000 + i, c, name, cur, ago, [{"ItemCode": code, "ItemDescription": iname, "Quantity": qty, "UnitPrice": price, "LineTotal": qty * price,
                                                              "RemainingOpenQuantity": qty if i % 2 else 0, "WarehouseCode": "WH1", "LineStatus": "bost_Open" if i % 2 else "bost_Close"}],
                  status="bost_Open" if i % 2 else "bost_Close", paid=0, due_in=10)
        dd["DocumentLines"][0]["BaseType"] = -1
        ordr.append(dd)
        qt.append(dict(dd, DocEntry=6000 + i, DocNum=7000 + i, DocumentStatus="bost_Close" if i % 3 == 0 else "bost_Open"))
        dl = dict(dd, DocEntry=8000 + i, DocNum=9000 + i, DocDate=d(max(0, ago - 3)), DocumentStatus="bost_Close")
        dl["DocumentLines"] = [dict(dd["DocumentLines"][0], BaseType=17, BaseEntry=dd["DocEntry"], BaseLine=0)]
        dln.append(dl)
    t.update(Invoices=inv, CreditNotes=crd, Orders=ordr, Quotations=qt, DeliveryNotes=dln, Returns=[dict(crd[0], DocEntry=8900)])

    pinv, pcrd, pord, grn, preq = [], [], [], [], []
    for i in range(150):
        ago = rnd.randint(0, 520)
        c, name, cur = rnd.choice(SUPPLIERS)
        code, iname, price, cost, grp = rnd.choice(ITEMS)
        qty = rnd.randint(5, 50)
        up = cost * (3 if i == 17 else 1) * rnd.uniform(0.95, 1.05)
        open_ = ago < 90 and i % 3 == 0
        pinv.append(_doc(10000 + i, 11000 + i, c, name, cur, ago, [{"ItemCode": code, "ItemDescription": iname, "Quantity": qty, "UnitPrice": up, "LineTotal": round(qty * up, 2),
                                                                         "WarehouseCode": "WH1"}], status="bost_Open" if open_ else "bost_Close", paid=0 if open_ else None, ref=f"BILL{i % 140}"))
    pcrd.append(_doc(12000, 12001, "S100", "Acme Aero", "USD", 20, [{"ItemCode": "A1", "ItemDescription": "Valve", "Quantity": 1, "UnitPrice": 60, "LineTotal": 60}], paid=0))
    for i in range(50):
        ago = rnd.randint(0, 200)
        c, name, cur = rnd.choice(SUPPLIERS)
        code, iname, price, cost, grp = rnd.choice(ITEMS)
        qty = rnd.randint(5, 50)
        po = _doc(13000 + i, 14000 + i, c, name, cur, ago, [{"ItemCode": code, "ItemDescription": iname, "Quantity": qty, "UnitPrice": cost, "LineTotal": qty * cost,
                                                                   "RemainingOpenQuantity": qty if i % 2 else 0, "WarehouseCode": "WH1", "ShipDate": d(ago - 10)}],
                  status="bost_Open" if i % 2 else "bost_Close", paid=0, due_in=14)
        pord.append(po)
        g = dict(po, DocEntry=15000 + i, DocNum=16000 + i, DocDate=d(max(0, ago - 12)), DocumentStatus="bost_Open" if i % 4 == 0 else "bost_Close")
        g["DocumentLines"] = [dict(po["DocumentLines"][0], BaseType=22, BaseEntry=po["DocEntry"], BaseLine=0)]
        grn.append(g)
    for i in range(5):
        preq.append({"DocEntry": 17000 + i, "DocNum": 17100 + i, "DocDate": d(10 + i * 30), "DocDueDate": d(i * 30), "RequriedDate": d(i * 30), "DocumentStatus": "bost_Open", "Cancelled": "tNO",
                     "CardCode": None, "DocTotal": 0, "VatSum": 0, "DocumentLines": [{"ItemCode": "A1", "Quantity": 5, "RemainingOpenQuantity": 5, "LineTotal": 0}]})
    t.update(PurchaseInvoices=pinv, PurchaseCreditNotes=pcrd, PurchaseOrders=pord, PurchaseDeliveryNotes=grn, PurchaseRequests=preq, PurchaseReturns=[dict(pcrd[0], DocEntry=12900)])

    inc, out_ = [], []
    for i, doc in enumerate(inv[:200]):
        if doc["DocumentStatus"] == "bost_Close":
            inc.append({"DocEntry": 20000 + i, "DocNum": 21000 + i, "DocDate": d(max(0, (TODAY - date.fromisoformat(doc["DocDate"])).days - rnd.randint(5, 50))), "CardCode": doc["CardCode"], "CardName": doc["CardName"],
                        "DocCurrency": doc["DocCurrency"], "Cancelled": "tNO", "CashSum": 0, "TransferSum": doc["DocTotal"], "TransferAccount": "1100", "DocType": "rCustomer",
                        "PaymentInvoices": [{"DocEntry": doc["DocEntry"], "SumApplied": doc["DocTotal"], "InvoiceType": "it_Invoice"}]})
    for i, doc in enumerate(pinv[:80]):
        if doc["DocumentStatus"] == "bost_Close":
            out_.append({"DocEntry": 22000 + i, "DocNum": 23000 + i, "DocDate": doc["DocDate"], "CardCode": doc["CardCode"], "CardName": doc["CardName"], "DocCurrency": doc["DocCurrency"],
                         "Cancelled": "tNO", "CashSum": doc["DocTotal"], "TransferSum": 0, "CashAccount": "1000", "DocType": "rSupplier",
                         "PaymentInvoices": [{"DocEntry": doc["DocEntry"], "SumApplied": doc["DocTotal"], "InvoiceType": "it_PurchaseInvoice"}]})
    t.update(IncomingPayments=inc, VendorPayments=out_)

    accts = [("1000", "Cash", "at_Other", 1, 5000), ("1100", "Bank", "at_Other", 1, 20000), ("1200", "Receivables", "at_Other", 1, 15000), ("2000", "Payables", "at_Other", 2, -9000),
             ("3000", "Equity", "at_Other", 3, -31000), ("4000", "Sales", "at_Revenues", 4, -50000), ("5000", "COGS", "at_Expenses", 5, 30000), ("6000", "Rent", "at_Expenses", 6, 12000),
             ("6100", "Fuel", "at_Expenses", 6, 3000)]
    t["ChartOfAccounts"] = [{"Code": c, "Name": n, "AccountType": ty, "GroupMask": g, "Balance": b, "ActiveAccount": "tYES", "FatherAccountKey": "", "AcctCurrency": "", "AccountLevel": 1}
                            for c, n, ty, g, b in accts]
    je = []
    for i in range(80):
        amt = round(rnd.uniform(100, 2000), 2) * (200 if i == 5 else 1)
        a, b = rnd.choice([("6000", "1100"), ("6100", "1000"), ("1200", "4000"), ("5000", "1200")])
        je.append({"JdtNum": 30000 + i, "Number": 30000 + i, "ReferenceDate": d(rnd.randint(0, 300)), "DueDate": d(0), "TaxDate": d(0), "Memo": f"Entry {i}", "Reference": f"J{i}", "TransactionCode": "", "Series": 1,
                   "JournalEntryLines": [{"Line_ID": 0, "AccountCode": a, "Debit": amt, "Credit": 0, "LineMemo": "m", "ShortName": a, "ContraAccount": b},
                                         {"Line_ID": 1, "AccountCode": b, "Debit": 0, "Credit": amt, "LineMemo": "m", "ShortName": b, "ContraAccount": a}]})
    t["JournalEntries"] = je

    t["StockTransfers"] = [{"DocEntry": 40000 + i, "DocNum": 41000 + i, "DocDate": d(i * 9), "FromWarehouse": "WH2", "ToWarehouse": "WH1", "Cancelled": "tNO", "DocumentStatus": "bost_Close",
                            "StockTransferLines": [{"ItemCode": "A1", "Quantity": 5, "FromWarehouseCode": "WH2", "WarehouseCode": "WH1"}], "DocumentLines": [{"ItemCode": "A1", "Quantity": 5}]} for i in range(6)]
    t["InventoryGenEntries"] = [{"DocEntry": 42000, "DocNum": 42001, "DocDate": d(20), "Cancelled": "tNO", "DocumentLines": [{"ItemCode": "B2", "Quantity": 100, "LineTotal": 800, "WarehouseCode": "WH1"}]}]
    t["InventoryGenExits"] = [{"DocEntry": 43000, "DocNum": 43001, "DocDate": d(15), "Cancelled": "tNO", "DocumentLines": [{"ItemCode": "D4", "Quantity": 20, "LineTotal": 40, "WarehouseCode": "WH1"}]}]

    t["SalesOpportunities"] = [{"SequentialNo": i, "OpportunityName": f"Deal {i}", "CardCode": "C100", "Status": ["sos_Open", "sos_Won", "sos_Missed"][i % 3], "MaxLocalTotal": 1000 * (i + 1),
                                "ClosingPercentage": 30 + i, "WeightedSumLC": 300 * (i + 1), "CurrentStageNo": 1 + i % 3, "ClosingDate": d(-10)} for i in range(9)]
    t["Activities"] = [{"ActivityCode": i, "Activity": "cn_Meeting", "CardCode": "C100", "StartDate": d(i * 3), "EndDueDate": d(i * 3 - 1), "Closed": "tYES" if i % 2 else "tNO", "HandledBy": 1 + i % 2, "Subject": "Visit"} for i in range(10)]
    t["ServiceCalls"] = [{"ServiceCallID": i, "Subject": f"Issue {i}", "CustomerCode": "C100", "Priority": ["pr_Low", "pr_High"][i % 2], "CreationDate": d(10 + i * 5), "ClosingDate": d(5 + i * 5) if i % 2 else None} for i in range(8)]
    t["ServiceContracts"] = [{"ContractID": i, "CustomerCode": "C100", "CustomerName": "Big Customer", "EndDate": d(-20 * (i + 1)), "Status": "scs_Approved"} for i in range(4)]
    t["ProductionOrders"] = [{"AbsoluteEntry": i, "DocumentNumber": i, "ItemNo": "A1", "ProductionOrderStatus": ["boposPlanned", "boposReleased", "boposClosed"][i % 3], "PostingDate": d(10 + i * 7),
                              "DueDate": d(i * 7), "PlannedQuantity": 100, "CompletedQuantity": 50 * (i % 3)} for i in range(9)]
    extend(t)
    return t


def extend(t):
    """Data for the v0.9 reports (users, dimensions, cheques, approvals, batches...). Deterministic and independent of the main generator."""
    t["Users"] = [{"InternalKey": 1, "UserCode": "manager", "UserName": "Mary Manager"}, {"InternalKey": 2, "UserCode": "clerk", "UserName": "Carl Clerk"}]
    t["Projects"] = [{"Code": "P1", "Name": "Alpha build"}, {"Code": "P2", "Name": "Beta rollout"}]
    t["ProfitCenters"] = [{"CenterCode": "CC1", "CenterName": "North"}, {"CenterCode": "CC2", "CenterName": "South"}]
    t["Branches"] = [{"BPLID": 1, "BPLName": "Nairobi"}, {"BPLID": 2, "BPLName": "Mombasa"}]
    for i, inv in enumerate(t["Invoices"]):
        inv["UserSign"] = 1 + i % 2
        inv["CreationDate"] = inv["DocDate"]
        inv["DocTime"] = ["10:30:00", "23:15:00", "03:05:00", "14:00:00"][i % 4]
        inv["BPL_IDAssignedToInvoice"] = 1 + i % 2
        inv["Project"] = ["P1", "P2", None][i % 3]
        for j, ln in enumerate(inv["DocumentLines"]):
            ln["CostingCode"] = ["CC1", "CC2"][(i + j) % 2]
            ln["LineNum"] = j
            ln["GrossBuyPrice"] = round(ln["UnitPrice"] * (1.4 if i % 23 == 0 else 0.6), 2)       # a few lines sold below cost
    for i, c in enumerate(t["CreditNotes"]):
        c["UserSign"] = 2
        c["CreationDate"] = c["DocDate"]
    for i, p in enumerate(t["PurchaseInvoices"]):
        p["UserSign"] = 1 + i % 2
        p["CreationDate"] = p["DocDate"]
        p["DocTime"] = "09:00:00" if i % 5 else "22:40:00"
        if i % 11 == 0:
            p["DocTotal"] = 5000.0
        if i % 13 == 0:
            p["DocTotal"] = 49000.0
    t["PurchaseInvoices"][3].update(DocDate=d(5), CreationDate=d(5))                                   # leave one open invoice due soon
    # post-dated cheques on a few payments
    for i, pay in enumerate(t["IncomingPayments"][:6]):
        pay["PaymentChecks"] = [{"DueDate": d(-10 - 20 * i), "CheckSum": 1000.0 * (i + 1), "CheckNumber": f"CH{i}", "BankCode": "KCB"}]
    for i, pay in enumerate(t["VendorPayments"][:3]):
        pay["PaymentChecks"] = [{"DueDate": d(-5 - 15 * i), "CheckSum": 700.0 * (i + 1), "CheckNumber": f"IS{i}", "BankCode": "EQY"}]
    # bank ledger lines with open balances, projects and cost centres on journals
    for i, je in enumerate(t["JournalEntries"]):
        for ln in je["JournalEntryLines"]:
            ln["ProjectCode"] = ["P1", "P2", None][i % 3]
            if ln["AccountCode"] in ("1100", "1000"):
                ln["BalanceDueDebit"] = ln["Debit"] if i % 3 == 0 else 0
                ln["BalanceDueCredit"] = ln["Credit"] if i % 3 == 0 else 0
    # approvals: some approved by the creator
    t["ApprovalRequests"] = [{"Code": 500 + i, "ObjectType": "22", "ObjectEntry": 13000 + i, "OriginatorID": 1 + i % 2, "Status": "Y", "CreationDate": d(10 + i * 3),
                              "ApprovalRequestDecisions": [{"ApproverUserCode": (1 + i % 2) if i % 3 == 0 else 3 - (1 + i % 2), "Status": "Y"}]} for i in range(12)]
    # duplicate suppliers: same IBAN and near-identical names
    t["BusinessPartners"]["S100"].update(FederalTaxID="TAX-111", DefaultIBAN="KE00 1111 2222")
    t["BusinessPartners"]["S200"].update(FederalTaxID="TAX-222", DefaultIBAN="KE00 1111 2222")
    t["BusinessPartners"]["S400"] = {"CardCode": "S400", "CardName": "ACME AERO LIMITED", "CardType": "cSupplier", "Valid": "tYES", "Frozen": "tNO", "Currency": "USD", "GroupCode": 200,
                                      "FederalTaxID": "TAX-999", "EmailAddress": "x@y.z", "Phone1": "0700 123 456"}
    t["BusinessPartners"]["C100"].update(CreditLimit=1000.0, CurrentAccountBalance=5000.0)
    t["BusinessPartnersAudit"] = [
        {"CardCode": "S100", "LogInstance": 1, "UpdateDate": d(80), "UserSign": 1, "CardName": "Acme Aero", "CreditLimit": 0, "DefaultIBAN": "KE00 OLD", "FederalTaxID": "TAX-111"},
        {"CardCode": "S100", "LogInstance": 2, "UpdateDate": d(20), "UserSign": 2, "CardName": "Acme Aero", "CreditLimit": 0, "DefaultIBAN": "KE00 1111 2222", "FederalTaxID": "TAX-111"},
        {"CardCode": "C100", "LogInstance": 1, "UpdateDate": d(100), "UserSign": 1, "CardName": "Big Customer", "CreditLimit": 50000, "DefaultIBAN": "", "FederalTaxID": ""},
        {"CardCode": "C100", "LogInstance": 2, "UpdateDate": d(10), "UserSign": 2, "CardName": "Big Customer", "CreditLimit": 90000, "DefaultIBAN": "", "FederalTaxID": ""}]
    # production lines
    for o in t["ProductionOrders"]:
        o["ProductionOrderLines"] = [{"ItemNo": "B2", "PlannedQuantity": 200, "IssuedQuantity": 210 if o["AbsoluteEntry"] % 2 else 150, "Warehouse": "WH1"},
                                      {"ItemNo": "D4", "PlannedQuantity": 400, "IssuedQuantity": 100, "Warehouse": "WH1"}]
    # batches
    t["BatchStock"] = [{"ItemCode": "A1", "BatchNumber": f"B{i}", "WarehouseCode": "WH1", "Quantity": 10 + i, "ExpirationDate": d(-30 * i + 40), "AdmissionDate": d(30 * (i + 1) * 2)} for i in range(8)]
    t["BatchNumberDetails"] = [{"DocEntry": 900 + i, "ItemCode": "A1", "Batch": f"B{i}", "ExpirationDate": d(-30 * i + 40)} for i in range(8)]
    t["StockLog"] = [{"LogEntry": 7000 + k, "ItemCode": "A1", "DocEntry": 100 + k, "DocNum": 200 + k, "DocDate": d(60 - k * 10), "DocumentType": ["20", "15", "13"][k % 3],
                      "CardCode": ["S100", "C100", "C200"][k % 3], "CardName": ["Acme Aero", "Big Customer", "Mid Co"][k % 3], "Quantity": 5,
                      "StockLogLines": [{"LogEntry": 7000 + k, "ItemCode": "A1", "BatchAbsEntry": 903, "Quantity": 5}]} for k in range(5)]
    # delivery variation: a few late, a few partial, two still open (delivered, not invoiced)
    for i, dn in enumerate(t["DeliveryNotes"][4:], start=4):
        if i % 5 == 1:
            for ln in dn["DocumentLines"]:
                ln["Quantity"] = ln["Quantity"] / 2                                # partial delivery
        if i % 7 == 2:
            dn["DocDate"] = d(0)                                                   # delivered today, i.e. late for most orders
    for i, dn in enumerate(t["DeliveryNotes"][:4]):
        dn["DocumentStatus"] = "bost_Open"
        for ln in dn["DocumentLines"]:
            ln["LineStatus"] = "bost_Open"
            ln["RemainingOpenQuantity"] = ln["Quantity"]
