"""Fast, read-only reads straight from the SAP Business One SQL Server database.

The report engine asks for Service Layer entities ("Invoices", "Items", ...) with an OData-style $select/$filter.
This module answers the same questions from SQL Server and returns records in the SAME shape the Service Layer
uses (DocumentLines, Cancelled = tYES/tNO, ...), so every report works unchanged and is typically far faster.

Safety: SELECT only; table names come from the fixed map below; filter values are bound as parameters; columns are
intersected with what the database really has (so an older or newer patch level cannot cause "invalid column").
Anything it does not understand raises Unsupported and the engine falls back to the Service Layer for that read.
"""
import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from app.core.config import settings

log = logging.getLogger(__name__)


class Unsupported(Exception):
    """This entity or filter is not handled here; use the Service Layer."""


class SqlUnavailable(Exception):
    """SQL Server cannot be used right now (driver, login, network)."""


class Enum:
    """Raw SQL code <-> Service Layer enum string."""
    def __init__(self, mapping: dict, default=None, null=None):
        self.m, self.default, self.null = mapping, default, null

    def __call__(self, raw):
        if raw is None:
            return self.null                        # NULL stays "unknown" unless the column is a Y/N flag
        k = str(raw).strip().upper()
        if k in self.m:
            return self.m[k]
        return self.default if self.default is not None else raw

    def inverse(self, value) -> list:
        return [k for k, v in self.m.items() if v == value]


YN = Enum({"Y": "tYES", "N": "tNO"}, "tNO", null="tNO")
CANCELLED = Enum({"N": "tNO", "Y": "tYES", "C": "tYES"}, "tNO", null="tNO")      # 'C' is the cancelling document: dropped together with the original
DSTATUS = Enum({"O": "bost_Open", "C": "bost_Close"}, "bost_Close")
DOCTYPE = Enum({"I": "dDocument_Items", "S": "dDocument_Service"})
BPTYPE = Enum({"C": "cCustomer", "S": "cSupplier", "L": "cLid"})
ACCT = Enum({"I": "at_Revenues", "E": "at_Expenses", "N": "at_Other"})
ACTIVE = Enum({"N": "tYES", "Y": "tNO"}, "tYES", null="tYES")
PAYTYPE = Enum({"C": "rCustomer", "S": "rSupplier", "A": "rAccount"})
INVTYPE = Enum({"13": "it_Invoice", "14": "it_CredItnote", "18": "it_PurchaseInvoice", "19": "it_PurchaseCreditNote",
                "203": "it_DownPayment", "204": "it_PurchaseDownPayment"})
PRODSTATUS = Enum({"P": "boposPlanned", "R": "boposReleased", "L": "boposClosed", "C": "boposCancelled"})
OPPSTATUS = Enum({"O": "sos_Open", "W": "sos_Sold", "L": "sos_Missed"})
PRIORITY = Enum({"L": "pr_Low", "M": "pr_Normal", "H": "pr_High"})
CONTRACT = Enum({"A": "scs_Approved", "D": "scs_Draft", "T": "scs_Terminated", "H": "scs_OnHold", "E": "scs_Expired"})


class HM:
    """SAP stores a posting time as an integer such as 1430 (14:30); the Service Layer shows "14:30:00"."""
    def __call__(self, raw):
        if raw is None:
            return None
        if isinstance(raw, str) and ":" in raw:
            return raw
        try:
            n = int(raw)
        except (TypeError, ValueError):
            return None
        return f"{n // 100:02d}:{n % 100:02d}:00"

    def inverse(self, value) -> list:
        return []


TIME = HM()


def norm(mapping: dict) -> dict:
    """{sql column: sl name | (sl name, Enum) | [those...]}  ->  {sql column: [(sl name, Enum|None), ...]}"""
    out = {}
    for col, v in mapping.items():
        items = v if isinstance(v, list) else [v]
        out[col] = [(i, None) if isinstance(i, str) else i for i in items]
    return out


