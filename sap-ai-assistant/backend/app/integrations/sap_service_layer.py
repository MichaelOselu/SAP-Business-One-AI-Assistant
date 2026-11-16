import asyncio
import httpx

from app.core.config import settings


class SAPServiceLayerError(Exception):
    """Raised for any Service Layer failure.

    status_code is the HTTP status SAP returned (None for network errors),
    so the API layer can map 400/404 to client errors and the rest to 502.
    """

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _sap_error_text(response: httpx.Response) -> str:
    """Unwrap SAP's JSON error body into readable text."""
    try:
        err = response.json().get("error", {})
        msg = err.get("message", {})
        text = msg.get("value") if isinstance(msg, dict) else msg
        code = err.get("code")
        if text:
            return f"SAP error {code}: {text}" if code else f"SAP error: {text}"
    except Exception:
        pass
    return f"SAP returned HTTP {response.status_code}. {response.text[:300]}"


class SAPServiceLayerClient:

    def __init__(self):
        self.client = httpx.AsyncClient(
            base_url=settings.SAP_BASE_URL.rstrip("/") + "/",
            verify=settings.SAP_VERIFY_SSL,
            timeout=settings.SAP_TIMEOUT
        )

        self.logged_in = False
        self.login_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Session
    # ------------------------------------------------------------------
    async def login(self):
        async with self.login_lock:

            if self.logged_in:
                return

            if not all([
                settings.SAP_COMPANY_DB,
                settings.SAP_USERNAME,
                settings.SAP_PASSWORD
            ]):
                raise SAPServiceLayerError(
                    "SAP connection settings are incomplete. "
                    "Check your backend .env file."
                )

            payload = {
                "CompanyDB": settings.SAP_COMPANY_DB,
                "UserName": settings.SAP_USERNAME,
                "Password": settings.SAP_PASSWORD
            }

            try:
                response = await self.client.post("Login", json=payload)

            except httpx.ConnectError as exc:
                raise SAPServiceLayerError(
                    f"Cannot reach Service Layer at {settings.SAP_BASE_URL}. "
                    "Check host, port and that the service is running."
                ) from exc

            except httpx.TimeoutException as exc:
                raise SAPServiceLayerError(
                    "Timed out connecting to Service Layer."
                ) from exc

            except httpx.RequestError as exc:
                raise SAPServiceLayerError(
                    f"Could not reach SAP Service Layer: {exc}"
                ) from exc

            if response.status_code != 200:
                self.logged_in = False
                raise SAPServiceLayerError(
                    f"SAP login failed. {_sap_error_text(response)}",
                    status_code=response.status_code
                )

            if "B1SESSION" not in self.client.cookies:
                raise SAPServiceLayerError(
                    "Login response did not establish a SAP session."
                )

            self.logged_in = True

    # ------------------------------------------------------------------
    # Low-level requests
    # ------------------------------------------------------------------
    async def _send(
        self,
        method: str,
        endpoint: str,
        *,
        params: dict | None = None,
        json: dict | None = None,
        max_page_size: int | None = None
    ) -> httpx.Response:
        """Send a request, re-logging in once if the session expired."""
        await self.login()

        headers = {}
        if max_page_size:
            # Service Layer returns only 20 rows per request by default,
            # whatever $top says, unless this preference is sent.
            headers["Prefer"] = f"odata.maxpagesize={max_page_size}"

        response = None

        for attempt in range(2):
            try:
                response = await self.client.request(
                    method,
                    endpoint,
                    params=params,
                    json=json,
                    headers=headers
                )
            except httpx.TimeoutException as exc:
                raise SAPServiceLayerError(
                    "SAP request timed out."
                ) from exc
            except httpx.RequestError as exc:
                raise SAPServiceLayerError(
                    f"SAP request communication error: {exc}"
                ) from exc

            # Session expired (default 30 minutes idle): log in again, retry once
            if response.status_code == 401 and attempt == 0:
                self.logged_in = False
                self.client.cookies.clear()
                await self.login()
                continue

            break

        if response.status_code >= 400:
            raise SAPServiceLayerError(
                _sap_error_text(response),
                status_code=response.status_code
            )

        return response

    async def get(self, endpoint: str, params: dict | None = None):
        """GET one page. $top is honoured up to settings.SAP_MAX_PAGE_SIZE."""
        top = (params or {}).get("$top")

        try:
            page_size = int(top) if top else 20
        except (TypeError, ValueError):
            page_size = 20

        page_size = max(20, min(page_size, settings.SAP_MAX_PAGE_SIZE))

        response = await self._send(
            "GET",
            endpoint,
            params=params,
            max_page_size=page_size
        )

        return response.json() if response.content else {}

    async def get_all(
        self,
        endpoint: str,
        params: dict | None = None,
        max_records: int | None = None
    ) -> list[dict]:
        """GET every row by following odata.nextLink.

        Stops at max_records (default settings.SAP_MAX_RECORDS) so a
        careless question cannot pull a million rows into memory.
        """
        limit = max_records or settings.SAP_MAX_RECORDS
        params = dict(params or {})
        params.pop("$top", None)
        params.pop("$skip", None)

        rows: list[dict] = []
        data = await self._get_page(endpoint, params)

        while True:
            rows.extend(data.get("value", []))

            if len(rows) >= limit:
                return rows[:limit]

            next_link = data.get("odata.nextLink") or data.get("@odata.nextLink")

            if not next_link:
                return rows

            data = await self._get_page(next_link, None)

    async def _get_page(self, endpoint: str, params: dict | None):
        response = await self._send(
            "GET",
            endpoint,
            params=params,
            max_page_size=settings.SAP_MAX_PAGE_SIZE
        )
        return response.json() if response.content else {}

    async def count(
        self,
        entity: str,
        filter: str | None = None
    ) -> int:
        """Number of rows matching a filter, using Entity/$count."""
        params = {"$filter": filter} if filter else None
        response = await self._send("GET", f"{entity}/$count", params=params)

        try:
            return int(response.text.strip())
        except ValueError as exc:
            raise SAPServiceLayerError(
                f"Unexpected $count response: {response.text[:100]}"
            ) from exc

    async def post(self, endpoint: str, payload: dict | None = None):
        """POST (actions and, later, document creation). Not used for reads."""
        response = await self._send("POST", endpoint, json=payload or {})
        return response.json() if response.content else {}

    async def get_company_info(self):
        return await self.post("CompanyService_GetCompanyInfo", {})


    # ------------------------------------------------------------------
    # Business-object helpers
    # ------------------------------------------------------------------
    async def get_items(self, top: int = 10):
        return await self.get(
            "Items",
            params={
                "$select": "ItemCode,ItemName",
                "$top": top
            }
        )

     
    async def get_sales_quotations(
        self,
        top: int = 10,
        skip: int = 0,
        customer_code: str | None = None,
        status: str = "all"
    ):
        params = {
            "$select": (
                "DocEntry,DocNum,DocDate,DocDueDate,"
                "CardCode,CardName,DocTotal,DocCurrency,"
                "DocumentStatus,Cancelled"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if customer_code:
            safe_customer_code = customer_code.replace("'", "''")
            filters.append(
                f"CardCode eq '{safe_customer_code}'"
            )

        if status == "open":
            filters.append(
                "DocumentStatus eq 'bost_Open'"
            )
        elif status == "closed":
            filters.append(
                "DocumentStatus eq 'bost_Close'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "Quotations",
            params=params
        )
     

     
    async def get_deliveries(
        self,
        top: int = 10,
        skip: int = 0,
        customer_code: str | None = None,
        status: str = "all"
    ):
        params = {
            "$select": (
                "DocEntry,DocNum,DocDate,DocDueDate,"
                "CardCode,CardName,DocTotal,DocCurrency,"
                "DocumentStatus,Cancelled"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if customer_code:
            safe_customer_code = customer_code.replace("'", "''")
            filters.append(
                f"CardCode eq '{safe_customer_code}'"
            )

        if status == "open":
            filters.append(
                "DocumentStatus eq 'bost_Open'"
            )
        elif status == "closed":
            filters.append(
                "DocumentStatus eq 'bost_Close'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "DeliveryNotes",
            params=params
        )

        

     
   
        params = {
            "$select": (
                "DocEntry,DocNum,DocDate,DocDueDate,"
                "CardCode,CardName,DocTotal,DocCurrency,"
                "PaidToDate,DocStatus,DocumentStatus,Cancelled"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if customer_code:
            safe_customer_code = customer_code.replace("'", "''")
            filters.append(
                f"CardCode eq '{safe_customer_code}'"
            )

        if status == "open":
            filters.append(
                "DocumentStatus eq 'bost_Open'"
            )
        elif status == "closed":
            filters.append(
                "DocumentStatus eq 'bost_Close'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "Invoices",
            params=params
        )
        
   
    async def get_deliveries_with_lines(
        self,
        top: int = 100,
        skip: int = 0,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        params = {
            "$select": (
                "DocEntry,DocNum,DocDate,DocDueDate,"
                "CardCode,CardName,DocTotal,DocCurrency,"
                "DocumentStatus,Cancelled,DocumentLines"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if start_date:
            filters.append(
                f"DocDate ge '{start_date}'"
            )

        if end_date:
            filters.append(
                f"DocDate le '{end_date}'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "DeliveryNotes",
            params=params
        )



    async def get_sales_orders(
        self,
        top: int = 10,
        skip: int = 0,
        customer_code: str | None = None,
        status: str = "all"
    ):
        params = {
            "$select": (
                "DocEntry,DocNum,DocDate,DocDueDate,"
                "CardCode,CardName,DocTotal,DocCurrency,"
                "DocumentStatus,Cancelled"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if customer_code:
            safe_customer_code = customer_code.replace("'", "''")
            filters.append(
                f"CardCode eq '{safe_customer_code}'"
            )

        if status == "open":
            filters.append(
                "DocumentStatus eq 'bost_Open'"
            )
        elif status == "closed":
            filters.append(
                "DocumentStatus eq 'bost_Close'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "Orders",
            params=params
        )

    async def get_sales_orders_with_lines(
        self,
        top: int = 100,
        skip: int = 0,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        params = {
            "$select": (
                "DocEntry,DocNum,DocDate,DocDueDate,"
                "CardCode,CardName,DocTotal,DocCurrency,"
                "DocumentStatus,Cancelled,DocumentLines"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if start_date:
            filters.append(
                f"DocDate ge '{start_date}'"
            )

        if end_date:
            filters.append(
                f"DocDate le '{end_date}'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "Orders",
            params=params
        )

    
   

    async def get_inventory(
        self,
        top: int = 10,
        item_code: str | None = None,
        skip: int = 0,
        search: str | None = None
    ):
        params = {
            "$select": (
                "ItemCode,ItemName,"
                "ItemWarehouseInfoCollection"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if item_code:
            safe_item_code = item_code.replace("'", "''")
            filters.append(
                f"ItemCode eq '{safe_item_code}'"
            )

        if search:
            safe_search = search.replace("'", "''")
            filters.append(
                f"(contains(ItemCode,'{safe_search}') "
                f"or contains(ItemName,'{safe_search}'))"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "Items",
            params=params
        )

    async def get_sales_invoices(
        self,
        top: int = 10,
        skip: int = 0,
        customer_code: str | None = None,
        status: str = "all",
        start_date: str | None = None,
        end_date: str | None = None
    ):
        params = {
            "$select": (
                "DocEntry,DocNum,DocDate,DocDueDate,"
                "CardCode,CardName,DocTotal,DocCurrency,"
                "PaidToDate,DocumentStatus,Cancelled,"
                "SalesPersonCode"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if customer_code:
            safe_customer_code = customer_code.replace("'", "''")
            filters.append(
                f"CardCode eq '{safe_customer_code}'"
            )

        if status == "open":
            filters.append(
                "DocumentStatus eq 'bost_Open'"
            )
        elif status == "closed":
            filters.append(
                "DocumentStatus eq 'bost_Close'"
            )

        if start_date:
            filters.append(
                f"DocDate ge '{start_date}'"
            )

        if end_date:
            filters.append(
                f"DocDate le '{end_date}'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "Invoices",
            params=params
        ) 
    
    async def get_sales_employees(
        self,
        top: int = 100,
        skip: int = 0
    ):
        params = {
            "$select": (
                "SalesEmployeeCode,SalesEmployeeName"
            ),
            "$top": top,
            "$skip": skip
        }

        return await self.get(
            "SalesPersons",
            params=params
        )
    
    async def get_customers_with_groups(
        self,
        top: int = 100,
        skip: int = 0
    ):
        params = {
            "$select": (
                "CardCode,CardName,CardType,GroupCode"
            ),
            "$filter": "CardType eq 'cCustomer'",
            "$top": top,
            "$skip": skip
        }

        return await self.get(
            "BusinessPartners",
            params=params
        )
    
    async def get_customer_groups(
        self,
        top: int = 100,
        skip: int = 0
    ):
        params = {
            "$select": "Code,Name,Type",
            "$top": top,
            "$skip": skip
        }

        return await self.get(
            "BusinessPartnerGroups",
            params=params
        )



    
    async def _get_purchase_documents(
        self,
        endpoint: str,
        top: int = 10,
        skip: int = 0,
        supplier_code: str | None = None,
        status: str = "all",
        start_date: str | None = None,
        end_date: str | None = None,
        select_fields: str = (
            "DocEntry,DocNum,DocDate,DocDueDate,"
            "CardCode,CardName,DocTotal,DocCurrency,"
            "DocumentStatus,Cancelled"
        )
    ):
        params = {
            "$select": select_fields,
            "$top": top,
            "$skip": skip
        }

        filters = []

        if supplier_code:
            safe_supplier_code = supplier_code.replace("'", "''")
            filters.append(
                f"CardCode eq '{safe_supplier_code}'"
            )

        if status == "open":
            filters.append(
                "DocumentStatus eq 'bost_Open'"
            )
        elif status == "closed":
            filters.append(
                "DocumentStatus eq 'bost_Close'"
            )

        if start_date:
            filters.append(
                f"DocDate ge '{start_date}'"
            )

        if end_date:
            filters.append(
                f"DocDate le '{end_date}'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            endpoint,
            params=params
        )

    # ==========================================
    # PROCUREMENT DOCUMENTS
    # ==========================================


    async def get_purchase_requests(
        self,
        top: int = 10,
        skip: int = 0,
        supplier_code: str | None = None,
        status: str = "all",
        start_date: str | None = None,
        end_date: str | None = None
    ):
        params = {
            "$select": (
                "DocEntry,DocNum,DocDate,DocDueDate"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if start_date:
            filters.append(f"DocDate ge '{start_date}'")

        if end_date:
            filters.append(f"DocDate le '{end_date}'")

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get("PurchaseRequests", params=params)

    async def get_purchase_quotations(
        self,
        top: int = 10,
        skip: int = 0,
        supplier_code: str | None = None,
        status: str = "all",
        start_date: str | None = None,
        end_date: str | None = None
    ):
        return await self._get_purchase_documents(
            endpoint="PurchaseQuotations",
            top=top,
            skip=skip,
            supplier_code=supplier_code,
            status=status,
            start_date=start_date,
            end_date=end_date
        )

    async def get_purchase_orders(
        self,
        top: int = 10,
        skip: int = 0,
        supplier_code: str | None = None,
        status: str = "all",
        start_date: str | None = None,
        end_date: str | None = None
    ):
        return await self._get_purchase_documents(
            endpoint="PurchaseOrders",
            top=top,
            skip=skip,
            supplier_code=supplier_code,
            status=status,
            start_date=start_date,
            end_date=end_date
        )

    async def get_goods_receipts(
        self,
        top: int = 10,
        skip: int = 0,
        supplier_code: str | None = None,
        status: str = "all",
        start_date: str | None = None,
        end_date: str | None = None
    ):
        return await self._get_purchase_documents(
            endpoint="PurchaseDeliveryNotes",
            top=top,
            skip=skip,
            supplier_code=supplier_code,
            status=status,
            start_date=start_date,
            end_date=end_date
        )

    async def get_goods_returns(
        self,
        top: int = 10,
        skip: int = 0,
        supplier_code: str | None = None,
        status: str = "all",
        start_date: str | None = None,
        end_date: str | None = None
    ):
        return await self._get_purchase_documents(
            endpoint="PurchaseReturns",
            top=top,
            skip=skip,
            supplier_code=supplier_code,
            status=status,
            start_date=start_date,
            end_date=end_date
        )

    async def get_purchase_invoices(
        self,
        top: int = 10,
        skip: int = 0,
        supplier_code: str | None = None,
        status: str = "all",
        start_date: str | None = None,
        end_date: str | None = None
    ):
        return await self._get_purchase_documents(
            endpoint="PurchaseInvoices",
            top=top,
            skip=skip,
            supplier_code=supplier_code,
            status=status,
            start_date=start_date,
            end_date=end_date,
            select_fields=(
                "DocEntry,DocNum,DocDate,DocDueDate,"
                "CardCode,CardName,DocTotal,DocCurrency,"
                "PaidToDate,DocumentStatus,Cancelled"
            )
        )

    async def get_purchase_credit_memos(
        self,
        top: int = 10,
        skip: int = 0,
        supplier_code: str | None = None,
        status: str = "all",
        start_date: str | None = None,
        end_date: str | None = None
    ):
        return await self._get_purchase_documents(
            endpoint="PurchaseCreditNotes",
            top=top,
            skip=skip,
            supplier_code=supplier_code,
            status=status,
            start_date=start_date,
            end_date=end_date
        )

    async def get_purchase_down_payments(
        self,
        top: int = 10,
        skip: int = 0,
        supplier_code: str | None = None,
        status: str = "all",
        start_date: str | None = None,
        end_date: str | None = None
    ):
        return await self._get_purchase_documents(
            endpoint="PurchaseDownPayments",
            top=top,
            skip=skip,
            supplier_code=supplier_code,
            status=status,
            start_date=start_date,
            end_date=end_date,
            select_fields=(
                "DocEntry,DocNum,DocDate,DocDueDate,"
                "CardCode,CardName,DocTotal,DocCurrency,"
                "PaidToDate,DocumentStatus,Cancelled"
            )
        )

        # ==========================================
    # PROCUREMENT ANALYSIS - DOCUMENTS WITH LINES
    # ==========================================

    async def _get_purchase_documents_with_lines(
        self,
        endpoint: str,
        top: int = 100,
        skip: int = 0,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        params = {
            "$select": (
                "DocEntry,DocNum,DocDate,DocDueDate,"
                "CardCode,CardName,DocTotal,DocCurrency,"
                "DocumentStatus,Cancelled,DocumentLines"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if start_date:
            filters.append(f"DocDate ge '{start_date}'")

        if end_date:
            filters.append(f"DocDate le '{end_date}'")

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(endpoint, params=params)


    async def get_purchase_orders_with_lines(
        self,
        top: int = 100,
        skip: int = 0,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        return await self._get_purchase_documents_with_lines(
            endpoint="PurchaseOrders",
            top=top,
            skip=skip,
            start_date=start_date,
            end_date=end_date
        )


    async def get_purchase_quotations_with_lines(
        self,
        top: int = 100,
        skip: int = 0,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        return await self._get_purchase_documents_with_lines(
            endpoint="PurchaseQuotations",
            top=top,
            skip=skip,
            start_date=start_date,
            end_date=end_date
        )


    async def get_purchase_invoices_with_lines(
        self,
        top: int = 100,
        skip: int = 0,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        return await self._get_purchase_documents_with_lines(
            endpoint="PurchaseInvoices",
            top=top,
            skip=skip,
            start_date=start_date,
            end_date=end_date
        )


    async def get_goods_receipts_with_lines(
        self,
        top: int = 100,
        skip: int = 0,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        return await self._get_purchase_documents_with_lines(
            endpoint="PurchaseDeliveryNotes",
            top=top,
            skip=skip,
            start_date=start_date,
            end_date=end_date
        )


    async def get_goods_returns_with_lines(
        self,
        top: int = 100,
        skip: int = 0,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        return await self._get_purchase_documents_with_lines(
            endpoint="PurchaseReturns",
            top=top,
            skip=skip,
            start_date=start_date,
            end_date=end_date
        ) 

        # ==========================================
    # FINANCE DOCUMENTS
    # ==========================================

    async def get_journal_entries(
        self,
        top: int = 10,
        skip: int = 0,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        params = {
            "$select": (
                "JdtNum,ReferenceDate,DueDate,TaxDate,"
                "Memo,Reference,TransactionCode,"
                "JournalEntryLines"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if start_date:
            filters.append(
                f"ReferenceDate ge '{start_date}'"
            )

        if end_date:
            filters.append(
                f"ReferenceDate le '{end_date}'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "JournalEntries",
            params=params
        )


        

    async def get_incoming_payments(
        self,
        top: int = 10,
        skip: int = 0,
        customer_code: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        params = {
            "$select": (
                "DocEntry,DocNum,DocType,DocDate,"
                "CardCode,CardName,DocCurrency,"
                "CashSum,TransferSum,Remarks"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if customer_code:
            safe_customer_code = customer_code.replace("'", "''")
            filters.append(
                f"CardCode eq '{safe_customer_code}'"
            )

        if start_date:
            filters.append(
                f"DocDate ge '{start_date}'"
            )

        if end_date:
            filters.append(
                f"DocDate le '{end_date}'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "IncomingPayments",
            params=params
        )





    async def get_outgoing_payments(
        self,
        top: int = 10,
        skip: int = 0,
        supplier_code: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        params = {
            "$select": (
                "DocEntry,DocNum,DocType,DocDate,"
                "CardCode,CardName,DocCurrency,"
                "CashSum,TransferSum,Remarks"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if supplier_code:
            safe_supplier_code = supplier_code.replace("'", "''")
            filters.append(
                f"CardCode eq '{safe_supplier_code}'"
            )

        if start_date:
            filters.append(
                f"DocDate ge '{start_date}'"
            )

        if end_date:
            filters.append(
                f"DocDate le '{end_date}'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "VendorPayments",
            params=params
        )



    async def get_chart_of_accounts(
        self,
        top: int = 10,
        skip: int = 0,
        account_code: str | None = None
    ):
        params = {
            "$select": "Code,Name,Balance",
            "$top": top,
            "$skip": skip
        }

        if account_code:
            safe_account_code = account_code.replace("'", "''")
            params["$filter"] = (
                f"Code eq '{safe_account_code}'"
            )

        return await self.get(
            "ChartOfAccounts",
            params=params
        )


    async def get_account_balance(
        self,
        account_code: str
    ):
        safe_account_code = account_code.replace("'", "''")

        params = {
            "$select": "Code,Name,Balance",
            "$filter": f"Code eq '{safe_account_code}'"
        }

        return await self.get(
            "ChartOfAccounts",
            params=params
        )


    async def get_internal_reconciliations(
        self,
        top: int = 10,
        skip: int = 0,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        params = {
            "$select": "ReconDate,CardOrAccount",
            "$top": top,
            "$skip": skip
        }

        filters = []

        if start_date:
            filters.append(
                f"ReconDate ge '{start_date}'"
            )

        if end_date:
            filters.append(
                f"ReconDate le '{end_date}'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "InternalReconciliations",
            params=params
        )
     
 

    
    async def get_items_with_groups(
        self,
        top: int = 100,
        skip: int = 0
    ):
        params = {
            "$select": (
                "ItemCode,ItemName,ItemsGroupCode"
            ),
            "$top": top,
            "$skip": skip
        }

        return await self.get(
            "Items",
            params=params
        )

        
    async def get_item_groups(
        self,
        top: int = 100,
        skip: int = 0
    ):
        params = {
            "$select": "Number,GroupName",
            "$top": top,
            "$skip": skip
        }

        return await self.get(
            "ItemGroups",
            params=params
        )
        
    async def get_warehouses(
        self,
        top: int = 100,
        skip: int = 0
    ):
        params = {
            "$select": "WarehouseCode,WarehouseName",
            "$top": top,
            "$skip": skip
        }

        return await self.get(
            "Warehouses",
            params=params
        )

    async def get_sales_invoices_with_lines(
        self,
        top: int = 100,
        skip: int = 0,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        params = {
            "$select": (
                "DocEntry,DocNum,DocDate,CardCode,"
                "CardName,DocCurrency,DocTotal,Cancelled,"
                "SalesPersonCode,DocumentLines"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if start_date:
            filters.append(
                f"DocDate ge '{start_date}'"
            )

        if end_date:
            filters.append(
                f"DocDate le '{end_date}'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "Invoices",
            params=params
        )

    async def get_sales_credit_memos_with_lines(
            self,
            top: int = 100,
            skip: int = 0,
            start_date: str | None = None,
            end_date: str | None = None
        ):
            params = {
                "$select": (
                    "DocEntry,DocNum,DocDate,CardCode,"
                    "CardName,DocCurrency,DocTotal,"
                    "Cancelled,DocumentLines"
                ),
                "$top": top,
                "$skip": skip
            }

            filters = []

            if start_date:
                filters.append(
                    f"DocDate ge '{start_date}'"
                )

            if end_date:
                filters.append(
                    f"DocDate le '{end_date}'"
                )

            if filters:
                params["$filter"] = " and ".join(filters)

            return await self.get(
                "CreditNotes",
                params=params
            )
    async def get_sales_returns_with_lines(
        self,
        top: int = 100,
        skip: int = 0,
        start_date: str | None = None,
        end_date: str | None = None
    ):
        params = {
            "$select": (
                "DocEntry,DocNum,DocDate,DocDueDate,"
                "CardCode,CardName,DocCurrency,DocTotal,"
                "Cancelled,DocumentLines"
            ),
            "$top": top,
            "$skip": skip
        }

        filters = []

        if start_date:
            filters.append(
                f"DocDate ge '{start_date}'"
            )

        if end_date:
            filters.append(
                f"DocDate le '{end_date}'"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "Returns",
            params=params
        ) 


    async def get_business_partners(
        self,
        top: int = 10,
        partner_type: str | None = None,
        search: str | None = None
    ):
        params = {
            "$select": (
                "CardCode,CardName,CardType,"
                "Phone1,EmailAddress,Currency,Valid"
            ),
            "$top": top
        }

        filters = []

        # Filter by business partner type
        if partner_type == "customer":
            filters.append("CardType eq 'cCustomer'")

        elif partner_type == "supplier":
            filters.append("CardType eq 'cSupplier'")

        # Search by business partner code or name
        if search:
            safe_search = search.replace("'", "''")

            filters.append(
                f"(contains(CardCode,'{safe_search}') "
                f"or contains(CardName,'{safe_search}'))"
            )

        if filters:
            params["$filter"] = " and ".join(filters)

        return await self.get(
            "BusinessPartners",
            params=params
        )

    async def logout(self):
        if self.logged_in:
            try:
                await self.client.post("Logout")
            except httpx.HTTPError:
                pass

        self.logged_in = False

    async def close(self):
        await self.logout()
        await self.client.aclose()
