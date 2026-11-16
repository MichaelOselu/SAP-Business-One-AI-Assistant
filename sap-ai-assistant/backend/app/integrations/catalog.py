"""Registry of SAP Business One Service Layer entities the assistant may read.

This is the allow-list behind the generic /records API and the future LLM
tools: an entity that is not listed here cannot be queried. Entity names
follow the Service Layer metadata; run GET /api/sap/entities/check to see
which ones exist in YOUR installed version (names and fields vary a little
between 10.0 patch levels).
"""
from dataclasses import dataclass, asdict

DOC_SELECT = (
    "DocEntry,DocNum,DocDate,DocDueDate,CardCode,CardName,"
    "DocTotal,DocCurrency,DocumentStatus,Cancelled,Comments"
)
BP_SEARCH = ("CardCode", "CardName")


@dataclass(frozen=True)
class Entity:
    slug: str                   # public name used in URLs
    entity: str                 # Service Layer entity set
    group: str
    description: str
    key_type: str = "int"       # "int" or "str" (for GET by key)
    date_field: str | None = None
    default_select: str | None = None   # None = all fields
    search_fields: tuple[str, ...] = ()
    is_document: bool = False   # has DocumentLines

    def public(self) -> dict:
        d = asdict(self)
        d.pop("default_select")
        d["search_fields"] = list(self.search_fields)
        return d


def _doc(slug, entity, group, description, **kw):
    return Entity(
        slug=slug, entity=entity, group=group, description=description,
        date_field=kw.pop("date_field", "DocDate"),
        default_select=kw.pop("default_select", DOC_SELECT),
        search_fields=BP_SEARCH, is_document=True, **kw
    )