DOC_H = norm({
    "DocEntry": "DocEntry", "DocNum": "DocNum", "DocDate": "DocDate", "DocDueDate": "DocDueDate", "TaxDate": "TaxDate",
    "CardCode": "CardCode", "CardName": "CardName", "NumAtCard": "NumAtCard", "DocTotal": "DocTotal", "VatSum": "VatSum",
    "PaidToDate": "PaidToDate", "Comments": "Comments", "DiscPrcnt": "DiscountPercent", "DocCur": "DocCurrency", "DocRate": "DocRate",
    "SlpCode": "SalesPersonCode", "OwnerCode": "DocumentsOwner", "CANCELED": ("Cancelled", CANCELLED), "DocStatus": ("DocumentStatus", DSTATUS),
    "DocType": ("DocType", DOCTYPE), "ReqDate": ["RequriedDate", "RequiredDate"], "Series": "Series", "ObjType": "ObjType",
    "UserSign": "UserSign", "CreateDate": "CreationDate", "DocTime": ("DocTime", TIME), "Project": "Project", "BPLId": "BPL_IDAssignedToInvoice",
})
DOC_L = norm({
    "DocEntry": "DocEntry", "LineNum": "LineNum", "ItemCode": "ItemCode", "Dscription": "ItemDescription", "Quantity": "Quantity",
    "Price": "UnitPrice", "DiscPrcnt": "DiscountPercent", "LineTotal": "LineTotal", "WhsCode": "WarehouseCode", "GrssProfit": "GrossProfit",
    "GrossBuyPr": "GrossBuyPrice", "OpenQty": ["RemainingOpenQuantity", "OpenQuantity"], "LineStatus": ("LineStatus", DSTATUS),
    "BaseType": "BaseType", "BaseEntry": "BaseEntry", "BaseLine": "BaseLine", "ShipDate": "ShipDate", "AcctCode": "AccountCode",
    "VatSum": "VatSum", "StockPrice": "StockPrice", "Currency": "Currency", "Rate": "Rate", "unitMsr": "MeasureUnit",
    "Project": "ProjectCode", "OcrCode": "CostingCode", "OcrCode2": "CostingCode2",
})


@dataclass
class Child:
    table: str
    join: tuple            # (child column, header column)
    cmap: dict
    collections: tuple     # the Service Layer property name(s) the rows are attached under


@dataclass
class Spec:
    table: str
    key: str
    hmap: dict
    children: tuple = ()
    ignore: frozenset = frozenset()           # filter fields that do not exist as columns (re-applied by the engine)
    order: str | None = None


def doc(table, lines, **kw):
    return Spec(table, "DocEntry", DOC_H, (Child(lines, ("DocEntry", "DocEntry"), DOC_L, ("DocumentLines",)),), **kw)


