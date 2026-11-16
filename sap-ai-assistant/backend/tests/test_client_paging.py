"""Regression tests for the 20-rows-per-request Service Layer cap."""
import asyncio

from app.core.config import settings
from app.integrations.sap_service_layer import SAPServiceLayerClient


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload
        self.content = b"x"
        self.text = str(payload)

    def json(self):
        return self._payload


class FakeSAP:
    """Behaves like Service Layer: 20 rows/page unless Prefer: odata.maxpagesize."""

    def __init__(self, total):
        self.rows = [{"DocEntry": i} for i in range(total)]
        self.calls = []

    def make_client(self):
        client = SAPServiceLayerClient.__new__(SAPServiceLayerClient)

        async def _send(method, endpoint, *, params=None, json=None, max_page_size=None):
            self.calls.append((endpoint, params, max_page_size))
            page = max_page_size or 20
            params = params or {}

            if endpoint.startswith("NEXT:"):
                start = int(endpoint.split(":")[1])
                top = None
            else:
                start = int(params.get("$skip", 0))
                top = int(params["$top"]) if "$top" in params else None

            size = min(page, top) if top else page
            chunk = self.rows[start:start + size]
            payload = {"value": chunk}

            if top is None and start + size < len(self.rows):
                payload["odata.nextLink"] = f"NEXT:{start + size}"

            return FakeResponse(payload)

        client._send = _send
        return client


def test_get_requests_the_page_size_it_asked_for():
    sap = FakeSAP(250)
    client = sap.make_client()

    result = asyncio.run(client.get("Invoices", params={"$top": 100, "$skip": 0}))

    assert len(result["value"]) == 100          # used to be 20
    assert sap.calls[0][2] == 100               # Prefer header value


def test_small_top_still_requests_at_least_20():
    sap = FakeSAP(50)
    client = sap.make_client()
    asyncio.run(client.get("Items", params={"$top": 5}))
    assert sap.calls[0][2] == 20


def test_page_size_is_capped_by_settings():
    sap = FakeSAP(1000)
    client = sap.make_client()
    asyncio.run(client.get("Items", params={"$top": 10_000}))
    assert sap.calls[0][2] == settings.SAP_MAX_PAGE_SIZE


def test_existing_skip_loop_pattern_now_reads_everything():
    """The loop used by the analysis endpoints: stop when len < page_size."""
    sap = FakeSAP(250)
    client = sap.make_client()

    async def run():
        page_size, skip, seen = 100, 0, []
        while True:
            res = await client.get("Invoices", params={"$top": page_size, "$skip": skip})
            docs = res["value"]
            seen.extend(docs)
            if len(docs) < page_size:
                break
            skip += page_size
        return seen

    assert len(asyncio.run(run())) == 250       # was 20 before the fix


def test_get_all_follows_next_link():
    sap = FakeSAP(95)
    client = sap.make_client()
    rows = asyncio.run(client.get_all("Invoices", params={"$select": "DocEntry"}))
    assert len(rows) == 95 and rows[-1]["DocEntry"] == 94


def test_get_all_respects_the_record_cap():
    sap = FakeSAP(500)
    client = sap.make_client()
    rows = asyncio.run(client.get_all("Invoices", max_records=120))
    assert len(rows) == 120