_ENTITIES: list[Entity] = [
    # ---------------- Sales ----------------
    _doc("sales-quotations", "Quotations", "sales", "Sales quotations"),
    _doc("sales-orders", "Orders", "sales", "Sales orders"),
    _doc("sales-deliveries", "DeliveryNotes", "sales", "Delivery notes"),
    _doc("sales-invoices", "Invoices", "sales", "A/R invoices"),
    _doc("sales-returns", "Returns", "sales", "Sales returns"),
    _doc("sales-credit-memos", "CreditNotes", "sales", "A/R credit memos"),
    _doc("sales-down-payments", "DownPayments", "sales", "A/R down payment invoices"),
    _doc("drafts", "Drafts", "sales", "Draft documents of any type"),

    # ---------------- Purchasing ----------------
    _doc("purchase-requests", "PurchaseRequests", "purchasing", "Purchase requests"),
    _doc("purchase-quotations", "PurchaseQuotations", "purchasing", "Purchase quotations"),
    _doc("purchase-orders", "PurchaseOrders", "purchasing", "Purchase orders"),
    _doc("goods-receipt-pos", "PurchaseDeliveryNotes", "purchasing", "Goods receipt POs"),
    _doc("goods-returns", "PurchaseReturns", "purchasing", "Goods returns"),
    _doc("purchase-invoices", "PurchaseInvoices", "purchasing", "A/P invoices"),
    _doc("purchase-credit-memos", "PurchaseCreditNotes", "purchasing", "A/P credit memos"),
    _doc("purchase-down-payments", "PurchaseDownPayments", "purchasing", "A/P down payment invoices"),

    # ---------------- Business partners / master data ----------------
    Entity("business-partners", "BusinessPartners", "master-data",
           "Customers, suppliers and leads", "str",
           default_select="CardCode,CardName,CardType,GroupCode,Phone1,EmailAddress,Currency,Valid,CurrentAccountBalance",
           search_fields=BP_SEARCH),
    Entity("business-partner-groups", "BusinessPartnerGroups", "master-data",
           "Customer / supplier groups", "int"),
    Entity("items", "Items", "master-data", "Item master data", "str",
           default_select="ItemCode,ItemName,ItemsGroupCode,QuantityOnStock,QuantityOrderedFromVendors,QuantityOrderedByCustomers,InventoryItem,SalesItem,PurchaseItem,Valid",
           search_fields=("ItemCode", "ItemName")),
    Entity("item-groups", "ItemGroups", "master-data", "Item groups", "int",
           default_select="Number,GroupName"),
    Entity("warehouses", "Warehouses", "master-data", "Warehouses", "str",
           default_select="WarehouseCode,WarehouseName",
           search_fields=("WarehouseCode", "WarehouseName")),
    Entity("price-lists", "PriceLists", "master-data", "Price lists", "int"),
    Entity("special-prices", "SpecialPrices", "master-data", "Special prices per business partner", "str"),
    Entity("manufacturers", "Manufacturers", "master-data", "Item manufacturers", "int"),
    Entity("units-of-measure", "UnitOfMeasurements", "master-data", "Units of measure", "int"),
    Entity("uom-groups", "UnitOfMeasurementGroups", "master-data", "UoM groups", "int"),
    Entity("sales-employees", "SalesPersons", "master-data", "Sales employees / buyers", "int",
           search_fields=("SalesEmployeeName",)),
    Entity("employees", "EmployeesInfo", "master-data", "Employee master data", "int"),
    Entity("payment-terms", "PaymentTermsTypes", "master-data", "Payment terms", "int"),
    Entity("shipping-types", "ShippingTypes", "master-data", "Shipping types", "int"),
    Entity("currencies", "Currencies", "master-data", "Currencies", "str"),
    Entity("tax-groups", "VatGroups", "master-data", "Tax (VAT) groups", "str"),
    Entity("countries", "Countries", "master-data", "Countries", "str"),
    Entity("territories", "Territories", "master-data", "Territories", "int"),
    Entity("industries", "Industries", "master-data", "Industries", "int"),
    Entity("projects", "Projects", "master-data", "Projects", "str"),
    Entity("distribution-rules", "DistributionRules", "master-data", "Distribution rules (cost centers)", "str"),
    Entity("profit-centers", "ProfitCenters", "master-data", "Profit centers / dimensions", "str"),
    Entity("branches", "Branches", "master-data", "Branches", "int"),
    Entity("departments", "Departments", "master-data", "Departments", "int"),
    Entity("users", "Users", "admin", "SAP users (no passwords are exposed)", "int",
           default_select="InternalKey,UserCode,UserName,Superuser,Locked"),

    # ---------------- Inventory ----------------
    Entity("stock-transfers", "StockTransfers", "inventory", "Inventory transfers", "int",
           date_field="DocDate", default_select="DocEntry,DocNum,DocDate,FromWarehouse,ToWarehouse,Comments",
           is_document=True),
    Entity("stock-transfer-requests", "InventoryTransferRequests", "inventory", "Inventory transfer requests", "int",
           date_field="DocDate", default_select="DocEntry,DocNum,DocDate,FromWarehouse,ToWarehouse,Comments",
           is_document=True),
    Entity("goods-receipts", "InventoryGenEntries", "inventory", "Goods receipts (inventory general entries)", "int",
           date_field="DocDate", default_select="DocEntry,DocNum,DocDate,Comments", is_document=True),
    Entity("goods-issues", "InventoryGenExits", "inventory", "Goods issues (inventory general exits)", "int",
           date_field="DocDate", default_select="DocEntry,DocNum,DocDate,Comments", is_document=True),
    Entity("inventory-postings", "InventoryPostings", "inventory", "Inventory postings", "int", is_document=True),
    Entity("inventory-countings", "InventoryCountings", "inventory", "Inventory counting documents", "int", is_document=True),
    Entity("bin-locations", "BinLocations", "inventory", "Bin locations", "int"),
    Entity("pick-lists", "PickLists", "inventory", "Pick lists", "int"),
    Entity("alternative-items", "AlternativeItems", "inventory", "Alternative items", "str"),

    # ---------------- Production ----------------
    Entity("production-orders", "ProductionOrders", "production", "Production orders", "int",
           date_field="PostingDate"),
    Entity("bill-of-materials", "ProductTrees", "production", "Bills of materials", "str",
           search_fields=("TreeCode",)),

    # ---------------- Finance ----------------
    Entity("journal-entries", "JournalEntries", "finance", "Journal entries", "int",
           date_field="ReferenceDate",
           default_select="JdtNum,ReferenceDate,DueDate,TaxDate,Memo,Reference,TransactionCode"),
    Entity("incoming-payments", "IncomingPayments", "finance", "Incoming payments", "int",
           date_field="DocDate",
           default_select="DocEntry,DocNum,DocType,DocDate,CardCode,CardName,DocCurrency,CashSum,TransferSum,Remarks",
           search_fields=BP_SEARCH),
    Entity("outgoing-payments", "VendorPayments", "finance", "Outgoing payments", "int",
           date_field="DocDate",
           default_select="DocEntry,DocNum,DocType,DocDate,CardCode,CardName,DocCurrency,CashSum,TransferSum,Remarks",
           search_fields=BP_SEARCH),
    Entity("chart-of-accounts", "ChartOfAccounts", "finance", "G/L accounts", "str",
           default_select="Code,Name,Balance", search_fields=("Code", "Name")),
    Entity("deposits", "Deposits", "finance", "Deposits", "int", date_field="DepositDate"),
    Entity("checks", "ChecksforPayment", "finance", "Checks for payment", "int"),
    Entity("credit-cards", "CreditCards", "finance", "Credit card definitions", "int"),
    Entity("bank-pages", "BankPages", "finance", "Bank statement lines", "int"),
    Entity("budgets", "Budgets", "finance", "Budgets", "int"),

    # ---------------- CRM / service ----------------
    Entity("activities", "Activities", "crm", "CRM activities", "int", date_field="ActivityDate"),
    Entity("sales-opportunities", "SalesOpportunities", "crm", "Sales opportunities", "int",
           date_field="StartDate", search_fields=("CardCode", "CardName")),
    Entity("service-calls", "ServiceCalls", "crm", "Service calls", "int",
           date_field="CreationDate", search_fields=BP_SEARCH),
    Entity("service-contracts", "ServiceContracts", "crm", "Service contracts", "int", search_fields=BP_SEARCH),
    Entity("equipment-cards", "CustomerEquipmentCards", "crm", "Customer equipment cards", "int"),
    Entity("campaigns", "Campaigns", "crm", "Marketing campaigns", "int"),

    # ---------------- Metadata (custom fields, tables) ----------------
    Entity("user-fields", "UserFieldsMD", "metadata", "User-defined field definitions", "str"),
    Entity("user-tables", "UserTablesMD", "metadata", "User-defined tables", "str"),
    Entity("user-objects", "UserObjectsMD", "metadata", "User-defined objects", "str"),
]

CATALOG: dict[str, Entity] = {e.slug: e for e in _ENTITIES}

assert len(CATALOG) == len(_ENTITIES), "duplicate slug in catalog"


def get_entity(slug: str) -> Entity | None:
    return CATALOG.get(slug)


def groups() -> list[str]:
    return sorted({e.group for e in _ENTITIES})