SPECS: dict[str, Spec] = {
    "Invoices": doc("OINV", "INV1"), "CreditNotes": doc("ORIN", "RIN1"), "DeliveryNotes": doc("ODLN", "DLN1"),
    "Returns": doc("ORDN", "RDN1"), "Orders": doc("ORDR", "RDR1"), "Quotations": doc("OQUT", "QUT1"),
    "PurchaseInvoices": doc("OPCH", "PCH1"), "PurchaseCreditNotes": doc("ORPC", "RPC1"), "PurchaseDeliveryNotes": doc("OPDN", "PDN1"),
    "PurchaseReturns": doc("ORPD", "RPD1"), "PurchaseOrders": doc("OPOR", "POR1"), "PurchaseRequests": doc("OPRQ", "PRQ1"),
    "InventoryGenEntries": doc("OIGN", "IGN1"), "InventoryGenExits": doc("OIGE", "IGE1"),
    "StockTransfers": Spec("OWTR", "DocEntry", norm({
        "DocEntry": "DocEntry", "DocNum": "DocNum", "DocDate": "DocDate", "Filler": "FromWarehouse", "ToWhsCode": "ToWarehouse",
        "CANCELED": ("Cancelled", CANCELLED), "DocStatus": ("DocumentStatus", DSTATUS), "Comments": "Comments"}),
        (Child("WTR1", ("DocEntry", "DocEntry"), norm({
            "DocEntry": "DocEntry", "ItemCode": "ItemCode", "Dscription": "ItemDescription", "Quantity": "Quantity", "FromWhsCod": "FromWarehouseCode",
            "WhsCode": "WarehouseCode", "LineTotal": "LineTotal", "StockPrice": "StockPrice"}), ("StockTransferLines", "DocumentLines")),)),
    "IncomingPayments": Spec("ORCT", "DocEntry", norm({
        "DocEntry": "DocEntry", "DocNum": "DocNum", "DocDate": "DocDate", "CardCode": "CardCode", "CardName": "CardName", "DocCurr": "DocCurrency",
        "CashSum": "CashSum", "TrsfrSum": "TransferSum", "CheckSum": "CheckSum", "CreditSum": "CreditSum", "TrsfrAcct": "TransferAccount", "CashAcct": "CashAccount",
        "Canceled": ("Cancelled", CANCELLED), "DocType": ("DocType", PAYTYPE), "Comments": "Remarks", "TrsfrRef": "TransferReference", "NoDocSum": "NoDocSum",
        "UserSign": "UserSign", "CreateDate": "CreationDate"}),
        (Child("RCT2", ("DocNum", "DocEntry"), norm({"DocNum": "PaymentEntry", "DocEntry": "DocEntry", "SumApplied": "SumApplied", "InvType": ("InvoiceType", INVTYPE)}), ("PaymentInvoices",)),
         Child("RCT1", ("DocNum", "DocEntry"), norm({"DocNum": "PaymentEntry", "DueDate": "DueDate", "CheckSum": "CheckSum", "CheckNum": "CheckNumber", "BankCode": "BankCode",
                                                      "CheckAct": "CheckAccount"}), ("PaymentChecks",)))),
    "JournalEntries": Spec("OJDT", "TransId", norm({
        "TransId": ["JdtNum", "Number"], "RefDate": "ReferenceDate", "DueDate": "DueDate", "TaxDate": "TaxDate", "Memo": "Memo", "Ref1": "Reference",
        "TransCode": "TransactionCode", "Series": "Series", "UserSign": "UserSign", "CreateDate": "CreationDate"}),
        (Child("JDT1", ("TransId", "TransId"), norm({
            "TransId": "TransId", "Line_ID": "Line_ID", "Account": "AccountCode", "Debit": "Debit", "Credit": "Credit", "LineMemo": "LineMemo",
            "ShortName": "ShortName", "ContraAct": "ContraAccount", "Project": "ProjectCode", "ProfitCode": "CostingCode",
            "BalDueDeb": "BalanceDueDebit", "BalDueCred": "BalanceDueCredit", "RefDate": "ReferenceDate"}), ("JournalEntryLines",)),), ignore=frozenset({"Cancelled"})),
    "Items": Spec("OITM", "ItemCode", norm({
        "ItemCode": "ItemCode", "ItemName": "ItemName", "ItmsGrpCod": "ItemsGroupCode", "InvntItem": ("InventoryItem", YN), "SellItem": ("SalesItem", YN),
        "PrchseItem": ("PurchaseItem", YN), "validFor": ("Valid", YN), "frozenFor": ("Frozen", YN), "AvgPrice": ["MovingAveragePrice", "AvgStdPrice"],
        "LastPurPrc": "LastPurchasePrice", "OnHand": "QuantityOnStock", "OnOrder": "QuantityOrderedFromVendors", "IsCommited": "QuantityOrderedByCustomers",
        "DfltWH": "DefaultWarehouse"}),
        (Child("OITW", ("ItemCode", "ItemCode"), norm({
            "ItemCode": "ItemCode", "WhsCode": "WarehouseCode", "OnHand": "InStock", "IsCommited": "Committed", "OnOrder": "Ordered", "MinStock": "MinimalStock",
            "MaxStock": "MaximalStock", "AvgPrice": "StandardAveragePrice"}), ("ItemWarehouseInfoCollection",)),
         Child("ITM1", ("ItemCode", "ItemCode"), norm({"ItemCode": "ItemCode", "PriceList": "PriceList", "Price": "Price"}), ("ItemPrices",)))),
    "BusinessPartners": Spec("OCRD", "CardCode", norm({
        "CardCode": "CardCode", "CardName": "CardName", "CardType": ("CardType", BPTYPE), "GroupCode": "GroupCode", "Currency": "Currency", "CreateDate": "CreateDate",
        "E_Mail": "EmailAddress", "Phone1": "Phone1", "GroupNum": "PayTermsGrpCode", "LicTradNum": "FederalTaxID", "CreditLine": "CreditLimit",
        "Balance": "CurrentAccountBalance", "OrdersBal": "OpenOrdersBalance", "validFor": ("Valid", YN), "frozenFor": ("Frozen", YN), "SlpCode": "SalesPersonCode",
        "City": "City", "Country": "Country", "DflAccount": "DefaultAccount", "DflIBAN": "DefaultIBAN"})),
    "ChartOfAccounts": Spec("OACT", "AcctCode", norm({
        "AcctCode": "Code", "AcctName": "Name", "ActType": ("AccountType", ACCT), "GroupMask": "GroupMask", "CurrTotal": "Balance", "FatherNum": "FatherAccountKey",
        "ActCurr": "AcctCurrency", "Levels": "AccountLevel", "FrozenFor": ("ActiveAccount", ACTIVE)})),
    "ItemGroups": Spec("OITB", "ItmsGrpCod", norm({"ItmsGrpCod": "Number", "ItmsGrpNam": "GroupName"})),
    "Warehouses": Spec("OWHS", "WhsCode", norm({"WhsCode": "WarehouseCode", "WhsName": "WarehouseName"})),
    "SalesPersons": Spec("OSLP", "SlpCode", norm({"SlpCode": "SalesEmployeeCode", "SlpName": "SalesEmployeeName"})),
    "BusinessPartnerGroups": Spec("OCRG", "GroupCode", norm({"GroupCode": "Code", "GroupName": "Name"})),
    "PriceLists": Spec("OPLN", "ListNum", norm({"ListNum": "PriceListNo", "ListName": "PriceListName"})),
    "Activities": Spec("OCLG", "ClgCode", norm({
        "ClgCode": "ActivityCode", "Action": "Activity", "CardCode": "CardCode", "Recontact": ["StartDate", "ActivityDate"], "endDate": "EndDueDate",
        "Closed": ("Closed", YN), "AttendUser": ["HandledBy", "HandledByEmployee"], "Details": ["Details", "Subject"]})),
    "ServiceCalls": Spec("OSCL", "callID", norm({
        "callID": ["ServiceCallID", "DocNum"], "subject": "Subject", "customer": ["CustomerCode", "CardCode"], "custmrName": "CustomerName",
        "Priority": ("Priority", PRIORITY), "createDate": "CreationDate", "closeDate": "ClosingDate"})),
    "ServiceContracts": Spec("OCTR", "ContractID", norm({
        "ContractID": "ContractID", "CstmrCode": ["CustomerCode", "CardCode"], "CstmrName": "CustomerName", "StartDate": "StartDate", "EndDate": "EndDate",
        "Status": ("Status", CONTRACT)})),
    "ProductionOrders": Spec("OWOR", "DocEntry", norm({
        "DocEntry": "AbsoluteEntry", "DocNum": "DocumentNumber", "ItemCode": "ItemNo", "Status": ("ProductionOrderStatus", PRODSTATUS), "PostDate": "PostingDate",
        "StartDate": "StartDate", "DueDate": "DueDate", "PlannedQty": "PlannedQuantity", "CmpltQty": "CompletedQuantity", "RjctQty": "RejectedQuantity",
        "Warehouse": "Warehouse", "Project": "Project"}),
        (Child("WOR1", ("DocEntry", "DocEntry"), norm({"DocEntry": "DocEntry", "ItemCode": "ItemNo", "PlannedQty": "PlannedQuantity", "IssuedQty": "IssuedQuantity",
                                                       "wareHouse": "Warehouse", "BaseQty": "BaseQuantity"}), ("ProductionOrderLines",)),)),
    "SalesOpportunities": Spec("OOPR", "OpprId", norm({
        "OpprId": "SequentialNo", "OpprName": "OpportunityName", "CardCode": "CardCode", "Status": ("Status", OPPSTATUS), "MaxSumLoc": "MaxLocalTotal",
        "ClosePrcnt": "ClosingPercentage", "WtSumLoc": "WeightedSumLC", "Step_Id": "CurrentStageNo", "CloseDate": "ClosingDate"})),
}
SPECS["VendorPayments"] = Spec("OVPM", "DocEntry", SPECS["IncomingPayments"].hmap, (
    Child("VPM2", ("DocNum", "DocEntry"), SPECS["IncomingPayments"].children[0].cmap, ("PaymentInvoices",)),
    Child("VPM1", ("DocNum", "DocEntry"), SPECS["IncomingPayments"].children[1].cmap, ("PaymentChecks",))))

