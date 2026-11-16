import re

from app.integrations.sap_service_layer import SAPServiceLayerError
from app.llm.base import LLMResponse, ToolCall


class FakeSAP:
    """In-memory stand-in for SAPServiceLayerClient."""

    def __init__(self, tables=None):
        self.tables = tables or {}
        self.posts = []
        self.fail_post = None
        self.get_calls = []

    async def get(self, path, params=None):
        self.get_calls.append((path, params))
        m = re.fullmatch(r"(\w+)\('?(.*?)'?\)", path)

        if m:
            entity, key = m.groups()
            row = self.tables.get(entity, {})
            if isinstance(row, dict) and key in row:
                return dict(row[key])
            if isinstance(row, dict) and key.isdigit() and int(key) in row:
                return dict(row[int(key)])
            if isinstance(row, list):
                for r in row:
                    if str(r.get("DocEntry")) == key or str(r.get("CardCode")) == key:
                        return dict(r)
            raise SAPServiceLayerError("No matching records found", status_code=404)

        rows = self.tables.get(path, [])
        rows = list(rows.values()) if isinstance(rows, dict) else rows
        top = int((params or {}).get("$top", len(rows)))
        return {"value": rows[:top]}

    async def get_all(self, entity, params=None, max_records=None):
        rows = self.tables.get(entity, [])
        return list(rows.values()) if isinstance(rows, dict) else list(rows)

    async def count(self, entity, filter=None):
        return len(await self.get_all(entity))

    async def post(self, endpoint, payload=None):
        if self.fail_post:
            raise SAPServiceLayerError(self.fail_post, status_code=400)
        self.posts.append((endpoint, payload))

        act = re.fullmatch(r"(\w+)\((\d+)\)/(Close|Cancel|SaveDraftToDocument)", endpoint)
        if act:                                    # actions reply 204 (empty) and change the document
            entity, key, name = act.groups()
            for r in self._rows(entity):
                if str(r.get("DocEntry")) == key:
                    if name == "Close":
                        r["DocumentStatus"] = "bost_Close"
                    elif name == "Cancel":
                        r["Cancelled"] = "tYES"
            return {}

        entry = 500 + len(self.posts)
        record = {"DocEntry": entry, "DocNum": 9000 + entry, "JdtNum": entry}
        if payload and payload.get("CardCode"):
            record["CardCode"] = payload["CardCode"]
        if payload and payload.get("ItemCode"):
            record["ItemCode"] = payload["ItemCode"]
        table = self.tables.setdefault(endpoint, {})
        if isinstance(table, dict):
            table[entry] = dict(record)
            if record.get("CardCode"):
                table[record["CardCode"]] = dict(record)
            if record.get("ItemCode"):
                table[record["ItemCode"]] = dict(record)
        else:
            table.append(dict(record))
        return record

    def _rows(self, entity):
        t = self.tables.get(entity, [])
        return list(t.values()) if isinstance(t, dict) else t


class FakeLLM:
    """Plays back scripted responses; each item is an LLMResponse or a callable(system, messages, tools)."""

    model = "fake-model"
    name = "fake"

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def complete(self, system, messages, tools):
        self.calls.append({"system": system, "messages": list(messages), "tools": [t.name for t in tools]})
        item = self.script.pop(0)
        return item(system, messages, tools) if callable(item) else item


def tool_call(name, **args):
    return LLMResponse(tool_calls=[ToolCall(f"call_{name}", name, args)], usage={"input_tokens": 10, "output_tokens": 5})


def say(text):
    return LLMResponse(text=text, usage={"input_tokens": 10, "output_tokens": 5})