SPECS.update({
    "Users": Spec("OUSR", "USERID", norm({"USERID": "InternalKey", "USER_CODE": "UserCode", "U_NAME": "UserName"})),
    "Projects": Spec("OPRJ", "PrjCode", norm({"PrjCode": "Code", "PrjName": "Name"})),
    "ProfitCenters": Spec("OPRC", "PrcCode", norm({"PrcCode": "CenterCode", "PrcName": "CenterName"})),
    "Branches": Spec("OBPL", "BPLId", norm({"BPLId": "BPLID", "BPLName": "BPLName"})),
    "ApprovalRequests": Spec("OWDD", "WddCode", norm({
        "WddCode": "Code", "ObjType": "ObjectType", "DocEntry": "ObjectEntry", "OwnerID": "OriginatorID", "Status": "Status", "CreateDate": "CreationDate"}),
        (Child("WDD1", ("WddCode", "WddCode"), norm({"WddCode": "Code", "UserID": "ApproverUserCode", "Status": "Status"}), ("ApprovalRequestDecisions",)),)),
    "BusinessPartnersAudit": Spec("ACRD", "LogInstanc", norm({
        "CardCode": "CardCode", "LogInstanc": "LogInstance", "UpdateDate": "UpdateDate", "UserSign": "UserSign", "CardName": "CardName", "CreditLine": "CreditLimit",
        "DflAccount": "DefaultAccount", "DflIBAN": "DefaultIBAN", "LicTradNum": "FederalTaxID", "GroupNum": "PayTermsGrpCode", "ListNum": "PriceListNum"})),
    "BatchStock": Spec("OIBT", "ItemCode", norm({
        "ItemCode": "ItemCode", "BatchNum": "BatchNumber", "WhsCode": "WarehouseCode", "Quantity": "Quantity", "ExpDate": "ExpirationDate", "InDate": "AdmissionDate",
        "MnfDate": "ManufacturingDate"})),
    "BatchNumberDetails": Spec("OBTN", "AbsEntry", norm({
        "AbsEntry": "DocEntry", "ItemCode": "ItemCode", "DistNumber": "Batch", "ExpDate": "ExpirationDate", "InDate": "AdmissionDate"})),
    "StockLog": Spec("OITL", "LogEntry", norm({
        "LogEntry": "LogEntry", "ItemCode": "ItemCode", "DocEntry": "DocEntry", "DocNum": "DocNum", "DocDate": "DocDate", "DocType": "DocumentType", "CardCode": "CardCode",
        "CardName": "CardName", "DocQty": "Quantity"}),
        (Child("ITL1", ("LogEntry", "LogEntry"), norm({"LogEntry": "LogEntry", "ItemCode": "ItemCode", "MdAbsEntry": "BatchAbsEntry", "Quantity": "Quantity"}), ("StockLogLines",)),)),
})

# Reverse lookup per spec: Service Layer name -> (sql column, Enum|None)
def _reverse(m: dict) -> dict:
    out = {}
    for col, items in m.items():
        for sl, fn in items:
            out.setdefault(sl, (col, fn))
    return out


# ----------------------------------------------------------------------
# $filter parsing: "A ge '2026-01-01' and B eq 'tNO'"  (all the engine ever sends)
# ----------------------------------------------------------------------
_COND = re.compile(r"\s*(\w+)\s+(eq|ne|ge|gt|le|lt)\s+('(?:[^']|'')*'|-?\d+(?:\.\d+)?)\s*", re.I)
_OPS = {"eq": "=", "ne": "<>", "ge": ">=", "gt": ">", "le": "<=", "lt": "<"}
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_filter(text: str | None) -> list[tuple]:
    out, pos, text = [], 0, (text or "").strip()
    while pos < len(text):
        m = _COND.match(text, pos)
        if not m:
            raise Unsupported(f"filter not understood: {text[pos:pos + 40]!r}")
        v = m.group(3)
        val = v[1:-1].replace("''", "'") if v.startswith("'") else (float(v) if "." in v else int(v))
        out.append((m.group(1), m.group(2).lower(), val))
        pos = m.end()
        if pos < len(text):
            if not text[pos:pos + 3].lower() == "and":
                raise Unsupported("only 'and' filters are supported")
            pos += 3
    return out