def sample_tables():
    return {
        "BusinessPartners": {
            "S100": {"CardCode": "S100", "CardName": "Acme Aero", "CardType": "cSupplier", "Valid": "tYES", "Currency": "USD"},
            "C100": {"CardCode": "C100", "CardName": "Big Customer", "CardType": "cCustomer", "Valid": "tYES", "Currency": "USD"},
            "S900": {"CardCode": "S900", "CardName": "Dormant", "CardType": "cSupplier", "Valid": "tNO", "Currency": "USD"},
        },
        "Items": {
            "A1": {"ItemCode": "A1", "ItemName": "Valve", "Valid": "tYES", "PurchaseItem": "tYES", "InventoryItem": "tYES",
                   "DefaultWarehouse": "WH1",
                   "ItemWarehouseInfoCollection": [{"WarehouseCode": "WH1", "InStock": 10, "Committed": 2}]},
            "B2": {"ItemCode": "B2", "ItemName": "Seal", "Valid": "tYES", "PurchaseItem": "tYES", "InventoryItem": "tYES",
                   "ItemWarehouseInfoCollection": []},
            "X9": {"ItemCode": "X9", "ItemName": "Retired", "Valid": "tNO", "PurchaseItem": "tYES", "InventoryItem": "tYES"},
        },
        "Warehouses": {
            "WH1": {"WarehouseCode": "WH1", "WarehouseName": "Main", "Inactive": "tNO"},
            "WH2": {"WarehouseCode": "WH2", "WarehouseName": "Secondary", "Inactive": "tNO"},
            "WH9": {"WarehouseCode": "WH9", "WarehouseName": "Closed", "Inactive": "tYES"},
        },
        "ChartOfAccounts": {
            "_SYS00000000001": {"Code": "_SYS00000000001", "Name": "Cash", "ActiveAccount": "tYES"},
            "1000": {"Code": "1000", "Name": "Bank", "ActiveAccount": "tYES"},
            "4000": {"Code": "4000", "Name": "Sales", "ActiveAccount": "tYES"},
            "6000": {"Code": "6000", "Name": "Consulting expense", "ActiveAccount": "tYES"},
            "9999": {"Code": "9999", "Name": "Closed account", "ActiveAccount": "tNO"},
        },
        "Orders": [
            {"DocEntry": 10, "DocNum": 110, "CardCode": "C100", "DocumentStatus": "bost_Open", "Cancelled": "tNO",
             "DocumentLines": [
                 {"LineNum": 0, "ItemCode": "A1", "Quantity": 5, "RemainingOpenQuantity": 5, "LineStatus": "bost_Open", "WarehouseCode": "WH1"},
                 {"LineNum": 1, "ItemCode": "B2", "Quantity": 3, "RemainingOpenQuantity": 1, "LineStatus": "bost_Open"}]},
            {"DocEntry": 11, "DocNum": 111, "CardCode": "C100", "DocumentStatus": "bost_Close", "Cancelled": "tNO", "DocumentLines": []},
        ],
        "PurchaseOrders": [
            {"DocEntry": 20, "DocNum": 220, "CardCode": "S100", "DocumentStatus": "bost_Open", "Cancelled": "tNO",
             "DocumentLines": [{"LineNum": 0, "ItemCode": "A1", "Quantity": 4, "RemainingOpenQuantity": 4, "LineStatus": "bost_Open"}]},
        ],
        "PurchaseInvoices": [
            {"DocEntry": 30, "DocNum": 330, "CardCode": "S100", "DocTotal": 500.0, "PaidToDate": 100.0, "Cancelled": "tNO"},
            {"DocEntry": 31, "DocNum": 331, "CardCode": "S100", "DocTotal": 80.0, "PaidToDate": 80.0, "Cancelled": "tNO"},
        ],
        "Drafts": {
            7: {"DocEntry": 7, "DocNum": 7, "DocObjectCode": "oInvoices", "CardCode": "C100", "DocTotal": 250.0},
            8: {"DocEntry": 8, "DocNum": 8, "DocObjectCode": "oJournalEntries", "DocTotal": 1.0},
        },
        "Invoices": [{"DocEntry": i, "DocNum": 1000 + i, "DocTotal": 100.0 * i, "CardCode": "C100",
                      "PaidToDate": 0.0, "Cancelled": "tNO", "DocumentStatus": "bost_Open"} for i in range(1, 13)],
    }