def _clean(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime):
        return v.date().isoformat() if not (v.hour or v.minute or v.second) else v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, str):
        return v.rstrip()
    if isinstance(v, bytes):
        return None
    return v


@dataclass
class SqlSource:
    connect: object = None                       # callable -> DB-API connection; None = build from settings
    dialect: str = "mssql"                       # "sqlite" exists only so the tests can run without SQL Server
    _cols: dict = field(default_factory=dict)
    last_error: str | None = None

    # ---- connection
    @staticmethod
    def configured() -> bool:
        return bool(settings.SQL_SERVER) and settings.REPORT_SOURCE != "service_layer"

    def _conn_str(self) -> str:
        db = settings.SQL_DATABASE or settings.SAP_COMPANY_DB
        if not (settings.SQL_SERVER and db):
            raise SqlUnavailable("SQL_SERVER and SQL_DATABASE (or SAP_COMPANY_DB) must be set.")
        parts = [f"DRIVER={{{settings.SQL_DRIVER}}}", f"SERVER={settings.SQL_SERVER}", f"DATABASE={db}", "ApplicationIntent=ReadOnly",
                 f"TrustServerCertificate={'yes' if settings.SQL_TRUST_SERVER_CERT else 'no'}", "APP=MIKE-Reports"]
        if settings.SQL_TRUSTED_CONNECTION:
            parts.append("Trusted_Connection=yes")
        else:
            if not settings.SQL_USER:
                raise SqlUnavailable("SQL_USER and SQL_PASSWORD must be set (or SQL_TRUSTED_CONNECTION=true).")
            parts += [f"UID={settings.SQL_USER}", f"PWD={settings.SQL_PASSWORD}"]
        return ";".join(parts)

    def _open(self):
        if self.connect:
            return self.connect()
        try:
            import pyodbc
        except ImportError as exc:
            raise SqlUnavailable("The pyodbc package is not installed (pip install pyodbc) or the ODBC driver is missing.") from exc
        try:
            conn = pyodbc.connect(self._conn_str(), timeout=15, autocommit=True)
        except pyodbc.Error as exc:
            raise SqlUnavailable(f"Cannot connect to SQL Server: {str(exc)[:200]}") from exc
        conn.timeout = settings.SQL_TIMEOUT
        cur = conn.cursor()
        if settings.SQL_READ_UNCOMMITTED:
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        cur.execute("SET LOCK_TIMEOUT 20000")
        return conn

    # ---- helpers (blocking; run in a worker thread)
    def _columns(self, cur, table: str) -> dict:
        if table not in self._cols:
            if self.dialect == "sqlite":
                cur.execute(f"PRAGMA table_info({table})")
                names = [r[1] for r in cur.fetchall()]
            else:
                cur.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = ?", (table,))
                names = [r[0] for r in cur.fetchall()]
            if not names:
                raise Unsupported(f"table {table} not found")
            self._cols[table] = {n.lower(): n for n in names}
        return self._cols[table]

    def _run(self, cur, sql: str, params: list, limit: int | None = None):
        cur.execute(sql, params)
        names = [d[0] for d in cur.description]
        rows = cur.fetchmany(limit) if limit else cur.fetchall()
        return [dict(zip(names, (_clean(v) for v in r))) for r in rows]

    def _where(self, spec: Spec, cols: dict, cond: list[tuple], alias: str) -> tuple[str, list]:
        rev, parts, params = _reverse(spec.hmap), [], []
        for fld, op, val in cond:
            if fld in spec.ignore:
                continue
            if fld not in rev:
                raise Unsupported(f"no column for filter field {fld}")
            col, fn = rev[fld]
            actual = cols.get(col.lower())
            if not actual:
                raise Unsupported(f"column {col} missing")
            if fn is not None:
                if op not in ("eq", "ne"):
                    raise Unsupported("range filter on an enum column")
                raws = fn.inverse(val)
                if not raws:
                    raise Unsupported(f"unknown value {val!r} for {fld}")
                ph = ",".join("?" * len(raws))
                parts.append(f"{alias}.[{actual}] {'NOT IN' if op == 'ne' else 'IN'} ({ph})")
                params += raws
            else:
                if isinstance(val, str) and _DATE.match(val):
                    val = val if self.dialect == "sqlite" else date.fromisoformat(val)
                parts.append(f"{alias}.[{actual}] {_OPS[op]} ?")
                params.append(val)
        return (" WHERE " + " AND ".join(parts)) if parts else "", params

    def _wanted(self, m: dict, cols: dict, select: set | None, must: set) -> list[str]:
        """SQL columns to read: those behind the requested Service Layer fields (or all mapped/known columns)."""
        want = []
        for col, items in m.items():
            if select is None or any(sl in select for sl, _ in items) or col in must:
                if col.lower() in cols:
                    want.append(cols[col.lower()])
        return want

    def _fetch_sync(self, entity: str, select: str | None, filt: str | None, cap: int) -> list[dict]:
        spec = SPECS.get(entity)
        if spec is None:
            raise Unsupported(f"entity {entity} not mapped")
        cond = parse_filter(filt)
        sel = {x.strip() for x in select.split(",") if x.strip()} if select else None
        conn = self._open()
        try:
            cur = conn.cursor()
            cols = self._columns(cur, spec.table)
            where, params = self._where(spec, cols, cond, "h")
            if sel is None:
                wanted = list(cols.values())                      # everything: unknown columns keep their SQL names
            else:
                wanted = self._wanted(spec.hmap, cols, sel, {spec.key})
                for ch in spec.children:                           # the column children are joined on must be read too
                    jc = cols.get(ch.join[1].lower())
                    if jc and jc not in wanted:
                        wanted.append(jc)
            if not wanted:
                raise Unsupported("no known columns requested")
            collist = ", ".join(f"h.[{c}]" for c in dict.fromkeys(wanted))
            order = f" ORDER BY h.[{cols[spec.key.lower()]}]" if spec.key.lower() in cols else ""
            if self.dialect == "sqlite":
                sql = f"SELECT {collist} FROM {spec.table} h{where}{order} LIMIT {int(cap)}"
            else:
                sql = f"SELECT TOP ({int(cap)}) {collist} FROM {spec.table} h{where}{order}"
            heads = self._run(cur, sql, params)

            # children (lines etc.) only when asked for
            for ch in spec.children:
                names = ch.collections
                if sel is not None and not any(n in sel for n in names):
                    continue
                ccols = self._columns(cur, ch.table)
                cwant = list(self._wanted(ch.cmap, ccols, None, set()))
                jc_actual = ccols.get(ch.join[0].lower())
                if not jc_actual:
                    continue
                if jc_actual not in cwant:
                    cwant.append(jc_actual)
                hcol = cols.get(ch.join[1].lower())
                if not hcol:
                    continue
                cl = ", ".join(f"l.[{c}]" for c in cwant)
                sql = f"SELECT {cl} FROM {ch.table} l INNER JOIN {spec.table} h ON l.[{jc_actual}] = h.[{hcol}]{where}"
                grouped: dict = {}
                for row in self._run(cur, sql, params):
                    key = row.get(jc_actual)
                    grouped.setdefault(key, []).append(self._map(ch.cmap, row, keep_unknown=True))
                for h in heads:
                    kids = grouped.get(h.get(hcol), [])
                    for n in names:
                        h["__" + n] = kids
        finally:
            try:
                conn.close()
            except Exception:
                pass

        out = []
        for h in heads:
            rec = self._map(spec.hmap, h, keep_unknown=sel is None)
            for ch in spec.children:
                for n in ch.collections:
                    if "__" + n in h:
                        rec[n] = h["__" + n]
            out.append(rec)
        return out

    @staticmethod
    def _map(m: dict, row: dict, keep_unknown: bool) -> dict:
        lower = {k.lower(): k for k in m}
        out = {}
        for col, v in row.items():
            if col.startswith("__"):
                continue
            k = lower.get(col.lower())
            if k is None:
                if keep_unknown:
                    out.setdefault(col, v)
                continue
            for sl, fn in m[k]:
                out[sl] = fn(v) if fn else v
        return out

    # ---- public (async) API
    async def fetch(self, entity: str, query: dict, cap: int) -> list[dict]:
        t0 = time.monotonic()
        try:
            rows = await asyncio.to_thread(self._fetch_sync, entity, query.get("$select"), query.get("$filter"), cap)
        except (Unsupported, SqlUnavailable):
            raise
        except Exception as exc:                  # driver errors: bad SQL, timeouts, permissions
            self.last_error = str(exc)[:300]
            raise SqlUnavailable(f"SQL Server read of {entity} failed: {self.last_error}") from exc
        log.info("sql read %s: %d rows in %.2fs", entity, len(rows), time.monotonic() - t0)
        return rows

    def _currency_sync(self) -> str | None:
        conn = self._open()
        try:
            cur = conn.cursor()
            cur.execute("SELECT MainCurncy FROM OADM" if self.dialect == "sqlite" else "SELECT TOP 1 MainCurncy FROM OADM")
            r = cur.fetchone()
            return (r[0] or "").strip() if r else None
        finally:
            conn.close()

    async def local_currency(self) -> str | None:
        try:
            return await asyncio.to_thread(self._currency_sync)
        except Exception:
            return None

    def _selftest_sync(self) -> dict:
        conn = self._open()
        out = {"entities": {}, "missing_columns": {}}
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            for name, spec in SPECS.items():
                try:
                    cols = self._columns(cur, spec.table)
                except Unsupported:
                    out["entities"][name] = "table not found"
                    continue
                miss = [c for c in spec.hmap if c.lower() not in cols]
                for ch in spec.children:
                    try:
                        cc = self._columns(cur, ch.table)
                        miss += [f"{ch.table}.{c}" for c in ch.cmap if c.lower() not in cc]
                    except Unsupported:
                        miss.append(f"{ch.table} (table)")
                out["entities"][name] = "ok" if not miss else "ok, some columns missing"
                if miss:
                    out["missing_columns"][name] = miss
            return out
        finally:
            conn.close()

    def _table_columns_sync(self, table: str) -> list[str]:
        conn = self._open()
        try:
            cur = conn.cursor()
            cur.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = ? ORDER BY ORDINAL_POSITION", (table,))
            return [r[0] for r in cur.fetchall()]
        finally:
            conn.close()

    async def table_columns(self, table: str) -> list[str]:
        """Column names of one table (for checking a mapping against your own database). Name is validated; no data is read."""
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,30}", table or ""):
            raise Unsupported("not a valid table name")
        return await asyncio.to_thread(self._table_columns_sync, table)

    async def selftest(self) -> dict:
        t0 = time.monotonic()
        try:
            r = await asyncio.to_thread(self._selftest_sync)
        except SqlUnavailable as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:300]}
        r["ok"] = True
        r["ms"] = int((time.monotonic() - t0) * 1000)
        return r


_source: SqlSource | None = None


def get_source() -> SqlSource | None:
    """The shared SQL reader when SQL Server is configured, else None (reports use the Service Layer)."""
    global _source
    if not SqlSource.configured():
        return None
    if _source is None:
        _source = SqlSource()
    return _source
