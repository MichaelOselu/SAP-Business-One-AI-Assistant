from datetime import date
from typing import Literal

from fastapi import APIRouter, Request, HTTPException, Query

from app.integrations.sap_service_layer import (
    SAPServiceLayerError
)

router = APIRouter(prefix="/api/sap", tags=["SAP Business One"])


def get_sap_client(request: Request):
    return request.app.state.sap_client


# ==========================================
# PROCUREMENT ANALYSIS HELPERS
# ==========================================

def _purchase_float(value):
    try:
        return float(value or 0)
    except (ValueError, TypeError):
        return 0.0


def _purchase_is_cancelled(document):
    cancelled = str(
        document.get("Cancelled", "")
    ).lower()

    return cancelled in {"tyes", "yes", "y", "true"}


async def _fetch_all_purchase_documents(
    sap,
    method_name: str,
    start_date: date | None = None,
    end_date: date | None = None
):
    page_size = 100
    skip = 0
    all_documents = []

    method = getattr(sap, method_name)

    while True:
        result = await method(
            top=page_size,
            skip=skip,
            start_date=(
                start_date.isoformat() if start_date else None
            ),
            end_date=(
                end_date.isoformat() if end_date else None
            )
        )

        documents = result.get("value", [])

        all_documents.extend(
            document
            for document in documents
            if not _purchase_is_cancelled(document)
        )

        if len(documents) < page_size:
            break

        skip += page_size

    return all_documents


def _purchase_period(start_date, end_date):
    return {
        "start_date": (
            start_date.isoformat() if start_date else None
        ),
        "end_date": (
            end_date.isoformat() if end_date else None
        )
    }


def _purchase_document_summary(documents):
    total_value = sum(
        _purchase_float(document.get("DocTotal"))
        for document in documents
    )

    currencies = sorted({
        document.get("DocCurrency")
        for document in documents
        if document.get("DocCurrency")
    })

    return {
        "total_documents": len(documents),
        "total_value_lc": total_value,
        "document_currencies": currencies,
        "average_document_value_lc": (
            total_value / len(documents)
            if documents else 0
        )
    }


def _validate_purchase_dates(start_date, end_date):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be later than end date."
        )

async def _get_purchase_route(
    request: Request,
    method_name: str,
    response_key: str,
    top: int,
    skip: int,
    supplier_code: str | None,
    status: str,
    start_date: date | None,
    end_date: date | None
):
    sap = get_sap_client(request)

    try:
        method = getattr(sap, method_name)

        result = await method(
            top=top,
            skip=skip,
            supplier_code=supplier_code,
            status=status,
            start_date=(
                start_date.isoformat() if start_date else None
            ),
            end_date=(
                end_date.isoformat() if end_date else None
            )
        )

        documents = result.get("value", [])

        return {
            "count": len(documents),
            "items_retrieved": len(documents),
            "top": top,
            "skip": skip,
            "has_more": len(documents) == top,
            "next_skip": (
                skip + top if len(documents) == top else None
            ),
            "filters": {
                "supplier_code": supplier_code,
                "status": status,
                "start_date": (
                    start_date.isoformat() if start_date else None
                ),
                "end_date": (
                    end_date.isoformat() if end_date else None
                )
            },
            response_key: documents
        }

    except SAPServiceLayerError as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc)
        )


# ==========================================
# FINANCE ROUTE HELPER
# ==========================================

async def _get_finance_documents(
    request: Request,
    method_name: str,
    response_key: str,
    top: int,
    skip: int,
    start_date: date | None = None,
    end_date: date | None = None,
    **filters
):
    sap = get_sap_client(request)

    try:
        method = getattr(sap, method_name)

        result = await method(
            top=top,
            skip=skip,
            start_date=(
                start_date.isoformat() if start_date else None
            ),
            end_date=(
                end_date.isoformat() if end_date else None
            ),
            **filters
        )

        documents = result.get("value", [])

        return {
            "count": len(documents),
            "items_retrieved": len(documents),
            "top": top,
            "skip": skip,
            "has_more": len(documents) == top,
            "next_skip": (
                skip + top if len(documents) == top else None
            ),
            "period": {
                "start_date": (
                    start_date.isoformat() if start_date else None
                ),
                "end_date": (
                    end_date.isoformat() if end_date else None
                )
            },
            response_key: documents
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )

async def _get_finance_account_balance(
    request: Request,
    account_code: str
):
    sap = get_sap_client(request)

    try:
        result = await sap.get_account_balance(
            account_code=account_code
        )

        accounts = result.get("value", [])

        if not accounts:
            raise HTTPException(
                status_code=404,
                detail=f"Account '{account_code}' was not found."
            )

        account = accounts[0]

        return {
            "account_code": account.get("Code"),
            "account_name": account.get("Name"),
            "balance": account.get("Balance")
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )

@router.get("/test")
async def test_sap_connection(request: Request):

    sap = get_sap_client(request)

    try:
        result = await sap.get_items(top=1)

        return {
            "status": "connected",
            "message": "SAP Business One connection successful.",
            "sample_items_returned": len(result.get("value", []))
        }

    except SAPServiceLayerError as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc)
        )


@router.get("/items")
async def get_items(
    request: Request,
    top: int = Query(default=10, ge=1, le=100)
):

    sap = get_sap_client(request)

    try:
        result = await sap.get_items(top=top)

        return {
            "count": len(result.get("value", [])),
            "items": result.get("value", [])
        }

    except SAPServiceLayerError as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc)
        )


@router.get("/warehouses")
async def get_warehouses(
    request: Request,
    top: int = Query(default=10, ge=1, le=100)
):

    sap = get_sap_client(request)

    try:
        result = await sap.get_warehouses(top=top)

        return {
            "count": len(result.get("value", [])),
            "warehouses": result.get("value", [])
        }

    except SAPServiceLayerError as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc)
        )


@router.get("/business-partners")
async def get_business_partners(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    partner_type: Literal["customer", "supplier"] | None = Query(
        default=None,
        alias="type"
    ),
    search: str | None = Query(
        default=None,
        min_length=1,
        max_length=100
    )
):


    sap = get_sap_client(request)

    try:
        result = await sap.get_business_partners(
            top=top,
            partner_type=partner_type,
            search=search
        )

        business_partners = result.get("value", [])

        return {
            "count": len(business_partners),
            "business_partners": business_partners
        }

    except SAPServiceLayerError as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc)
        )

   

@router.get("/inventory")
async def get_inventory(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    item_code: str | None = Query(
        default=None,
        min_length=1,
        max_length=50
    ),
    search: str | None = Query(
        default=None,
        min_length=1,
        max_length=100
    ),
    warehouse_code: str | None = Query(
        default=None,
        min_length=1,
        max_length=8
    ),
    stock_status: Literal[
        "all", "available", "unavailable"
    ] = Query(default="all")
):
    sap = get_sap_client(request)

    try:
        result = await sap.get_inventory(
            top=top,
            skip=skip,
            item_code=item_code,
            search=search
        )

        items = result.get("value", [])
        inventory = []

        for item in items:
            warehouses = item.get(
                "ItemWarehouseInfoCollection", []
            )

            for warehouse in warehouses:
                whs_code = warehouse.get("WarehouseCode")

                if warehouse_code and whs_code != warehouse_code:
                    continue

                in_stock = float(warehouse.get("InStock") or 0)
                committed = float(warehouse.get("Committed") or 0)
                ordered = float(warehouse.get("Ordered") or 0)

                available = in_stock + ordered - committed

                if stock_status == "available" and available <= 0:
                    continue

                if stock_status == "unavailable" and available > 0:
                    continue

                inventory.append({
                    "ItemCode": item.get("ItemCode"),
                    "ItemName": item.get("ItemName"),
                    "WarehouseCode": whs_code,
                    "InStock": in_stock,
                    "Committed": committed,
                    "Ordered": ordered,
                    "Available": available,
                    "MinimalStock": warehouse.get("MinimalStock")
                })

        has_more = len(items) == top

        return {
            "count": len(inventory),
            "items_retrieved": len(items),
            "top": top,
            "skip": skip,
            "has_more": has_more,
            "next_skip": skip + top if has_more else None,
            "filters": {
                "item_code": item_code,
                "search": search,
                "warehouse_code": warehouse_code,
                "stock_status": stock_status
            },
            "inventory": inventory
        }

    except SAPServiceLayerError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/inventory/alerts")
async def get_inventory_alerts(
    request: Request,
    top: int = Query(default=100, ge=1, le=100),
    status: Literal["all", "zero", "below_minimum"] = Query(
        default="all"
    ),
    warehouse_code: str | None = Query(
        default=None,
        min_length=1,
        max_length=8
    )
):
    sap = get_sap_client(request)

    try:
        result = await sap.get_inventory(top=top)

        alerts = []

        for item in result.get("value", []):
            warehouses = item.get(
                "ItemWarehouseInfoCollection", []
            )

            for warehouse in warehouses:
                whs_code = warehouse.get("WarehouseCode")

                if warehouse_code and whs_code != warehouse_code:
                    continue

                in_stock = float(warehouse.get("InStock") or 0)
                committed = float(warehouse.get("Committed") or 0)
                ordered = float(warehouse.get("Ordered") or 0)
                minimum_stock = float(
                    warehouse.get("MinimalStock") or 0
                )

                available = in_stock + ordered - committed

                alert_type = None

                if in_stock <= 0:
                    alert_type = "zero_stock"

                elif minimum_stock > 0 and in_stock < minimum_stock:
                    alert_type = "below_minimum"

                if alert_type is None:
                    continue

                if status == "zero" and alert_type != "zero_stock":
                    continue

                if (
                    status == "below_minimum"
                    and alert_type != "below_minimum"
                ):
                    continue

                alerts.append({
                    "ItemCode": item.get("ItemCode"),
                    "ItemName": item.get("ItemName"),
                    "WarehouseCode": whs_code,
                    "InStock": in_stock,
                    "Committed": committed,
                    "Ordered": ordered,
                    "Available": available,
                    "MinimalStock": minimum_stock,
                    "AlertType": alert_type
                })

        return {
            "count": len(alerts),
            "alerts": alerts
        }

    except SAPServiceLayerError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    

@router.get("/inventory/valuation")
async def get_inventory_valuation(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    item_code: str | None = Query(
        default=None,
        min_length=1,
        max_length=50
    ),
    search: str | None = Query(
        default=None,
        min_length=1,
        max_length=100
    ),
    warehouse_code: str | None = Query(
        default=None,
        min_length=1,
        max_length=8
    )
):
    sap = get_sap_client(request)

    try:
        result = await sap.get_inventory(
            top=top,
            skip=skip,
            item_code=item_code,
            search=search
        )

        items = result.get("value", [])

        valuation = []
        estimated_total_value = 0.0
        valued_records = 0
        unvalued_records = 0

        for item in items:
            warehouses = item.get(
                "ItemWarehouseInfoCollection", []
            )

            for warehouse in warehouses:
                whs_code = warehouse.get("WarehouseCode")

                if warehouse_code and whs_code != warehouse_code:
                    continue

                in_stock = float(
                    warehouse.get("InStock") or 0
                )

                raw_cost = warehouse.get("StandardAveragePrice")

                if raw_cost is None:
                    unit_cost = None
                    estimated_value = None
                    unvalued_records += 1
                else:
                    unit_cost = float(raw_cost)
                    estimated_value = in_stock * unit_cost

                    estimated_total_value += estimated_value
                    valued_records += 1

                valuation.append({
                    "ItemCode": item.get("ItemCode"),
                    "ItemName": item.get("ItemName"),
                    "WarehouseCode": whs_code,
                    "InStock": in_stock,
                    "UnitCost": unit_cost,
                    "EstimatedValue": estimated_value
                })

        has_more = len(items) == top

        return {
            "count": len(valuation),
            "items_retrieved": len(items),
            "top": top,
            "skip": skip,
            "has_more": has_more,
            "next_skip": skip + top if has_more else None,
            "summary": {
                "valued_records": valued_records,
                "unvalued_records": unvalued_records,
                "estimated_total_value": round(
                    estimated_total_value, 2
                )
            },
            "valuation_method": (
                "InStock multiplied by StandardAveragePrice"
            ),
            "valuation_note": (
                "This is an estimated value based on warehouse "
                "average cost. It is not the official SAP "
                "Inventory Valuation report."
            ),
            "valuation": valuation
        }

    except SAPServiceLayerError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/sales/orders")
async def get_sales_orders(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    customer_code: str | None = Query(
        default=None,
        min_length=1,
        max_length=50
    ),
    status: Literal[
        "all", "open", "closed"
    ] = Query(default="all")
):
    sap = get_sap_client(request)

    try:
        result = await sap.get_sales_orders(
            top=top,
            skip=skip,
            customer_code=customer_code,
            status=status
        )

        orders = result.get("value", [])

        return {
            "count": len(orders),
            "items_retrieved": len(orders),
            "top": top,
            "skip": skip,
            "has_more": len(orders) == top,
            "next_skip": (
                skip + top if len(orders) == top else None
            ),
            "orders": orders
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )


@router.get("/sales/quotations")
async def get_sales_quotations(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    customer_code: str | None = Query(
        default=None,
        min_length=1,
        max_length=50
    ),
    status: Literal[
        "all", "open", "closed"
    ] = Query(default="all")
):
    sap = get_sap_client(request)

    try:
        result = await sap.get_sales_quotations(
            top=top,
            skip=skip,
            customer_code=customer_code,
            status=status
        )

        quotations = result.get("value", [])

        return {
            "count": len(quotations),
            "items_retrieved": len(quotations),
            "top": top,
            "skip": skip,
            "has_more": len(quotations) == top,
            "next_skip": (
                skip + top if len(quotations) == top else None
            ),
            "quotations": quotations
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )


@router.get("/sales/deliveries")
async def get_deliveries(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    customer_code: str | None = Query(
        default=None,
        min_length=1,
        max_length=50
    ),
    status: Literal[
        "all", "open", "closed"
    ] = Query(default="all")
):
    sap = get_sap_client(request)

    try:
        result = await sap.get_deliveries(
            top=top,
            skip=skip,
            customer_code=customer_code,
            status=status
        )

        deliveries = result.get("value", [])

        return {
            "count": len(deliveries),
            "items_retrieved": len(deliveries),
            "top": top,
            "skip": skip,
            "has_more": len(deliveries) == top,
            "next_skip": (
                skip + top if len(deliveries) == top else None
            ),
            "deliveries": deliveries
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )

@router.get("/sales/invoices")
async def get_sales_invoices(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    customer_code: str | None = Query(
        default=None,
        min_length=1,
        max_length=50
    ),
    status: Literal[
        "all", "open", "closed"
    ] = Query(default="all")
):
    sap = get_sap_client(request)

    try:
        result = await sap.get_sales_invoices(
            top=top,
            skip=skip,
            customer_code=customer_code,
            status=status
        )

        invoices = result.get("value", [])

        return {
            "count": len(invoices),
            "items_retrieved": len(invoices),
            "top": top,
            "skip": skip,
            "has_more": len(invoices) == top,
            "next_skip": (
                skip + top if len(invoices) == top else None
            ),
            "invoices": invoices
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )
@router.get("/sales/analysis/by-customer")
async def get_sales_analysis_by_customer(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be later than end date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100
        skip = 0
        customer_summary = {}

        total_invoiced = 0.0
        total_paid = 0.0
        total_outstanding = 0.0
        total_invoices = 0

        while True:
            result = await sap.get_sales_invoices(
                top=page_size,
                skip=skip,
                start_date=(
                    start_date.isoformat() if start_date else None
                ),
                end_date=(
                    end_date.isoformat() if end_date else None
                )
            )

            invoices = result.get("value", [])

            for invoice in invoices:
                cancelled = str(
                    invoice.get("Cancelled", "")
                ).lower()

                if cancelled in {"tyes", "yes", "y", "true"}:
                    continue

                card_code = invoice.get("CardCode")
                card_name = invoice.get("CardName")

                if not card_code:
                    continue

                invoice_total = float(
                    invoice.get("DocTotal") or 0
                )

                amount_paid = float(
                    invoice.get("PaidToDate") or 0
                )

                outstanding = invoice_total - amount_paid

                if card_code not in customer_summary:
                    customer_summary[card_code] = {
                        "customer_code": card_code,
                        "customer_name": card_name,
                        "invoice_count": 0,
                        "total_invoiced_lc": 0.0,
                        "total_paid_lc": 0.0,
                        "total_outstanding_lc": 0.0,
                        "document_currencies": set()
                    }

                customer = customer_summary[card_code]

                customer["invoice_count"] += 1
                customer["total_invoiced_lc"] += invoice_total
                customer["total_paid_lc"] += amount_paid
                customer["total_outstanding_lc"] += outstanding

                currency = invoice.get("DocCurrency")

                if currency:
                    customer["document_currencies"].add(currency)

                total_invoices += 1
                total_invoiced += invoice_total
                total_paid += amount_paid
                total_outstanding += outstanding

            if len(invoices) < page_size:
                break

            skip += page_size

        customers = []

        for customer in customer_summary.values():
            customer["average_invoice_value_lc"] = (
                customer["total_invoiced_lc"]
                / customer["invoice_count"]
                if customer["invoice_count"] > 0
                else 0
            )

            customer["document_currencies"] = sorted(
                customer["document_currencies"]
            )

            customers.append(customer)

        customers.sort(
            key=lambda x: x["total_invoiced_lc"],
            reverse=True
        )

        return {
            "period": {
                "start_date": (
                    start_date.isoformat() if start_date else None
                ),
                "end_date": (
                    end_date.isoformat() if end_date else None
                )
            },
            "summary": {
                "total_customers": len(customers),
                "total_invoices": total_invoices,
                "total_invoiced_lc": total_invoiced,
                "total_paid_lc": total_paid,
                "total_outstanding_lc": total_outstanding
            },
            "customers": customers
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )

@router.get("/sales/analysis/by-item")
async def get_sales_analysis_by_item(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be later than end date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100
        skip = 0
        item_summary = {}

        total_quantity = 0.0
        total_sales = 0.0
        total_invoices = 0

        processed_invoice_entries = set()

        while True:
            result = await sap.get_sales_invoices_with_lines(
                top=page_size,
                skip=skip,
                start_date=(
                    start_date.isoformat() if start_date else None
                ),
                end_date=(
                    end_date.isoformat() if end_date else None
                )
            )

            invoices = result.get("value", [])

            for invoice in invoices:
                cancelled = str(
                    invoice.get("Cancelled", "")
                ).lower()

                if cancelled in {"tyes", "yes", "y", "true"}:
                    continue

                doc_entry = invoice.get("DocEntry")

                document_lines = invoice.get(
                    "DocumentLines", []
                )

                if not document_lines:
                    continue

                for line in document_lines:
                    item_code = line.get("ItemCode")
                    item_name = line.get("ItemDescription")

                    if not item_code:
                        continue

                    quantity = float(
                        line.get("Quantity") or 0
                    )

                    line_total = float(
                        line.get("LineTotal") or 0
                    )

                    if item_code not in item_summary:
                        item_summary[item_code] = {
                            "item_code": item_code,
                            "item_name": item_name,
                            "invoice_count": 0,
                            "total_quantity_sold": 0.0,
                            "total_sales_lc": 0.0,
                            "document_currencies": set(),
                            "invoice_entries": set()
                        }

                    item = item_summary[item_code]

                    item["total_quantity_sold"] += quantity
                    item["total_sales_lc"] += line_total

                    if doc_entry not in item["invoice_entries"]:
                        item["invoice_entries"].add(doc_entry)
                        item["invoice_count"] += 1

                    currency = invoice.get("DocCurrency")

                    if currency:
                        item["document_currencies"].add(currency)

                    total_quantity += quantity
                    total_sales += line_total

                if doc_entry not in processed_invoice_entries:
                    processed_invoice_entries.add(doc_entry)
                    total_invoices += 1

            if len(invoices) < page_size:
                break

            skip += page_size

        items = []

        for item in item_summary.values():

            item["average_sales_per_invoice_lc"] = (
                item["total_sales_lc"]
                / item["invoice_count"]
                if item["invoice_count"] > 0
                else 0
            )

            item["document_currencies"] = sorted(
                item["document_currencies"]
            )

            item.pop("invoice_entries")

            items.append(item)

        items.sort(
            key=lambda x: x["total_sales_lc"],
            reverse=True
        )

        return {
            "period": {
                "start_date": (
                    start_date.isoformat() if start_date else None
                ),
                "end_date": (
                    end_date.isoformat() if end_date else None
                )
            },
            "summary": {
                "total_items": len(items),
                "total_invoices": total_invoices,
                "total_quantity_sold": total_quantity,
                "total_sales_lc": total_sales
            },
            "items": items
        }

    except SAPServiceLayerError as e:
        print("SAP SALES BY ITEM ERROR:", repr(e))
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )

@router.get("/sales/analysis/trends-by-date")
async def get_sales_trends_by_date(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be later than end date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100
        skip = 0
        daily_summary = {}

        total_invoiced = 0.0
        total_paid = 0.0
        total_outstanding = 0.0
        total_invoices = 0

        while True:
            result = await sap.get_sales_invoices(
                top=page_size,
                skip=skip,
                start_date=(
                    start_date.isoformat() if start_date else None
                ),
                end_date=(
                    end_date.isoformat() if end_date else None
                )
            )

            invoices = result.get("value", [])

            for invoice in invoices:
                cancelled = str(
                    invoice.get("Cancelled", "")
                ).lower()

                if cancelled in {"tyes", "yes", "y", "true"}:
                    continue

                doc_date = invoice.get("DocDate")

                if not doc_date:
                    continue

                sales_date = str(doc_date)[:10]

                invoice_total = float(
                    invoice.get("DocTotal") or 0
                )

                amount_paid = float(
                    invoice.get("PaidToDate") or 0
                )

                outstanding = invoice_total - amount_paid

                if sales_date not in daily_summary:
                    daily_summary[sales_date] = {
                        "date": sales_date,
                        "invoice_count": 0,
                        "total_invoiced_lc": 0.0,
                        "total_paid_lc": 0.0,
                        "total_outstanding_lc": 0.0,
                        "document_currencies": set()
                    }

                daily = daily_summary[sales_date]

                daily["invoice_count"] += 1
                daily["total_invoiced_lc"] += invoice_total
                daily["total_paid_lc"] += amount_paid
                daily["total_outstanding_lc"] += outstanding

                currency = invoice.get("DocCurrency")

                if currency:
                    daily["document_currencies"].add(currency)

                total_invoices += 1
                total_invoiced += invoice_total
                total_paid += amount_paid
                total_outstanding += outstanding

            if len(invoices) < page_size:
                break

            skip += page_size

        sales_trends = []

        for daily in daily_summary.values():

            daily["average_invoice_value_lc"] = (
                daily["total_invoiced_lc"]
                / daily["invoice_count"]
                if daily["invoice_count"] > 0
                else 0
            )

            daily["document_currencies"] = sorted(
                daily["document_currencies"]
            )

            sales_trends.append(daily)

        sales_trends.sort(
            key=lambda x: x["date"]
        )

        average_daily_sales = (
            total_invoiced / len(sales_trends)
            if sales_trends
            else 0
        )

        return {
            "period": {
                "start_date": (
                    start_date.isoformat() if start_date else None
                ),
                "end_date": (
                    end_date.isoformat() if end_date else None
                )
            },
            "summary": {
                "total_days": len(sales_trends),
                "total_invoices": total_invoices,
                "total_invoiced_lc": total_invoiced,
                "total_paid_lc": total_paid,
                "total_outstanding_lc": total_outstanding,
                "average_daily_sales_lc": average_daily_sales
            },
            "sales_trends": sales_trends
        }

    except SAPServiceLayerError as e:
        print("SAP SALES TRENDS ERROR:", repr(e))
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )

@router.get("/sales/analysis/by-employee")
async def get_sales_analysis_by_employee(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be later than end date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100
        skip = 0

        employee_summary = {}
        employee_names = {}

        total_invoices = 0
        total_invoiced = 0.0
        total_paid = 0.0
        total_outstanding = 0.0

        # Retrieve sales employees
        employee_skip = 0

        while True:
            employee_result = await sap.get_sales_employees(
                top=page_size,
                skip=employee_skip
            )

            employees = employee_result.get("value", [])

            for employee in employees:
                employee_code = employee.get(
                    "SalesEmployeeCode"
                )

                employee_name = employee.get(
                    "SalesEmployeeName"
                )

                if employee_code is not None:
                    employee_names[str(employee_code)] = (
                        employee_name
                    )

            if len(employees) < page_size:
                break

            employee_skip += page_size

        # Retrieve invoices
        while True:
            result = await sap.get_sales_invoices(
                top=page_size,
                skip=skip,
                start_date=(
                    start_date.isoformat() if start_date else None
                ),
                end_date=(
                    end_date.isoformat() if end_date else None
                )
            )

            invoices = result.get("value", [])

            for invoice in invoices:
                cancelled = str(
                    invoice.get("Cancelled", "")
                ).lower()

                if cancelled in {"tyes", "yes", "y", "true"}:
                    continue

                employee_code = invoice.get(
                    "SalesPersonCode"
                )

                employee_key = (
                    str(employee_code)
                    if employee_code is not None
                    else "unassigned"
                )

                employee_name = employee_names.get(
                    employee_key,
                    "Unassigned" if employee_code is None
                    else "Unknown"
                )

                invoice_total = float(
                    invoice.get("DocTotal") or 0
                )

                amount_paid = float(
                    invoice.get("PaidToDate") or 0
                )

                outstanding = invoice_total - amount_paid

                if employee_key not in employee_summary:
                    employee_summary[employee_key] = {
                        "sales_employee_code": employee_code,
                        "sales_employee_name": employee_name,
                        "invoice_count": 0,
                        "total_invoiced_lc": 0.0,
                        "total_paid_lc": 0.0,
                        "total_outstanding_lc": 0.0,
                        "document_currencies": set()
                    }

                employee = employee_summary[employee_key]

                employee["invoice_count"] += 1
                employee["total_invoiced_lc"] += invoice_total
                employee["total_paid_lc"] += amount_paid
                employee["total_outstanding_lc"] += outstanding

                currency = invoice.get("DocCurrency")

                if currency:
                    employee["document_currencies"].add(currency)

                total_invoices += 1
                total_invoiced += invoice_total
                total_paid += amount_paid
                total_outstanding += outstanding

            if len(invoices) < page_size:
                break

            skip += page_size

        employees = []

        for employee in employee_summary.values():

            employee["average_invoice_value_lc"] = (
                employee["total_invoiced_lc"]
                / employee["invoice_count"]
                if employee["invoice_count"] > 0
                else 0
            )

            employee["document_currencies"] = sorted(
                employee["document_currencies"]
            )

            employees.append(employee)

        employees.sort(
            key=lambda x: x["total_invoiced_lc"],
            reverse=True
        )

        return {
            "period": {
                "start_date": (
                    start_date.isoformat() if start_date else None
                ),
                "end_date": (
                    end_date.isoformat() if end_date else None
                )
            },
            "summary": {
                "total_sales_employees": len(employees),
                "total_invoices": total_invoices,
                "total_invoiced_lc": total_invoiced,
                "total_paid_lc": total_paid,
                "total_outstanding_lc": total_outstanding
            },
            "sales_employees": employees
        }

    except SAPServiceLayerError as e:
        print("SAP SALES BY EMPLOYEE ERROR:", repr(e))
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )

@router.get("/sales/analysis/by-customer-group")
async def get_sales_analysis_by_customer_group(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be later than end date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100

        # Retrieve customer groups
        group_summary = {}
        group_skip = 0

        while True:
            group_result = await sap.get_customer_groups(
                top=page_size,
                skip=group_skip
            )

            groups = group_result.get("value", [])

            for group in groups:
                group_type = str(
                    group.get("Type", "")
                ).lower()

                if group_type != "bbpgt_customergroup":
                    continue

                group_code = group.get("Code")

                if group_code is None:
                    continue

                group_key = str(group_code)

                group_summary[group_key] = {
                    "customer_group_code": group_code,
                    "customer_group_name": group.get("Name"),
                    "customer_codes": set(),
                    "invoice_count": 0,
                    "total_invoiced_lc": 0.0,
                    "total_paid_lc": 0.0,
                    "total_outstanding_lc": 0.0,
                    "document_currencies": set()
                }

            if len(groups) < page_size:
                break

            group_skip += page_size

        # Retrieve customers and their group codes
        customer_group_map = {}
        customer_skip = 0

        while True:
            customer_result = await sap.get_customers_with_groups(
                top=page_size,
                skip=customer_skip
            )

            customers = customer_result.get("value", [])

            for customer in customers:
                card_code = customer.get("CardCode")
                group_code = customer.get("GroupCode")

                if card_code:
                    customer_group_map[card_code] = (
                        str(group_code)
                        if group_code is not None
                        else None
                    )

                    if group_code is not None:
                        group_key = str(group_code)

                        if group_key in group_summary:
                            group_summary[group_key][
                                "customer_codes"
                            ].add(card_code)

            if len(customers) < page_size:
                break

            customer_skip += page_size

        # Retrieve invoices
        skip = 0

        total_invoices = 0
        total_invoiced = 0.0
        total_paid = 0.0
        total_outstanding = 0.0

        while True:
            result = await sap.get_sales_invoices(
                top=page_size,
                skip=skip,
                start_date=(
                    start_date.isoformat() if start_date else None
                ),
                end_date=(
                    end_date.isoformat() if end_date else None
                )
            )

            invoices = result.get("value", [])

            for invoice in invoices:
                cancelled = str(
                    invoice.get("Cancelled", "")
                ).lower()

                if cancelled in {"tyes", "yes", "y", "true"}:
                    continue

                card_code = invoice.get("CardCode")

                if not card_code:
                    continue

                group_code = customer_group_map.get(card_code)

                group_key = (
                    group_code
                    if group_code in group_summary
                    else "unassigned"
                )

                if group_key == "unassigned":
                    if group_key not in group_summary:
                        group_summary[group_key] = {
                            "customer_group_code": None,
                            "customer_group_name": "Unassigned",
                            "customer_codes": set(),
                            "invoice_count": 0,
                            "total_invoiced_lc": 0.0,
                            "total_paid_lc": 0.0,
                            "total_outstanding_lc": 0.0,
                            "document_currencies": set()
                        }

                    group_summary[group_key][
                        "customer_codes"
                    ].add(card_code)

                invoice_total = float(
                    invoice.get("DocTotal") or 0
                )

                amount_paid = float(
                    invoice.get("PaidToDate") or 0
                )

                outstanding = invoice_total - amount_paid

                group = group_summary[group_key]

                group["invoice_count"] += 1
                group["total_invoiced_lc"] += invoice_total
                group["total_paid_lc"] += amount_paid
                group["total_outstanding_lc"] += outstanding

                currency = invoice.get("DocCurrency")

                if currency:
                    group["document_currencies"].add(currency)

                total_invoices += 1
                total_invoiced += invoice_total
                total_paid += amount_paid
                total_outstanding += outstanding

            if len(invoices) < page_size:
                break

            skip += page_size

        # Prepare final customer group list
        customer_groups = []

        for group in group_summary.values():

            group["customer_count"] = len(
                group["customer_codes"]
            )

            group["average_invoice_value_lc"] = (
                group["total_invoiced_lc"]
                / group["invoice_count"]
                if group["invoice_count"] > 0
                else 0
            )

            group["document_currencies"] = sorted(
                group["document_currencies"]
            )

            group.pop("customer_codes")

            customer_groups.append(group)

        customer_groups.sort(
            key=lambda x: x["total_invoiced_lc"],
            reverse=True
        )

        return {
            "period": {
                "start_date": (
                    start_date.isoformat() if start_date else None
                ),
                "end_date": (
                    end_date.isoformat() if end_date else None
                )
            },
            "summary": {
                "total_customer_groups": len(customer_groups),
                "total_invoices": total_invoices,
                "total_invoiced_lc": total_invoiced,
                "total_paid_lc": total_paid,
                "total_outstanding_lc": total_outstanding
            },
            "customer_groups": customer_groups
        }

    except SAPServiceLayerError as e:
        print(
            "SAP SALES BY CUSTOMER GROUP ERROR:",
            repr(e)
        )
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )

@router.get("/sales/analysis/by-item-group")
async def get_sales_analysis_by_item_group(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be later than end date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100

        # Retrieve item groups
        group_summary = {}
        group_skip = 0

        while True:
            group_result = await sap.get_item_groups(
                top=page_size,
                skip=group_skip
            )

            groups = group_result.get("value", [])

            for group in groups:
                group_code = group.get("Number")

                if group_code is None:
                    continue

                group_key = str(group_code)

                group_summary[group_key] = {
                    "item_group_code": group_code,
                    "item_group_name": group.get("GroupName"),
                    "item_codes": set(),
                    "invoice_entries": set(),
                    "invoice_count": 0,
                    "total_quantity_sold": 0.0,
                    "total_sales_lc": 0.0,
                    "document_currencies": set()
                }

            if len(groups) < page_size:
                break

            group_skip += page_size

        # Retrieve items and their group codes
        item_group_map = {}
        item_skip = 0

        while True:
            item_result = await sap.get_items_with_groups(
                top=page_size,
                skip=item_skip
            )

            items = item_result.get("value", [])

            for item in items:
                item_code = item.get("ItemCode")
                group_code = item.get("ItemsGroupCode")

                if not item_code:
                    continue

                group_key = (
                    str(group_code)
                    if group_code is not None
                    else None
                )

                item_group_map[item_code] = group_key

                if group_key in group_summary:
                    group_summary[group_key][
                        "item_codes"
                    ].add(item_code)

            if len(items) < page_size:
                break

            item_skip += page_size

        # Retrieve invoices with document lines
        skip = 0

        total_invoices = 0
        total_quantity = 0.0
        total_sales = 0.0

        processed_invoices = set()

        while True:
            result = await sap.get_sales_invoices_with_lines(
                top=page_size,
                skip=skip,
                start_date=(
                    start_date.isoformat() if start_date else None
                ),
                end_date=(
                    end_date.isoformat() if end_date else None
                )
            )

            invoices = result.get("value", [])

            for invoice in invoices:
                cancelled = str(
                    invoice.get("Cancelled", "")
                ).lower()

                if cancelled in {"tyes", "yes", "y", "true"}:
                    continue

                doc_entry = invoice.get("DocEntry")

                document_lines = invoice.get(
                    "DocumentLines", []
                )

                if not document_lines:
                    continue

                invoice_groups = set()
                invoice_has_items = False

                for line in document_lines:
                    item_code = line.get("ItemCode")

                    if not item_code:
                        continue

                    invoice_has_items = True

                    group_key = item_group_map.get(
                        item_code
                    )

                    if group_key not in group_summary:
                        group_key = "unassigned"

                        if group_key not in group_summary:
                            group_summary[group_key] = {
                                "item_group_code": None,
                                "item_group_name": "Unassigned",
                                "item_codes": set(),
                                "invoice_entries": set(),
                                "invoice_count": 0,
                                "total_quantity_sold": 0.0,
                                "total_sales_lc": 0.0,
                                "document_currencies": set()
                            }

                    group = group_summary[group_key]

                    quantity = float(
                        line.get("Quantity") or 0
                    )

                    line_total = float(
                        line.get("LineTotal") or 0
                    )

                    group["total_quantity_sold"] += quantity
                    group["total_sales_lc"] += line_total

                    total_quantity += quantity
                    total_sales += line_total

                    currency = invoice.get("DocCurrency")

                    if currency:
                        group["document_currencies"].add(
                            currency
                        )

                    invoice_groups.add(group_key)

                # Count each invoice only once in each group
                for group_key in invoice_groups:
                    group = group_summary[group_key]

                    if doc_entry not in group["invoice_entries"]:
                        group["invoice_entries"].add(doc_entry)
                        group["invoice_count"] += 1

                if invoice_has_items and doc_entry not in processed_invoices:
                    processed_invoices.add(doc_entry)
                    total_invoices += 1

            if len(invoices) < page_size:
                break

            skip += page_size

        # Prepare final item group list
        item_groups = []

        for group in group_summary.values():

            group["item_count"] = len(
                group["item_codes"]
            )

            group["average_sales_per_invoice_lc"] = (
                group["total_sales_lc"]
                / group["invoice_count"]
                if group["invoice_count"] > 0
                else 0
            )

            group["document_currencies"] = sorted(
                group["document_currencies"]
            )

            group.pop("item_codes")
            group.pop("invoice_entries")

            item_groups.append(group)

        item_groups.sort(
            key=lambda x: x["total_sales_lc"],
            reverse=True
        )

        return {
            "period": {
                "start_date": (
                    start_date.isoformat() if start_date else None
                ),
                "end_date": (
                    end_date.isoformat() if end_date else None
                )
            },
            "summary": {
                "total_item_groups": len(item_groups),
                "total_invoices": total_invoices,
                "total_quantity_sold": total_quantity,
                "total_sales_lc": total_sales
            },
            "item_groups": item_groups
        }

    except SAPServiceLayerError as e:
        print(
            "SAP SALES BY ITEM GROUP ERROR:",
            repr(e)
        )
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )


@router.get("/sales/analysis/by-warehouse")
async def sales_analysis_by_warehouse(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="start_date cannot be later than end_date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100

        # -------------------------------------------------
        # 1. Retrieve all warehouses
        # -------------------------------------------------
        warehouses = {}
        skip = 0

        while True:
            response = await sap.get_warehouses(
                top=page_size,
                skip=skip
            )

            batch = response.get("value", [])

            for warehouse in batch:
                code = str(
                    warehouse.get("WarehouseCode", "")
                )

                if not code:
                    continue

                warehouses[code] = {
                    "warehouse_code": code,
                    "warehouse_name": warehouse.get(
                        "WarehouseName"
                    ) or "Unnamed Warehouse",
                    "quantity_sold": 0.0,
                    "total_sales_lc": 0.0,
                    "invoice_entries": set(),
                    "item_codes": set(),
                    "document_currencies": set()
                }

            if len(batch) < page_size:
                break

            skip += page_size

        # -------------------------------------------------
        # 2. Retrieve sales invoices with lines
        # -------------------------------------------------
        invoice_skip = 0

        processed_invoices = set()
        all_items = set()
        all_currencies = set()

        total_invoices = 0
        total_quantity_sold = 0.0
        total_sales_lc = 0.0

        while True:
            invoice_result = await sap.get_sales_invoices_with_lines(
                top=page_size,
                skip=invoice_skip,
                start_date=start_date,
                end_date=end_date
            )

            invoices = invoice_result.get("value", [])

            if not invoices:
                break

            for invoice in invoices:

                # Exclude cancelled invoices
                cancelled = str(
                    invoice.get("Cancelled", "tNO")
                ).strip().lower()

                if cancelled in ("tyes", "yes", "y", "true"):
                    continue

                doc_entry = invoice.get("DocEntry")

                if doc_entry is None:
                    continue

                if doc_entry in processed_invoices:
                    continue

                processed_invoices.add(doc_entry)

                currency = invoice.get("DocCurrency") or "Unknown"

                all_currencies.add(currency)

                document_lines = invoice.get(
                    "DocumentLines", []
                ) or []

                for line in document_lines:

                    warehouse_code = str(
                        line.get("WarehouseCode") or "Unassigned"
                    )

                    # Create an Unassigned group where necessary
                    if warehouse_code not in warehouses:
                        warehouses[warehouse_code] = {
                            "warehouse_code": warehouse_code,
                            "warehouse_name": (
                                "Unassigned"
                                if warehouse_code == "Unassigned"
                                else "Unknown Warehouse"
                            ),
                            "quantity_sold": 0.0,
                            "total_sales_lc": 0.0,
                            "invoice_entries": set(),
                            "item_codes": set(),
                            "document_currencies": set()
                        }

                    group = warehouses[warehouse_code]

                    quantity = float(
                        line.get("Quantity") or 0
                    )

                    line_total = float(
                        line.get("LineTotal") or 0
                    )

                    item_code = line.get("ItemCode")

                    # Warehouse calculations
                    group["quantity_sold"] += quantity
                    group["total_sales_lc"] += line_total

                    group["invoice_entries"].add(doc_entry)
                    group["document_currencies"].add(currency)

                    if item_code:
                        group["item_codes"].add(item_code)
                        all_items.add(item_code)

                    # Overall calculations
                    total_quantity_sold += quantity
                    total_sales_lc += line_total

            if len(invoices) < page_size:
                break

            invoice_skip += page_size

        # -------------------------------------------------
        # 3. Prepare warehouse response
        # -------------------------------------------------
        warehouse_list = []

        for code, group in warehouses.items():

            invoice_count = len(
                group["invoice_entries"]
            )

            sales = group["total_sales_lc"]

            warehouse_list.append({
                "warehouse_code": group["warehouse_code"],
                "warehouse_name": group["warehouse_name"],
                "item_count": len(group["item_codes"]),
                "invoice_count": invoice_count,
                "total_quantity_sold": round(
                    group["quantity_sold"], 2
                ),
                "total_sales_lc": round(sales, 2),
                "average_sales_per_invoice_lc": round(
                    sales / invoice_count, 2
                ) if invoice_count else 0,
                "document_currencies": sorted(
                    group["document_currencies"]
                )
            })

        # Highest sales first
        warehouse_list.sort(
            key=lambda x: x["total_sales_lc"],
            reverse=True
        )

        # -------------------------------------------------
        # 4. Overall summary
        # -------------------------------------------------
        total_invoices = len(processed_invoices)

        return {
            "period": {
                "start_date": (
                    start_date.isoformat()
                    if start_date else None
                ),
                "end_date": (
                    end_date.isoformat()
                    if end_date else None
                )
            },
            "summary": {
                "total_warehouses": len(warehouses),
                "total_invoices": total_invoices,
                "total_items": len(all_items),
                "total_quantity_sold": round(
                    total_quantity_sold, 2
                ),
                "total_sales_lc": round(
                    total_sales_lc, 2
                ),
                "currencies": sorted(all_currencies)
            },
            "warehouses": warehouse_list
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=f"SAP Service Layer error: {str(e)}"
        )


@router.get("/sales/analysis/by-document-status")
async def sales_analysis_by_document_status(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="start_date cannot be later than end_date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100
        skip = 0

        processed_invoices = set()
        cancelled_count = 0

        status_summary = {
            "Open": {
                "invoice_count": 0,
                "currencies": {}
            },
            "Closed": {
                "invoice_count": 0,
                "currencies": {}
            },
            "Other": {
                "invoice_count": 0,
                "currencies": {}
            }
        }

        # ---------------------------------------------
        # 1. Retrieve invoices from SAP
        # ---------------------------------------------
        while True:
            response = await sap.get_sales_invoices(
                top=page_size,
                skip=skip,
                status="all",
                start_date=(
                    start_date.isoformat()
                    if start_date else None
                ),
                end_date=(
                    end_date.isoformat()
                    if end_date else None
                )
            )

            invoices = response.get("value", [])

            if not invoices:
                break

            for invoice in invoices:

                doc_entry = invoice.get("DocEntry")

                if doc_entry is None:
                    continue

                if doc_entry in processed_invoices:
                    continue

                processed_invoices.add(doc_entry)

                # Exclude cancelled invoices
                cancelled = str(
                    invoice.get("Cancelled", "tNO")
                ).strip().lower()

                if cancelled in (
                    "tyes", "yes", "y", "true"
                ):
                    cancelled_count += 1
                    continue

                # -------------------------------------
                # 2. Identify invoice status
                # -------------------------------------
                document_status = str(
                    invoice.get("DocumentStatus", "")
                ).strip().lower()

                if document_status in (
                    "bost_open", "open"
                ):
                    status_name = "Open"

                elif document_status in (
                    "bost_close", "closed"
                ):
                    status_name = "Closed"

                else:
                    status_name = "Other"

                group = status_summary[status_name]

                group["invoice_count"] += 1

                # -------------------------------------
                # 3. Financial calculations by currency
                # -------------------------------------
                currency = (
                    invoice.get("DocCurrency") or "Unknown"
                )

                doc_total = float(
                    invoice.get("DocTotal") or 0
                )

                paid_to_date = float(
                    invoice.get("PaidToDate") or 0
                )

                outstanding = doc_total - paid_to_date

                if currency not in group["currencies"]:
                    group["currencies"][currency] = {
                        "invoice_count": 0,
                        "total_invoiced": 0.0,
                        "total_paid": 0.0,
                        "total_outstanding": 0.0
                    }

                currency_group = group["currencies"][currency]

                currency_group["invoice_count"] += 1
                currency_group["total_invoiced"] += doc_total
                currency_group["total_paid"] += paid_to_date
                currency_group["total_outstanding"] += outstanding

            if len(invoices) < page_size:
                break

            skip += page_size

        # ---------------------------------------------
        # 4. Prepare response
        # ---------------------------------------------
        status_list = []

        total_valid_invoices = 0

        for status_name, group in status_summary.items():

            currency_list = []

            for currency, amounts in group["currencies"].items():

                invoice_count = amounts["invoice_count"]
                invoiced = amounts["total_invoiced"]

                currency_list.append({
                    "currency": currency,
                    "invoice_count": invoice_count,
                    "total_invoiced": round(invoiced, 2),
                    "total_paid": round(
                        amounts["total_paid"], 2
                    ),
                    "total_outstanding": round(
                        amounts["total_outstanding"], 2
                    ),
                    "average_invoice_value": round(
                        invoiced / invoice_count, 2
                    ) if invoice_count else 0
                })

            status_list.append({
                "document_status": status_name,
                "invoice_count": group["invoice_count"],
                "currencies": currency_list
            })

            total_valid_invoices += group["invoice_count"]

        # ---------------------------------------------
        # 5. Overall summary
        # ---------------------------------------------
        return {
            "period": {
                "start_date": (
                    start_date.isoformat()
                    if start_date else None
                ),
                "end_date": (
                    end_date.isoformat()
                    if end_date else None
                )
            },
            "summary": {
                "total_invoices": total_valid_invoices,
                "cancelled_invoices_excluded": cancelled_count,
                "open_invoices": status_summary["Open"]["invoice_count"],
                "closed_invoices": status_summary["Closed"]["invoice_count"],
                "other_status_invoices": status_summary["Other"]["invoice_count"]
            },
            "status_analysis": status_list
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=f"SAP Service Layer error: {str(e)}"
        )

@router.get("/sales/analysis/by-payment-status")
async def sales_analysis_by_payment_status(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="start_date cannot be later than end_date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100
        skip = 0

        payment_summary = {
            "Paid": {},
            "Partially Paid": {},
            "Unpaid": {}
        }

        processed_invoices = set()
        cancelled_count = 0

        # ---------------------------------------------
        # 1. Retrieve invoices from SAP
        # ---------------------------------------------
        while True:
            response = await sap.get_sales_invoices(
                top=page_size,
                skip=skip,
                status="all",
                start_date=(
                    start_date.isoformat()
                    if start_date else None
                ),
                end_date=(
                    end_date.isoformat()
                    if end_date else None
                )
            )

            invoices = response.get("value", [])

            if not invoices:
                break

            for invoice in invoices:

                doc_entry = invoice.get("DocEntry")

                if doc_entry is None:
                    continue

                if doc_entry in processed_invoices:
                    continue

                processed_invoices.add(doc_entry)

                # Exclude cancelled invoices
                cancelled = str(
                    invoice.get("Cancelled", "tNO")
                ).strip().lower()

                if cancelled in (
                    "tyes", "yes", "y", "true"
                ):
                    cancelled_count += 1
                    continue

                # -------------------------------------
                # 2. Retrieve financial values
                # -------------------------------------
                currency = (
                    invoice.get("DocCurrency") or "Unknown"
                )

                doc_total = float(
                    invoice.get("DocTotal") or 0
                )

                paid_to_date = float(
                    invoice.get("PaidToDate") or 0
                )

                outstanding = doc_total - paid_to_date

                # -------------------------------------
                # 3. Determine payment status
                # -------------------------------------
                if paid_to_date <= 0:
                    payment_status = "Unpaid"

                elif outstanding <= 0.01:
                    payment_status = "Paid"

                else:
                    payment_status = "Partially Paid"

                # -------------------------------------
                # 4. Group by payment status/currency
                # -------------------------------------
                status_group = payment_summary[
                    payment_status
                ]

                if currency not in status_group:
                    status_group[currency] = {
                        "invoice_count": 0,
                        "total_invoiced": 0.0,
                        "total_paid": 0.0,
                        "total_outstanding": 0.0
                    }

                group = status_group[currency]

                group["invoice_count"] += 1
                group["total_invoiced"] += doc_total
                group["total_paid"] += paid_to_date
                group["total_outstanding"] += outstanding

            if len(invoices) < page_size:
                break

            skip += page_size

        # ---------------------------------------------
        # 5. Prepare payment status response
        # ---------------------------------------------
        payment_status_list = []

        total_valid_invoices = 0

        for status_name, currencies in payment_summary.items():

            currency_list = []
            status_invoice_count = 0

            for currency, amounts in currencies.items():

                invoice_count = amounts["invoice_count"]
                invoiced = amounts["total_invoiced"]

                currency_list.append({
                    "currency": currency,
                    "invoice_count": invoice_count,
                    "total_invoiced": round(
                        invoiced, 2
                    ),
                    "total_paid": round(
                        amounts["total_paid"], 2
                    ),
                    "total_outstanding": round(
                        amounts["total_outstanding"], 2
                    ),
                    "average_invoice_value": round(
                        invoiced / invoice_count, 2
                    ) if invoice_count else 0
                })

                status_invoice_count += invoice_count

            payment_status_list.append({
                "payment_status": status_name,
                "invoice_count": status_invoice_count,
                "currencies": currency_list
            })

            total_valid_invoices += status_invoice_count

        # ---------------------------------------------
        # 6. Overall summary
        # ---------------------------------------------
        return {
            "period": {
                "start_date": (
                    start_date.isoformat()
                    if start_date else None
                ),
                "end_date": (
                    end_date.isoformat()
                    if end_date else None
                )
            },
            "summary": {
                "total_invoices": total_valid_invoices,
                "cancelled_invoices_excluded": cancelled_count,
                "paid_invoices": sum(
                    item["invoice_count"]
                    for item in payment_status_list
                    if item["payment_status"] == "Paid"
                ),
                "partially_paid_invoices": sum(
                    item["invoice_count"]
                    for item in payment_status_list
                    if item["payment_status"] == "Partially Paid"
                ),
                "unpaid_invoices": sum(
                    item["invoice_count"]
                    for item in payment_status_list
                    if item["payment_status"] == "Unpaid"
                )
            },
            "payment_status_analysis": payment_status_list
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=f"SAP Service Layer error: {str(e)}"
        )
@router.get("/sales/analysis/returns_Old")
async def sales_analysis_returns(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="start_date cannot be later than end_date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100
        skip = 0

        processed_credit_memos = set()
        cancelled_count = 0

        total_credit_memos = 0

        currency_summary = {}
        customer_summary = {}
        item_summary = {}

        # ---------------------------------------------
        # 1. Retrieve credit memos from SAP
        # ---------------------------------------------
        while True:
            response = await sap.get_sales_credit_memos_with_lines(
                top=page_size,
                skip=skip,
                start_date=(
                    start_date.isoformat()
                    if start_date else None
                ),
                end_date=(
                    end_date.isoformat()
                    if end_date else None
                )
            )

            credit_memos = response.get("value", [])

            if not credit_memos:
                break

            for memo in credit_memos:

                doc_entry = memo.get("DocEntry")

                if doc_entry is None:
                    continue

                if doc_entry in processed_credit_memos:
                    continue

                processed_credit_memos.add(doc_entry)

                # -------------------------------------
                # 2. Exclude cancelled credit memos
                # -------------------------------------
                cancelled = str(
                    memo.get("Cancelled", "")
                ).lower()

                if cancelled in ("tyes", "yes", "true"):
                    cancelled_count += 1
                    continue

                total_credit_memos += 1

                doc_num = memo.get("DocNum")
                customer_code = memo.get("CardCode") or "Unknown"
                customer_name = memo.get("CardName") or "Unknown"
                currency = memo.get("DocCurrency") or "Unknown"

                doc_total = float(memo.get("DocTotal") or 0)

                # -------------------------------------
                # 3. Currency analysis
                # -------------------------------------
                if currency not in currency_summary:
                    currency_summary[currency] = {
                        "currency": currency,
                        "credit_memo_count": 0,
                        "total_credit_value": 0.0,
                        "average_credit_value": 0.0
                    }

                currency_summary[currency][
                    "credit_memo_count"
                ] += 1

                currency_summary[currency][
                    "total_credit_value"
                ] += doc_total

                # -------------------------------------
                # 4. Customer analysis
                # -------------------------------------
                if customer_code not in customer_summary:
                    customer_summary[customer_code] = {
                        "customer_code": customer_code,
                        "customer_name": customer_name,
                        "credit_memo_count": 0,
                        "currencies": {}
                    }

                customer = customer_summary[customer_code]

                customer["credit_memo_count"] += 1

                if currency not in customer["currencies"]:
                    customer["currencies"][currency] = {
                        "currency": currency,
                        "total_credit_value": 0.0
                    }

                customer["currencies"][currency][
                    "total_credit_value"
                ] += doc_total

                # -------------------------------------
                # 5. Item-level analysis
                # -------------------------------------
                document_lines = memo.get("DocumentLines", [])
                items_in_memo = set()

                for line in document_lines:
                    items_in_memo = set()

                    item_code = line.get("ItemCode")

                    if not item_code:
                        continue
                    items_in_memo.add(item_code)

                    item_description = (
                        line.get("ItemDescription") or item_code
                    )

                    quantity = float(
                        line.get("Quantity") or 0
                    )

                    line_total = float(
                        line.get("LineTotal") or 0
                    )

                    if item_code not in item_summary:
                        item_summary[item_code] = {
                            "item_code": item_code,
                            "item_description": item_description,
                            "currencies": {}
                        }

                    item = item_summary[item_code]

                    if currency not in item["currencies"]:
                        item["currencies"][currency] = {
                            "currency": currency,
                            "returned_quantity": 0.0,
                            "total_credit_value": 0.0,
                            "credit_memo_count": 0
                        }

                    item_currency = item["currencies"][currency]

                    item_currency["returned_quantity"] += quantity
                    item_currency["total_credit_value"] += line_total
# Count each credit memo only once per item and currency
                for item_code in items_in_memo:

                    item_currency = item_summary[item_code]["currencies"][currency]

                    item_currency["credit_memo_count"] += 1    

            if len(credit_memos) < page_size:
                break

            skip += page_size

        # ---------------------------------------------
        # 6. Calculate currency averages
        # ---------------------------------------------
        for currency_data in currency_summary.values():

            count = currency_data["credit_memo_count"]

            currency_data["average_credit_value"] = (
                round(
                    currency_data["total_credit_value"] / count,
                    2
                )
                if count else 0
            )

            currency_data["total_credit_value"] = round(
                currency_data["total_credit_value"], 2
            )

        # ---------------------------------------------
        # 7. Prepare customer results
        # ---------------------------------------------
        customer_results = []

        for customer in customer_summary.values():

            customer["currencies"] = list(
                customer["currencies"].values()
            )

            for currency_data in customer["currencies"]:
                currency_data["total_credit_value"] = round(
                    currency_data["total_credit_value"], 2
                )

            customer_results.append(customer)

        customer_results.sort(
            key=lambda x: x["credit_memo_count"],
            reverse=True
        )

        # ---------------------------------------------
        # 8. Prepare item results
        # ---------------------------------------------
        item_results = []

        for item in item_summary.values():

            item["currencies"] = list(
                item["currencies"].values()
            )

            for currency_data in item["currencies"]:
                currency_data["returned_quantity"] = round(
                    currency_data["returned_quantity"], 4
                )

                currency_data["total_credit_value"] = round(
                    currency_data["total_credit_value"], 2
                )

            item_results.append(item)

        item_results.sort(
            key=lambda x: sum(
                currency_data["returned_quantity"]
                for currency_data in x["currencies"]
            ),
            reverse=True
        )

        # ---------------------------------------------
        # 9. Prepare final response
        # ---------------------------------------------
        return {
            "filters": {
                "start_date": (
                    start_date.isoformat()
                    if start_date else None
                ),
                "end_date": (
                    end_date.isoformat()
                    if end_date else None
                )
            },
            "summary": {
                "total_credit_memos": total_credit_memos,
                "cancelled_credit_memos_excluded": cancelled_count,
                "total_customers": len(customer_summary),
                "total_items": len(item_summary),
                "currencies": list(currency_summary.values())
            },
            "customer_analysis": customer_results,
            "item_analysis": item_results
        }

    except HTTPException:
        raise

    except Exception as e:
        print("SALES RETURNS ANALYSIS ERROR:", repr(e))

        raise HTTPException(
            status_code=500,
            detail=f"Failed to retrieve sales returns analysis: {str(e)}"
        )
@router.get("/sales/analysis/by-gross-profit")
async def sales_analysis_by_gross_profit(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="start_date cannot be later than end_date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100
        skip = 0

        processed_invoices = set()
        cancelled_count = 0

        gross_profit_data_available = True
        missing_gross_profit_lines = 0

        # ---------------------------------------------
        # 1. Initialize financial summary
        # ---------------------------------------------
        currency_bases = {
            "LC": {
                "currency_basis": "Local Currency",
                "sales_field": "LineTotal",
                "profit_field": "GrossProfit"
            },
            "FC": {
                "currency_basis": "Foreign Currency",
                "sales_field": "LineTotalFC",
                "profit_field": "GrossProfitFC"
            },
            "SC": {
                "currency_basis": "System Currency",
                "sales_field": "LineTotalSC",
                "profit_field": "GrossProfitSC"
            }
        }

        def create_financial_summary():
            return {
                basis: {
                    "currency_basis": details["currency_basis"],
                    "sales_revenue": 0.0,
                    "cost_of_goods_sold": 0.0,
                    "gross_profit": 0.0,
                    "gross_profit_margin": 0.0
                }
                for basis, details in currency_bases.items()
            }

        overall_summary = create_financial_summary()

        customer_summary = {}
        item_summary = {}
        salesperson_summary = {}

        customer_documents = {}
        item_documents = {}
        salesperson_documents = {}

        total_invoices = 0

        # ---------------------------------------------
        # 2. Retrieve sales invoices from SAP
        # ---------------------------------------------
        while True:

            response = await sap.get_sales_invoices_with_lines(
                top=page_size,
                skip=skip,
                start_date=(
                    start_date.isoformat()
                    if start_date else None
                ),
                end_date=(
                    end_date.isoformat()
                    if end_date else None
                )
            )

            invoices = response.get("value", [])

            if not invoices:
                break

            for invoice in invoices:

                doc_entry = invoice.get("DocEntry")

                if doc_entry is None:
                    continue

                if doc_entry in processed_invoices:
                    continue

                processed_invoices.add(doc_entry)

                # -------------------------------------
                # 3. Exclude cancelled invoices
                # -------------------------------------
                cancelled = str(
                    invoice.get("Cancelled", "")
                ).lower()

                if cancelled in ("tyes", "yes", "true", "y"):
                    cancelled_count += 1
                    continue

                total_invoices += 1

                customer_code = (
                    invoice.get("CardCode") or "Unknown"
                )

                customer_name = (
                    invoice.get("CardName") or "Unknown"
                )

                salesperson_code = invoice.get(
                    "SalesPersonCode"
                )

                if salesperson_code is None:
                    salesperson_code = -1

                # -------------------------------------
                # 4. Initialize customer
                # -------------------------------------
                if customer_code not in customer_summary:

                    customer_summary[customer_code] = {
                        "customer_code": customer_code,
                        "customer_name": customer_name,
                        "financial_summary": create_financial_summary()
                    }

                    customer_documents[customer_code] = set()

                customer_documents[customer_code].add(doc_entry)

                # -------------------------------------
                # 5. Initialize salesperson
                # -------------------------------------
                if salesperson_code not in salesperson_summary:

                    salesperson_summary[salesperson_code] = {
                        "salesperson_code": salesperson_code,
                        "financial_summary": create_financial_summary()
                    }

                    salesperson_documents[salesperson_code] = set()

                salesperson_documents[salesperson_code].add(doc_entry)

                # -------------------------------------
                # 6. Process invoice document lines
                # -------------------------------------
                document_lines = invoice.get(
                    "DocumentLines", []
                )

                items_in_invoice = set()

                for line in document_lines:

                    item_code = line.get("ItemCode")

                    item_description = (
                        line.get("ItemDescription") or item_code
                    )

                    if item_code:
                        items_in_invoice.add(item_code)

                        if item_code not in item_summary:

                            item_summary[item_code] = {
                                "item_code": item_code,
                                "item_description": item_description,
                                "total_quantity_sold": 0.0,
                                "financial_summary": create_financial_summary()
                            }

                            item_documents[item_code] = set()

                        item_summary[item_code][
                            "total_quantity_sold"
                        ] += float(line.get("Quantity") or 0)

                    # ---------------------------------
                    # 7. Calculate financial values
                    # ---------------------------------
                    for basis, details in currency_bases.items():

                        sales_field = details["sales_field"]
                        profit_field = details["profit_field"]

                        if profit_field not in line:
                            gross_profit_data_available = False
                            missing_gross_profit_lines += 1
                            continue

                        sales_revenue = float(
                            line.get(sales_field) or 0
                        )

                        gross_profit = float(
                            line.get(profit_field) or 0
                        )

                        cost_of_goods_sold = (
                            sales_revenue - gross_profit
                        )

                        # Overall
                        overall_summary[basis][
                            "sales_revenue"
                        ] += sales_revenue

                        overall_summary[basis][
                            "cost_of_goods_sold"
                        ] += cost_of_goods_sold

                        overall_summary[basis][
                            "gross_profit"
                        ] += gross_profit

                        # Customer
                        customer_financial = (
                            customer_summary[customer_code][
                                "financial_summary"
                            ][basis]
                        )

                        customer_financial[
                            "sales_revenue"
                        ] += sales_revenue

                        customer_financial[
                            "cost_of_goods_sold"
                        ] += cost_of_goods_sold

                        customer_financial[
                            "gross_profit"
                        ] += gross_profit

                        # Salesperson
                        salesperson_financial = (
                            salesperson_summary[salesperson_code][
                                "financial_summary"
                            ][basis]
                        )

                        salesperson_financial[
                            "sales_revenue"
                        ] += sales_revenue

                        salesperson_financial[
                            "cost_of_goods_sold"
                        ] += cost_of_goods_sold

                        salesperson_financial[
                            "gross_profit"
                        ] += gross_profit

                        # Item
                        if item_code:

                            item_financial = (
                                item_summary[item_code][
                                    "financial_summary"
                                ][basis]
                            )

                            item_financial[
                                "sales_revenue"
                            ] += sales_revenue

                            item_financial[
                                "cost_of_goods_sold"
                            ] += cost_of_goods_sold

                            item_financial[
                                "gross_profit"
                            ] += gross_profit

                # -------------------------------------
                # 8. Count each item once per invoice
                # -------------------------------------
                for item_code in items_in_invoice:
                    item_documents[item_code].add(doc_entry)

            if len(invoices) < page_size:
                break

            skip += page_size

        # ---------------------------------------------
        # 9. Calculate gross profit margins
        # ---------------------------------------------
        def finalize_financial_summary(financial_summary):

            for data in financial_summary.values():

                revenue = data["sales_revenue"]
                profit = data["gross_profit"]

                data["sales_revenue"] = round(revenue, 2)

                data["cost_of_goods_sold"] = round(
                    data["cost_of_goods_sold"], 2
                )

                data["gross_profit"] = round(profit, 2)

                data["gross_profit_margin"] = (
                    round((profit / revenue) * 100, 2)
                    if revenue else 0
                )

            return list(financial_summary.values())

        # Overall
        overall_summary = finalize_financial_summary(
            overall_summary
        )

        # ---------------------------------------------
        # 10. Prepare customer analysis
        # ---------------------------------------------
        customer_results = []

        for customer_code, customer in customer_summary.items():

            customer["invoice_count"] = len(
                customer_documents[customer_code]
            )

            customer["financial_summary"] = (
                finalize_financial_summary(
                    customer["financial_summary"]
                )
            )

            customer_results.append(customer)

        customer_results.sort(
            key=lambda x: x["financial_summary"][0]["gross_profit"],
            reverse=True
        )

        # ---------------------------------------------
        # 11. Prepare item analysis
        # ---------------------------------------------
        item_results = []

        for item_code, item in item_summary.items():

            item["invoice_count"] = len(
                item_documents[item_code]
            )

            item["total_quantity_sold"] = round(
                item["total_quantity_sold"], 4
            )

            item["financial_summary"] = (
                finalize_financial_summary(
                    item["financial_summary"]
                )
            )

            item_results.append(item)

        item_results.sort(
            key=lambda x: x["financial_summary"][0]["gross_profit"],
            reverse=True
        )

        # ---------------------------------------------
        # 12. Prepare salesperson analysis
        # ---------------------------------------------
        salesperson_results = []

        for salesperson_code, salesperson in salesperson_summary.items():

            salesperson["invoice_count"] = len(
                salesperson_documents[salesperson_code]
            )

            salesperson["financial_summary"] = (
                finalize_financial_summary(
                    salesperson["financial_summary"]
                )
            )

            salesperson_results.append(salesperson)

        salesperson_results.sort(
            key=lambda x: x["financial_summary"][0]["gross_profit"],
            reverse=True
        )

        # ---------------------------------------------
        # 13. Final response
        # ---------------------------------------------
        return {
            "filters": {
                "start_date": (
                    start_date.isoformat()
                    if start_date else None
                ),
                "end_date": (
                    end_date.isoformat()
                    if end_date else None
                )
            },
            "summary": {
                "total_invoices": total_invoices,
                "cancelled_invoices_excluded": cancelled_count,
                "total_customers": len(customer_summary),
                "total_items": len(item_summary),
                "total_sales_employees": len(salesperson_summary),
                "gross_profit_data_available": (
                    gross_profit_data_available
                ),
                "missing_gross_profit_lines": (
                    missing_gross_profit_lines
                ),
                "financial_summary": overall_summary
            },
            "customer_analysis": customer_results,
            "item_analysis": item_results,
            "salesperson_analysis": salesperson_results
        }

    except HTTPException:
        raise

    except Exception as e:

        print(
            "SALES GROSS PROFIT ANALYSIS ERROR:",
            repr(e)
        )

        raise HTTPException(
            status_code=500,
            detail=(
                "Failed to retrieve sales gross profit analysis: "
                f"{str(e)}"
            )
        )    
@router.get("/sales/analysis/orders")
async def sales_analysis_orders(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="start_date cannot be later than end_date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100
        skip = 0

        processed_orders = set()
        cancelled_count = 0

        total_orders = 0
        open_orders = 0
        closed_orders = 0
        other_status_orders = 0

        missing_remaining_quantity_lines = 0

        currency_summary = {}
        customer_summary = {}
        item_summary = {}

        customer_documents = {}
        item_documents = {}

        # ---------------------------------------------
        # 1. Retrieve sales orders from SAP
        # ---------------------------------------------
        while True:

            response = await sap.get_sales_orders_with_lines(
                top=page_size,
                skip=skip,
                start_date=(
                    start_date.isoformat()
                    if start_date else None
                ),
                end_date=(
                    end_date.isoformat()
                    if end_date else None
                )
            )

            orders = response.get("value", [])

            if not orders:
                break

            for order in orders:

                doc_entry = order.get("DocEntry")

                if doc_entry is None:
                    continue

                if doc_entry in processed_orders:
                    continue

                processed_orders.add(doc_entry)

                # -------------------------------------
                # 2. Exclude cancelled orders
                # -------------------------------------
                cancelled = str(
                    order.get("Cancelled", "")
                ).lower()

                if cancelled in ("tyes", "yes", "true", "y"):
                    cancelled_count += 1
                    continue

                total_orders += 1

                doc_num = order.get("DocNum")

                customer_code = (
                    order.get("CardCode") or "Unknown"
                )

                customer_name = (
                    order.get("CardName") or "Unknown"
                )

                currency = (
                    order.get("DocCurrency") or "Unknown"
                )

                document_status = order.get(
                    "DocumentStatus"
                )

                doc_total = float(
                    order.get("DocTotal") or 0
                )

                # -------------------------------------
                # 3. Determine document status
                # -------------------------------------
                if document_status == "bost_Open":
                    open_orders += 1

                elif document_status == "bost_Close":
                    closed_orders += 1

                else:
                    other_status_orders += 1

                # -------------------------------------
                # 4. Initialize currency summary
                # -------------------------------------
                if currency not in currency_summary:

                    currency_summary[currency] = {
                        "currency": currency,
                        "order_count": 0,
                        "open_order_count": 0,
                        "closed_order_count": 0,
                        "total_order_value": 0.0,
                        "open_order_value": 0.0,
                        "outstanding_open_line_value": 0.0
                    }

                currency_data = currency_summary[currency]

                currency_data["order_count"] += 1

                currency_data["total_order_value"] += doc_total

                if document_status == "bost_Open":
                    currency_data["open_order_count"] += 1

                elif document_status == "bost_Close":
                    currency_data["closed_order_count"] += 1

                # -------------------------------------
                # 5. Initialize customer summary
                # -------------------------------------
                if customer_code not in customer_summary:

                    customer_summary[customer_code] = {
                        "customer_code": customer_code,
                        "customer_name": customer_name,
                        "order_count": 0,
                        "currencies": {}
                    }

                    customer_documents[customer_code] = set()

                customer = customer_summary[customer_code]

                customer["order_count"] += 1

                customer_documents[customer_code].add(
                    doc_entry
                )

                if currency not in customer["currencies"]:

                    customer["currencies"][currency] = {
                        "currency": currency,
                        "total_order_value": 0.0,
                        "open_order_value": 0.0
                    }

                customer_currency = customer["currencies"][currency]

                customer_currency["total_order_value"] += doc_total

                if document_status == "bost_Open":
                    customer_currency["open_order_value"] += doc_total

                # -------------------------------------
                # 6. Process order document lines
                # -------------------------------------
                document_lines = order.get(
                    "DocumentLines", []
                )

                items_in_order = set()

                for line in document_lines:

                    item_code = line.get("ItemCode")

                    if not item_code:
                        continue

                    items_in_order.add(item_code)

                    item_description = (
                        line.get("ItemDescription") or item_code
                    )

                    quantity = float(
                        line.get("Quantity") or 0
                    )

                    line_total = float(
                        line.get("LineTotal") or 0
                    )

                    remaining_quantity = line.get(
                        "RemainingOpenQuantity"
                    )

                    if remaining_quantity is None:

                        missing_remaining_quantity_lines += 1

                        remaining_quantity = 0.0

                    else:

                        remaining_quantity = float(
                            remaining_quantity or 0
                        )

                    # ---------------------------------
                    # 7. Initialize item summary
                    # ---------------------------------
                    if item_code not in item_summary:

                        item_summary[item_code] = {
                            "item_code": item_code,
                            "item_description": item_description,
                            "total_ordered_quantity": 0.0,
                            "total_remaining_quantity": 0.0,
                            "total_order_value": 0.0,
                            "outstanding_open_line_value": 0.0,
                            "currencies": {}
                        }

                        item_documents[item_code] = set()

                    item = item_summary[item_code]

                    item["total_ordered_quantity"] += quantity

                    item["total_remaining_quantity"] += (
                        remaining_quantity
                    )

                    item["total_order_value"] += line_total

                    # ---------------------------------
                    # 8. Calculate outstanding line value
                    # ---------------------------------
                    remaining_line_value = 0.0

                    if quantity > 0:

                        remaining_line_value = (
                            line_total * remaining_quantity / quantity
                        )

                    if document_status == "bost_Open":

                        currency_data[
                            "outstanding_open_line_value"
                        ] += remaining_line_value

                        item[
                            "outstanding_open_line_value"
                        ] += remaining_line_value

                    # ---------------------------------
                    # 9. Item currency breakdown
                    # ---------------------------------
                    if currency not in item["currencies"]:

                        item["currencies"][currency] = {
                            "currency": currency,
                            "ordered_quantity": 0.0,
                            "remaining_quantity": 0.0,
                            "total_order_value": 0.0,
                            "outstanding_open_line_value": 0.0
                        }

                    item_currency = item["currencies"][currency]

                    item_currency["ordered_quantity"] += quantity

                    item_currency["remaining_quantity"] += (
                        remaining_quantity
                    )

                    item_currency["total_order_value"] += line_total

                    if document_status == "bost_Open":

                        item_currency[
                            "outstanding_open_line_value"
                        ] += remaining_line_value

                # -------------------------------------
                # 10. Count each item once per order
                # -------------------------------------
                for item_code in items_in_order:

                    item_documents[item_code].add(
                        doc_entry
                    )

            if len(orders) < page_size:
                break

            skip += page_size

        # ---------------------------------------------
        # 11. Prepare currency results
        # ---------------------------------------------
        currency_results = []

        for data in currency_summary.values():

            data["total_order_value"] = round(
                data["total_order_value"], 2
            )

            data["open_order_value"] = round(
                data["open_order_value"], 2
            )

            data["outstanding_open_line_value"] = round(
                data["outstanding_open_line_value"], 2
            )

            currency_results.append(data)

        # ---------------------------------------------
        # 12. Prepare customer results
        # ---------------------------------------------
        customer_results = []

        for customer_code, customer in customer_summary.items():

            customer["currencies"] = list(
                customer["currencies"].values()
            )

            for data in customer["currencies"]:

                data["total_order_value"] = round(
                    data["total_order_value"], 2
                )

                data["open_order_value"] = round(
                    data["open_order_value"], 2
                )

            customer_results.append(customer)

        customer_results.sort(
            key=lambda x: x["order_count"],
            reverse=True
        )

        # ---------------------------------------------
        # 13. Prepare item results
        # ---------------------------------------------
        item_results = []

        for item_code, item in item_summary.items():

            item["order_count"] = len(
                item_documents[item_code]
            )

            item["total_ordered_quantity"] = round(
                item["total_ordered_quantity"], 4
            )

            item["total_remaining_quantity"] = round(
                item["total_remaining_quantity"], 4
            )

            item["total_order_value"] = round(
                item["total_order_value"], 2
            )

            item["outstanding_open_line_value"] = round(
                item["outstanding_open_line_value"], 2
            )

            item["currencies"] = list(
                item["currencies"].values()
            )

            for data in item["currencies"]:

                data["ordered_quantity"] = round(
                    data["ordered_quantity"], 4
                )

                data["remaining_quantity"] = round(
                    data["remaining_quantity"], 4
                )

                data["total_order_value"] = round(
                    data["total_order_value"], 2
                )

                data["outstanding_open_line_value"] = round(
                    data["outstanding_open_line_value"], 2
                )

            item_results.append(item)

        item_results.sort(
            key=lambda x: x["total_remaining_quantity"],
            reverse=True
        )

        # ---------------------------------------------
        # 14. Final response
        # ---------------------------------------------
        return {
            "filters": {
                "start_date": (
                    start_date.isoformat()
                    if start_date else None
                ),
                "end_date": (
                    end_date.isoformat()
                    if end_date else None
                )
            },
            "summary": {
                "total_orders": total_orders,
                "open_orders": open_orders,
                "closed_orders": closed_orders,
                "other_status_orders": other_status_orders,
                "cancelled_orders_excluded": cancelled_count,
                "total_customers": len(customer_summary),
                "total_items": len(item_summary),
                "missing_remaining_quantity_lines": (
                    missing_remaining_quantity_lines
                ),
                "currencies": currency_results
            },
            "customer_analysis": customer_results,
            "item_analysis": item_results
        }

    except HTTPException:
        raise

    except Exception as e:

        print(
            "SALES ORDER ANALYSIS ERROR:",
            repr(e)
        )

        raise HTTPException(
            status_code=500,
            detail=(
                "Failed to retrieve sales order analysis: "
                f"{str(e)}"
            )
        )        

@router.get("/sales/analysis/quotations")
async def sales_analysis_quotations(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="start_date cannot be later than end_date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100
        skip = 0

        processed_quotations = set()

        total_quotations = 0
        open_quotations = 0
        closed_quotations = 0
        other_status_quotations = 0
        cancelled_count = 0

        missing_remaining_quantity_lines = 0

        currency_summary = {}
        customer_summary = {}
        item_summary = {}

        while True:
            response = await sap.get_sales_quotations_with_lines(
                top=page_size,
                skip=skip,
                start_date=start_date.isoformat() if start_date else None,
                end_date=end_date.isoformat() if end_date else None
            )

            quotations = (
                response.get("value", [])
                if isinstance(response, dict)
                else response
            )

            if not quotations:
                break

            for quotation in quotations:

                doc_entry = quotation.get("DocEntry")

                if doc_entry in processed_quotations:
                    continue

                processed_quotations.add(doc_entry)

                # ----------------------------------
                # Exclude cancelled quotations
                # ----------------------------------

                cancelled = str(
                    quotation.get("Cancelled", "N")
                ).lower()

                if cancelled in ("tyes", "yes", "true", "y"):
                    cancelled_count += 1
                    continue

                total_quotations += 1

                # ----------------------------------
                # Document status
                # ----------------------------------

                status = quotation.get("DocumentStatus")

                if status == "bost_Open":
                    open_quotations += 1
                elif status == "bost_Close":
                    closed_quotations += 1
                else:
                    other_status_quotations += 1

                currency = quotation.get("DocCurrency") or "Unknown"

                doc_total = float(
                    quotation.get("DocTotal") or 0
                )

                card_code = quotation.get("CardCode") or "Unknown"
                card_name = quotation.get("CardName") or "Unknown"

                # ----------------------------------
                # Currency summary
                # ----------------------------------

                if currency not in currency_summary:
                    currency_summary[currency] = {
                        "currency": currency,
                        "quotation_count": 0,
                        "open_quotation_count": 0,
                        "closed_quotation_count": 0,
                        "total_quotation_value": 0,
                        "open_quotation_value": 0,
                        "outstanding_open_line_value": 0
                    }

                currency_data = currency_summary[currency]

                currency_data["quotation_count"] += 1
                currency_data["total_quotation_value"] += doc_total

                if status == "bost_Open":
                    currency_data["open_quotation_count"] += 1
                    currency_data["open_quotation_value"] += doc_total

                elif status == "bost_Close":
                    currency_data["closed_quotation_count"] += 1

                # ----------------------------------
                # Customer summary
                # ----------------------------------

                if card_code not in customer_summary:
                    customer_summary[card_code] = {
                        "customer_code": card_code,
                        "customer_name": card_name,
                        "quotation_count": 0,
                        "open_quotation_count": 0,
                        "closed_quotation_count": 0,
                        "quotation_value_by_currency": {},
                        "outstanding_value_by_currency": {}
                    }

                customer = customer_summary[card_code]

                customer["quotation_count"] += 1

                customer["quotation_value_by_currency"][currency] = (
                    customer["quotation_value_by_currency"].get(currency, 0)
                    + doc_total
                )

                if status == "bost_Open":
                    customer["open_quotation_count"] += 1

                elif status == "bost_Close":
                    customer["closed_quotation_count"] += 1

                # ----------------------------------
                # Item analysis
                # ----------------------------------

                lines = quotation.get("DocumentLines", [])

                for line in lines:

                    item_code = line.get("ItemCode") or "Unknown"
                    item_name = line.get("ItemDescription") or item_code

                    quantity = float(line.get("Quantity") or 0)

                    line_total = float(
                        line.get("LineTotal") or 0
                    )

                    remaining_quantity = line.get(
                        "RemainingOpenQuantity"
                    )

                    if item_code not in item_summary:
                        item_summary[item_code] = {
                            "item_code": item_code,
                            "item_description": item_name,
                            "quotation_count": 0,
                            "ordered_quantity": 0,
                            "remaining_open_quantity": 0,
                            "quotation_value_by_currency": {},
                            "outstanding_value_by_currency": {}
                        }

                    item = item_summary[item_code]

                    item["quotation_count"] += 1
                    item["ordered_quantity"] += quantity

                    item["quotation_value_by_currency"][currency] = (
                        item["quotation_value_by_currency"].get(currency, 0)
                        + line_total
                    )

                    # ----------------------------------
                    # Outstanding quotation quantities
                    # ----------------------------------

                    if status == "bost_Open":

                        if remaining_quantity is None:
                            missing_remaining_quantity_lines += 1
                            continue

                        remaining_quantity = float(
                            remaining_quantity
                        )

                        item["remaining_open_quantity"] += (
                            remaining_quantity
                        )

                        outstanding_value = 0

                        if quantity > 0:
                            outstanding_value = (
                                line_total * remaining_quantity / quantity
                            )

                        currency_data[
                            "outstanding_open_line_value"
                        ] += outstanding_value

                        item["outstanding_value_by_currency"][currency] = (
                            item["outstanding_value_by_currency"].get(
                                currency, 0
                            ) + outstanding_value
                        )

                        customer["outstanding_value_by_currency"][currency] = (
                            customer["outstanding_value_by_currency"].get(
                                currency, 0
                            ) + outstanding_value
                        )

            if len(quotations) < page_size:
                break

            skip += page_size

        # ----------------------------------
        # Prepare response
        # ----------------------------------

        for currency_data in currency_summary.values():
            for key in (
                "total_quotation_value",
                "open_quotation_value",
                "outstanding_open_line_value"
            ):
                currency_data[key] = round(currency_data[key], 2)

        customer_analysis = list(customer_summary.values())

        item_analysis = list(item_summary.values())

        for customer in customer_analysis:
            customer["quotation_value_by_currency"] = [
                {
                    "currency": currency,
                    "value": round(value, 2)
                }
                for currency, value in
                customer["quotation_value_by_currency"].items()
            ]

            customer["outstanding_value_by_currency"] = [
                {
                    "currency": currency,
                    "value": round(value, 2)
                }
                for currency, value in
                customer["outstanding_value_by_currency"].items()
            ]

        for item in item_analysis:
            item["quotation_value_by_currency"] = [
                {
                    "currency": currency,
                    "value": round(value, 2)
                }
                for currency, value in
                item["quotation_value_by_currency"].items()
            ]

            item["outstanding_value_by_currency"] = [
                {
                    "currency": currency,
                    "value": round(value, 2)
                }
                for currency, value in
                item["outstanding_value_by_currency"].items()
            ]

        return {
            "filters": {
                "start_date": (
                    start_date.isoformat() if start_date else None
                ),
                "end_date": (
                    end_date.isoformat() if end_date else None
                )
            },
            "summary": {
                "total_quotations": total_quotations,
                "open_quotations": open_quotations,
                "closed_quotations": closed_quotations,
                "other_status_quotations": other_status_quotations,
                "cancelled_quotations_excluded": cancelled_count,
                "total_customers": len(customer_summary),
                "total_items": len(item_summary),
                "missing_remaining_quantity_lines": (
                    missing_remaining_quantity_lines
                ),
                "currencies": list(currency_summary.values())
            },
            "customer_analysis": customer_analysis,
            "item_analysis": item_analysis
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=f"SAP Service Layer error: {str(e)}"
        )

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Sales quotation analysis failed: {str(e)}"
        )

@router.get("/sales/analysis/quotation-conversion")
async def sales_analysis_quotation_conversion(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="start_date cannot be later than end_date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100

        # -----------------------------------------
        # Retrieve quotations
        # -----------------------------------------

        quotations = []
        skip = 0

        while True:
            response = await sap.get_sales_quotations_with_lines(
                top=page_size,
                skip=skip,
                start_date=start_date.isoformat() if start_date else None,
                end_date=end_date.isoformat() if end_date else None
            )

            batch = (
                response.get("value", [])
                if isinstance(response, dict)
                else response
            )

            if not batch:
                break

            quotations.extend(batch)

            if len(batch) < page_size:
                break

            skip += page_size

        quotation_map = {}
        quotation_lines = {}

        cancelled_quotations = 0

        for quotation in quotations:

            doc_entry = quotation.get("DocEntry")

            if doc_entry in quotation_map:
                continue

            cancelled = str(
                quotation.get("Cancelled", "N")
            ).lower()

            if cancelled in ("tyes", "yes", "true", "y"):
                cancelled_quotations += 1
                continue

            quotation_map[doc_entry] = quotation

            for line in quotation.get("DocumentLines", []):

                line_num = line.get("LineNum")

                key = (doc_entry, line_num)

                quotation_lines[key] = {
                    "quotation_doc_entry": doc_entry,
                    "quotation_doc_num": quotation.get("DocNum"),
                    "customer_code": quotation.get("CardCode"),
                    "customer_name": quotation.get("CardName"),
                    "item_code": line.get("ItemCode") or "Unknown",
                    "item_description": (
                        line.get("ItemDescription")
                        or line.get("ItemCode")
                        or "Unknown"
                    ),
                    "currency": quotation.get("DocCurrency") or "Unknown",
                    "quantity": float(line.get("Quantity") or 0),
                    "line_total": float(line.get("LineTotal") or 0),
                    "converted_quantity": 0.0,
                    "sales_order_numbers": set()
                }

        # -----------------------------------------
        # Retrieve Sales Orders
        # Do not apply quotation date filters here.
        # An order may have been created after the
        # quotation reporting period.
        # -----------------------------------------

        skip = 0
        processed_orders = set()

        while True:
            response = await sap.get_sales_orders_with_lines(
                top=page_size,
                skip=skip
            )

            batch = (
                response.get("value", [])
                if isinstance(response, dict)
                else response
            )

            if not batch:
                break

            for order in batch:

                order_entry = order.get("DocEntry")

                if order_entry in processed_orders:
                    continue

                processed_orders.add(order_entry)

                cancelled = str(
                    order.get("Cancelled", "N")
                ).lower()

                if cancelled in ("tyes", "yes", "true", "y"):
                    continue

                order_num = order.get("DocNum")

                for line in order.get("DocumentLines", []):

                    try:
                        base_type = int(line.get("BaseType"))
                        base_entry = int(line.get("BaseEntry"))
                        base_line = int(line.get("BaseLine"))
                    except (TypeError, ValueError):
                        continue

                    # Sales Quotation object type = 23
                    if base_type != 23:
                        continue

                    key = (base_entry, base_line)

                    if key not in quotation_lines:
                        continue

                    quotation_line = quotation_lines[key]

                    converted_qty = float(
                        line.get("Quantity") or 0
                    )

                    quotation_line["converted_quantity"] += (
                        converted_qty
                    )

                    quotation_line["sales_order_numbers"].add(
                        order_num
                    )

            if len(batch) < page_size:
                break

            skip += page_size

        # -----------------------------------------
        # Initialise analysis
        # -----------------------------------------

        total_quotations = len(quotation_map)

        converted_quotations = 0
        partially_converted_quotations = 0
        unconverted_quotations = 0

        total_conversion_value = {}
        customer_summary = {}
        item_summary = {}
        currency_summary = {}
        monthly_summary = {}

        # -----------------------------------------
        # Analyse quotation lines
        # -----------------------------------------

        quotation_results = {}

        for doc_entry, quotation in quotation_map.items():

            lines = [
                line for key, line in quotation_lines.items()
                if key[0] == doc_entry
            ]

            total_line_value = 0.0
            converted_line_value = 0.0
            outstanding_line_value = 0.0

            total_line_count = len(lines)
            converted_line_count = 0

            total_quantity = 0.0
            converted_quantity = 0.0

            order_numbers = set()

            for line in lines:

                quantity = line["quantity"]
                remaining_conversion = min(
                    max(line["converted_quantity"], 0),
                    max(quantity, 0)
                )

                line_value = line["line_total"]

                if quantity > 0:
                    conversion_ratio = (
                        remaining_conversion / quantity
                    )
                else:
                    conversion_ratio = 0.0

                converted_value = (
                    line_value * conversion_ratio
                )

                outstanding_value = (
                    line_value - converted_value
                )

                total_line_value += line_value
                converted_line_value += converted_value
                outstanding_line_value += outstanding_value

                total_quantity += quantity
                converted_quantity += remaining_conversion

                if remaining_conversion > 0:
                    converted_line_count += 1

                order_numbers.update(
                    line["sales_order_numbers"]
                )

                # Item analysis
                item_code = line["item_code"]
                currency = line["currency"]

                if item_code not in item_summary:
                    item_summary[item_code] = {
                        "item_code": item_code,
                        "item_description": line["item_description"],
                        "quotation_count": 0,
                        "converted_quantity": 0.0,
                        "quoted_quantity": 0.0,
                        "converted_value_by_currency": {},
                        "outstanding_value_by_currency": {}
                    }

                item = item_summary[item_code]

                item["quoted_quantity"] += quantity
                item["converted_quantity"] += remaining_conversion

                item["converted_value_by_currency"][currency] = (
                    item["converted_value_by_currency"].get(
                        currency, 0
                    ) + converted_value
                )

                item["outstanding_value_by_currency"][currency] = (
                    item["outstanding_value_by_currency"].get(
                        currency, 0
                    ) + outstanding_value
                )

            # -------------------------------------
            # Classify quotation
            # -------------------------------------

            if total_line_count == 0:
                classification = "unconverted"

            elif converted_line_value > 0:
                if all(
                    line["quantity"] <= 0
                    or line["converted_quantity"] >= line["quantity"]
                    for line in lines
                ):
                    classification = "converted"
                else:
                    classification = "partially_converted"

            else:
                classification = "unconverted"

            if classification == "converted":
                converted_quotations += 1

            elif classification == "partially_converted":
                partially_converted_quotations += 1

            else:
                unconverted_quotations += 1

            currency = quotation.get("DocCurrency") or "Unknown"

            # -------------------------------------
            # Currency analysis
            # -------------------------------------

            if currency not in currency_summary:
                currency_summary[currency] = {
                    "currency": currency,
                    "quotation_count": 0,
                    "converted_quotations": 0,
                    "partially_converted_quotations": 0,
                    "unconverted_quotations": 0,
                    "total_quotation_value": 0.0,
                    "converted_line_value": 0.0,
                    "outstanding_line_value": 0.0
                }

            curr = currency_summary[currency]

            curr["quotation_count"] += 1
            curr["total_quotation_value"] += float(
                quotation.get("DocTotal") or 0
            )

            curr["converted_line_value"] += converted_line_value
            curr["outstanding_line_value"] += outstanding_line_value

            if classification == "converted":
                curr["converted_quotations"] += 1

            elif classification == "partially_converted":
                curr["partially_converted_quotations"] += 1

            else:
                curr["unconverted_quotations"] += 1

            # -------------------------------------
            # Customer analysis
            # -------------------------------------

            card_code = quotation.get("CardCode") or "Unknown"
            card_name = quotation.get("CardName") or "Unknown"

            if card_code not in customer_summary:
                customer_summary[card_code] = {
                    "customer_code": card_code,
                    "customer_name": card_name,
                    "quotation_count": 0,
                    "converted_quotations": 0,
                    "partially_converted_quotations": 0,
                    "unconverted_quotations": 0,
                    "converted_value_by_currency": {},
                    "outstanding_value_by_currency": {}
                }

            customer = customer_summary[card_code]

            customer["quotation_count"] += 1

            if classification == "converted":
                customer["converted_quotations"] += 1

            elif classification == "partially_converted":
                customer["partially_converted_quotations"] += 1

            else:
                customer["unconverted_quotations"] += 1

            customer["converted_value_by_currency"][currency] = (
                customer["converted_value_by_currency"].get(
                    currency, 0
                ) + converted_line_value
            )

            customer["outstanding_value_by_currency"][currency] = (
                customer["outstanding_value_by_currency"].get(
                    currency, 0
                ) + outstanding_line_value
            )

            # -------------------------------------
            # Monthly conversion analysis
            # -------------------------------------

            quotation_date = str(
                quotation.get("DocDate", "")
            )

            month = quotation_date[:7] if quotation_date else "Unknown"

            if month not in monthly_summary:
                monthly_summary[month] = {
                    "month": month,
                    "quotation_count": 0,
                    "converted_quotations": 0,
                    "partially_converted_quotations": 0,
                    "unconverted_quotations": 0
                }

            monthly = monthly_summary[month]

            monthly["quotation_count"] += 1

            if classification == "converted":
                monthly["converted_quotations"] += 1

            elif classification == "partially_converted":
                monthly["partially_converted_quotations"] += 1

            else:
                monthly["unconverted_quotations"] += 1

            quotation_results[doc_entry] = {
                "quotation_number": quotation.get("DocNum"),
                "customer_code": card_code,
                "customer_name": card_name,
                "quotation_date": quotation_date,
                "currency": currency,
                "status": quotation.get("DocumentStatus"),
                "conversion_status": classification,
                "quotation_value": round(
                    float(quotation.get("DocTotal") or 0), 2
                ),
                "converted_line_value": round(
                    converted_line_value, 2
                ),
                "outstanding_line_value": round(
                    outstanding_line_value, 2
                ),
                "quoted_quantity": round(total_quantity, 4),
                "converted_quantity": round(converted_quantity, 4),
                "sales_order_numbers": sorted(order_numbers)
            }

        # -----------------------------------------
        # Finalise item quotation counts
        # -----------------------------------------

        for item in item_summary.values():
            item["quotation_count"] = sum(
                1 for quotation in quotation_results.values()
                if any(
                    line["item_code"] == item["item_code"]
                    for line in quotation_lines.values()
                    if line["quotation_doc_entry"] in quotation_map
                )
            )

        # -----------------------------------------
        # Format currency breakdowns
        # -----------------------------------------

        def format_currency_values(data):
            return [
                {
                    "currency": currency,
                    "value": round(value, 2)
                }
                for currency, value in data.items()
            ]

        for customer in customer_summary.values():
            customer["converted_value_by_currency"] = (
                format_currency_values(
                    customer["converted_value_by_currency"]
                )
            )

            customer["outstanding_value_by_currency"] = (
                format_currency_values(
                    customer["outstanding_value_by_currency"]
                )
            )

        for item in item_summary.values():
            item["converted_value_by_currency"] = (
                format_currency_values(
                    item["converted_value_by_currency"]
                )
            )

            item["outstanding_value_by_currency"] = (
                format_currency_values(
                    item["outstanding_value_by_currency"]
                )
            )

        for currency in currency_summary.values():
            for key in (
                "total_quotation_value",
                "converted_line_value",
                "outstanding_line_value"
            ):
                currency[key] = round(currency[key], 2)

        conversion_rate = (
            round(
                (converted_quotations / total_quotations) * 100,
                2
            )
            if total_quotations else 0
        )

        return {
            "filters": {
                "start_date": (
                    start_date.isoformat() if start_date else None
                ),
                "end_date": (
                    end_date.isoformat() if end_date else None
                )
            },
            "summary": {
                "total_quotations": total_quotations,
                "converted_quotations": converted_quotations,
                "partially_converted_quotations": (
                    partially_converted_quotations
                ),
                "unconverted_quotations": unconverted_quotations,
                "cancelled_quotations_excluded": cancelled_quotations,
                "conversion_rate": conversion_rate,
                "total_customers": len(customer_summary),
                "total_items": len(item_summary),
                "currencies": list(currency_summary.values())
            },
            "customer_analysis": list(customer_summary.values()),
            "item_analysis": list(item_summary.values()),
            "monthly_analysis": sorted(
                monthly_summary.values(),
                key=lambda x: x["month"]
            ),
            "quotation_details": list(quotation_results.values())
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=f"SAP Service Layer error: {str(e)}"
        )

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Sales quotation conversion analysis failed: {str(e)}"
        )

@router.get("/sales/analysis/deliveries")
async def sales_analysis_deliveries(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="start_date cannot be later than end_date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100
        skip = 0

        processed_deliveries = set()

        total_deliveries = 0
        open_deliveries = 0
        closed_deliveries = 0
        other_status_deliveries = 0
        cancelled_count = 0

        total_quantity = 0.0
        total_items_delivered = 0

        currency_summary = {}
        customer_summary = {}
        item_summary = {}
        monthly_summary = {}

        delivery_details = []

        while True:
            response = await sap.get_deliveries_with_lines(
                top=page_size,
                skip=skip,
                start_date=(
                    start_date.isoformat() if start_date else None
                ),
                end_date=(
                    end_date.isoformat() if end_date else None
                )
            )

            deliveries = (
                response.get("value", [])
                if isinstance(response, dict)
                else response
            )

            if not deliveries:
                break

            for delivery in deliveries:

                doc_entry = delivery.get("DocEntry")

                if doc_entry in processed_deliveries:
                    continue

                processed_deliveries.add(doc_entry)

                # ----------------------------------
                # Exclude cancelled deliveries
                # ----------------------------------

                cancelled = str(
                    delivery.get("Cancelled", "N")
                ).lower()

                if cancelled in ("tyes", "yes", "true", "y"):
                    cancelled_count += 1
                    continue

                total_deliveries += 1

                # ----------------------------------
                # Document status
                # ----------------------------------

                status = delivery.get("DocumentStatus")

                if status == "bost_Open":
                    open_deliveries += 1

                elif status == "bost_Close":
                    closed_deliveries += 1

                else:
                    other_status_deliveries += 1

                # ----------------------------------
                # Header information
                # ----------------------------------

                doc_num = delivery.get("DocNum")
                card_code = delivery.get("CardCode") or "Unknown"
                card_name = delivery.get("CardName") or "Unknown"

                currency = (
                    delivery.get("DocCurrency") or "Unknown"
                )

                doc_total = float(
                    delivery.get("DocTotal") or 0
                )

                delivery_date = str(
                    delivery.get("DocDate") or ""
                )

                month = (
                    delivery_date[:7]
                    if delivery_date
                    else "Unknown"
                )

                lines = delivery.get("DocumentLines", [])

                # ----------------------------------
                # Currency summary
                # ----------------------------------

                if currency not in currency_summary:
                    currency_summary[currency] = {
                        "currency": currency,
                        "delivery_count": 0,
                        "open_delivery_count": 0,
                        "closed_delivery_count": 0,
                        "total_delivery_value": 0.0
                    }

                currency_data = currency_summary[currency]

                currency_data["delivery_count"] += 1
                currency_data["total_delivery_value"] += doc_total

                if status == "bost_Open":
                    currency_data["open_delivery_count"] += 1

                elif status == "bost_Close":
                    currency_data["closed_delivery_count"] += 1

                # ----------------------------------
                # Customer summary
                # ----------------------------------

                if card_code not in customer_summary:
                    customer_summary[card_code] = {
                        "customer_code": card_code,
                        "customer_name": card_name,
                        "delivery_count": 0,
                        "total_delivery_value_by_currency": {},
                        "delivered_quantity": 0.0,
                        "items_delivered": set()
                    }

                customer = customer_summary[card_code]

                customer["delivery_count"] += 1

                customer["total_delivery_value_by_currency"][currency] = (
                    customer["total_delivery_value_by_currency"].get(
                        currency, 0
                    ) + doc_total
                )

                # ----------------------------------
                # Item analysis
                # ----------------------------------

                delivery_item_codes = set()
                delivery_quantity = 0.0
                delivery_line_value = 0.0

                source_orders = set()

                for line in lines:

                    item_code = line.get("ItemCode") or "Unknown"

                    item_name = (
                        line.get("ItemDescription") or item_code
                    )

                    quantity = float(
                        line.get("Quantity") or 0
                    )

                    line_total = float(
                        line.get("LineTotal") or 0
                    )

                    delivery_quantity += quantity
                    delivery_line_value += line_total

                    delivery_item_codes.add(item_code)

                    customer["delivered_quantity"] += quantity
                    customer["items_delivered"].add(item_code)

                    # ----------------------------------
                    # Item summary
                    # ----------------------------------

                    if item_code not in item_summary:
                        item_summary[item_code] = {
                            "item_code": item_code,
                            "item_description": item_name,
                            "delivery_count": 0,
                            "delivered_quantity": 0.0,
                            "delivery_value_by_currency": {},
                            "_delivery_entries": set()
                        }

                    item = item_summary[item_code]

                    item["delivered_quantity"] += quantity

                    item["delivery_value_by_currency"][currency] = (
                        item["delivery_value_by_currency"].get(
                            currency, 0
                        ) + line_total
                    )

                    item["_delivery_entries"].add(doc_entry)

                    # ----------------------------------
                    # Sales Order relationship
                    # ----------------------------------

                    try:
                        base_type = int(line.get("BaseType"))
                        base_entry = int(line.get("BaseEntry"))

                        if base_type == 17:
                            source_orders.add(base_entry)

                    except (TypeError, ValueError):
                        pass

                total_quantity += delivery_quantity
                total_items_delivered += len(delivery_item_codes)

                # ----------------------------------
                # Monthly analysis
                # ----------------------------------

                if month not in monthly_summary:
                    monthly_summary[month] = {
                        "month": month,
                        "delivery_count": 0,
                        "delivery_value_by_currency": {},
                        "delivered_quantity": 0.0
                    }

                monthly = monthly_summary[month]

                monthly["delivery_count"] += 1
                monthly["delivered_quantity"] += delivery_quantity

                monthly["delivery_value_by_currency"][currency] = (
                    monthly["delivery_value_by_currency"].get(
                        currency, 0
                    ) + doc_total
                )

                # ----------------------------------
                # Delivery details
                # ----------------------------------

                delivery_details.append({
                    "delivery_doc_entry": doc_entry,
                    "delivery_number": doc_num,
                    "delivery_date": delivery_date,
                    "customer_code": card_code,
                    "customer_name": card_name,
                    "currency": currency,
                    "delivery_value": round(doc_total, 2),
                    "delivery_line_value": round(
                        delivery_line_value, 2
                    ),
                    "delivered_quantity": round(
                        delivery_quantity, 4
                    ),
                    "distinct_items": len(delivery_item_codes),
                    "document_status": status,
                    "source_sales_order_doc_entries": sorted(
                        source_orders
                    )
                })

            if len(deliveries) < page_size:
                break

            skip += page_size

        # -----------------------------------------
        # Prepare currency summary
        # -----------------------------------------

        for currency in currency_summary.values():
            currency["total_delivery_value"] = round(
                currency["total_delivery_value"], 2
            )

        # -----------------------------------------
        # Prepare customer analysis
        # -----------------------------------------

        customer_analysis = []

        for customer in customer_summary.values():

            customer_analysis.append({
                "customer_code": customer["customer_code"],
                "customer_name": customer["customer_name"],
                "delivery_count": customer["delivery_count"],
                "delivered_quantity": round(
                    customer["delivered_quantity"], 4
                ),
                "total_items_delivered": len(
                    customer["items_delivered"]
                ),
                "total_delivery_value_by_currency": [
                    {
                        "currency": currency,
                        "value": round(value, 2)
                    }
                    for currency, value in
                    customer["total_delivery_value_by_currency"].items()
                ]
            })

        # -----------------------------------------
        # Prepare item analysis
        # -----------------------------------------

        item_analysis = []

        for item in item_summary.values():

            item_analysis.append({
                "item_code": item["item_code"],
                "item_description": item["item_description"],
                "delivery_count": len(
                    item["_delivery_entries"]
                ),
                "delivered_quantity": round(
                    item["delivered_quantity"], 4
                ),
                "delivery_value_by_currency": [
                    {
                        "currency": currency,
                        "value": round(value, 2)
                    }
                    for currency, value in
                    item["delivery_value_by_currency"].items()
                ]
            })

        # -----------------------------------------
        # Prepare monthly analysis
        # -----------------------------------------

        monthly_analysis = []

        for monthly in sorted(
            monthly_summary.values(),
            key=lambda x: x["month"]
        ):

            monthly_analysis.append({
                "month": monthly["month"],
                "delivery_count": monthly["delivery_count"],
                "delivered_quantity": round(
                    monthly["delivered_quantity"], 4
                ),
                "delivery_value_by_currency": [
                    {
                        "currency": currency,
                        "value": round(value, 2)
                    }
                    for currency, value in
                    monthly["delivery_value_by_currency"].items()
                ]
            })

        # -----------------------------------------
        # Final response
        # -----------------------------------------

        return {
            "filters": {
                "start_date": (
                    start_date.isoformat() if start_date else None
                ),
                "end_date": (
                    end_date.isoformat() if end_date else None
                )
            },
            "summary": {
                "total_deliveries": total_deliveries,
                "open_deliveries": open_deliveries,
                "closed_deliveries": closed_deliveries,
                "other_status_deliveries": other_status_deliveries,
                "cancelled_deliveries_excluded": cancelled_count,
                "total_customers": len(customer_summary),
                "total_items": len(item_summary),
                "total_delivered_quantity": round(
                    total_quantity, 4
                ),
                "total_distinct_items_delivered": (
                    total_items_delivered
                ),
                "currencies": list(currency_summary.values())
            },
            "customer_analysis": customer_analysis,
            "item_analysis": item_analysis,
            "monthly_analysis": monthly_analysis,
            "delivery_details": delivery_details
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=f"SAP Service Layer error: {str(e)}"
        )

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Sales delivery analysis failed: {str(e)}"
        )

@router.get("/sales/analysis/credit-memos")
async def sales_analysis_credit_memos(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="start_date cannot be later than end_date."
        )

    sap = get_sap_client(request)

    try:
        page_size = 100
        skip = 0

        processed_memos = set()

        total_credit_memos = 0
        cancelled_count = 0

        total_credited_quantity = 0.0
        total_items_credited = 0

        currency_summary = {}
        customer_summary = {}
        item_summary = {}
        monthly_summary = {}

        credit_memo_details = []

        while True:
            response = await sap.get_sales_credit_memos_with_lines(
                top=page_size,
                skip=skip,
                start_date=(
                    start_date.isoformat() if start_date else None
                ),
                end_date=(
                    end_date.isoformat() if end_date else None
                )
            )

            memos = (
                response.get("value", [])
                if isinstance(response, dict)
                else response
            )

            if not memos:
                break

            for memo in memos:

                doc_entry = memo.get("DocEntry")

                if doc_entry in processed_memos:
                    continue

                processed_memos.add(doc_entry)

                # ----------------------------------
                # Exclude cancelled credit memos
                # ----------------------------------

                cancelled = str(
                    memo.get("Cancelled", "N")
                ).lower()

                if cancelled in ("tyes", "yes", "true", "y"):
                    cancelled_count += 1
                    continue

                total_credit_memos += 1

                # ----------------------------------
                # Header information
                # ----------------------------------

                doc_num = memo.get("DocNum")

                card_code = memo.get("CardCode") or "Unknown"
                card_name = memo.get("CardName") or "Unknown"

                currency = (
                    memo.get("DocCurrency") or "Unknown"
                )

                doc_total = float(
                    memo.get("DocTotal") or 0
                )

                memo_date = str(
                    memo.get("DocDate") or ""
                )

                month = (
                    memo_date[:7]
                    if memo_date
                    else "Unknown"
                )

                lines = memo.get("DocumentLines", [])

                # ----------------------------------
                # Currency summary
                # ----------------------------------

                if currency not in currency_summary:
                    currency_summary[currency] = {
                        "currency": currency,
                        "credit_memo_count": 0,
                        "total_credit_value": 0.0
                    }

                currency_data = currency_summary[currency]

                currency_data["credit_memo_count"] += 1
                currency_data["total_credit_value"] += doc_total

                # ----------------------------------
                # Customer summary
                # ----------------------------------

                if card_code not in customer_summary:
                    customer_summary[card_code] = {
                        "customer_code": card_code,
                        "customer_name": card_name,
                        "credit_memo_count": 0,
                        "credited_quantity": 0.0,
                        "credit_value_by_currency": {},
                        "items_credited": set()
                    }

                customer = customer_summary[card_code]

                customer["credit_memo_count"] += 1

                customer["credit_value_by_currency"][currency] = (
                    customer["credit_value_by_currency"].get(
                        currency, 0
                    ) + doc_total
                )

                # ----------------------------------
                # Item analysis
                # ----------------------------------

                memo_item_codes = set()

                memo_quantity = 0.0
                memo_line_value = 0.0

                source_invoices = set()

                for line in lines:

                    item_code = line.get("ItemCode") or "Unknown"

                    item_name = (
                        line.get("ItemDescription") or item_code
                    )

                    quantity = float(
                        line.get("Quantity") or 0
                    )

                    line_total = float(
                        line.get("LineTotal") or 0
                    )

                    memo_quantity += quantity
                    memo_line_value += line_total

                    memo_item_codes.add(item_code)

                    customer["credited_quantity"] += quantity
                    customer["items_credited"].add(item_code)

                    # ----------------------------------
                    # Source document reference
                    # ----------------------------------

                    try:
                        base_type = int(line.get("BaseType"))
                        base_entry = int(line.get("BaseEntry"))

                        if base_type == 13:
                            source_invoices.add(base_entry)

                    except (TypeError, ValueError):
                        pass

                    # ----------------------------------
                    # Item summary
                    # ----------------------------------

                    if item_code not in item_summary:
                        item_summary[item_code] = {
                            "item_code": item_code,
                            "item_description": item_name,
                            "credit_memo_count": 0,
                            "credited_quantity": 0.0,
                            "credit_value_by_currency": {},
                            "_memo_entries": set()
                        }

                    item = item_summary[item_code]

                    item["credited_quantity"] += quantity

                    item["credit_value_by_currency"][currency] = (
                        item["credit_value_by_currency"].get(
                            currency, 0
                        ) + line_total
                    )

                    item["_memo_entries"].add(doc_entry)

                total_credited_quantity += memo_quantity
                total_items_credited += len(memo_item_codes)

                # ----------------------------------
                # Monthly summary
                # ----------------------------------

                if month not in monthly_summary:
                    monthly_summary[month] = {
                        "month": month,
                        "credit_memo_count": 0,
                        "credited_quantity": 0.0,
                        "credit_value_by_currency": {}
                    }

                monthly = monthly_summary[month]

                monthly["credit_memo_count"] += 1
                monthly["credited_quantity"] += memo_quantity

                monthly["credit_value_by_currency"][currency] = (
                    monthly["credit_value_by_currency"].get(
                        currency, 0
                    ) + doc_total
                )

                # ----------------------------------
                # Credit memo details
                # ----------------------------------

                credit_memo_details.append({
                    "doc_entry": doc_entry,
                    "doc_num": doc_num,
                    "doc_date": memo_date,
                    "customer_code": card_code,
                    "customer_name": card_name,
                    "currency": currency,
                    "credit_memo_value": round(doc_total, 2),
                    "credit_memo_line_value": round(
                        memo_line_value, 2
                    ),
                    "credited_quantity": round(
                        memo_quantity, 4
                    ),
                    "distinct_items": len(memo_item_codes),
                    "source_invoice_doc_entries": sorted(
                        source_invoices
                    )
                })

            if len(memos) < page_size:
                break

            skip += page_size

        # -----------------------------------------
        # Format currency summaries
        # -----------------------------------------

        for currency in currency_summary.values():
            currency["total_credit_value"] = round(
                currency["total_credit_value"], 2
            )

        # -----------------------------------------
        # Customer analysis
        # -----------------------------------------

        customer_analysis = []

        for customer in customer_summary.values():

            customer_analysis.append({
                "customer_code": customer["customer_code"],
                "customer_name": customer["customer_name"],
                "credit_memo_count": customer["credit_memo_count"],
                "credited_quantity": round(
                    customer["credited_quantity"], 4
                ),
                "total_items_credited": len(
                    customer["items_credited"]
                ),
                "credit_value_by_currency": [
                    {
                        "currency": currency,
                        "value": round(value, 2)
                    }
                    for currency, value in
                    customer["credit_value_by_currency"].items()
                ]
            })

        # -----------------------------------------
        # Item analysis
        # -----------------------------------------

        item_analysis = []

        for item in item_summary.values():

            item_analysis.append({
                "item_code": item["item_code"],
                "item_description": item["item_description"],
                "credit_memo_count": len(
                    item["_memo_entries"]
                ),
                "credited_quantity": round(
                    item["credited_quantity"], 4
                ),
                "credit_value_by_currency": [
                    {
                        "currency": currency,
                        "value": round(value, 2)
                    }
                    for currency, value in
                    item["credit_value_by_currency"].items()
                ]
            })

        # -----------------------------------------
        # Monthly analysis
        # -----------------------------------------

        monthly_analysis = []

        for monthly in sorted(
            monthly_summary.values(),
            key=lambda x: x["month"]
        ):

            monthly_analysis.append({
                "month": monthly["month"],
                "credit_memo_count": monthly["credit_memo_count"],
                "credited_quantity": round(
                    monthly["credited_quantity"], 4
                ),
                "credit_value_by_currency": [
                    {
                        "currency": currency,
                        "value": round(value, 2)
                    }
                    for currency, value in
                    monthly["credit_value_by_currency"].items()
                ]
            })

        # -----------------------------------------
        # Final response
        # -----------------------------------------

        return {
            "filters": {
                "start_date": (
                    start_date.isoformat() if start_date else None
                ),
                "end_date": (
                    end_date.isoformat() if end_date else None
                )
            },
            "summary": {
                "total_credit_memos": total_credit_memos,
                "cancelled_credit_memos_excluded": cancelled_count,
                "total_customers": len(customer_summary),
                "total_items": len(item_summary),
                "total_credited_quantity": round(
                    total_credited_quantity, 4
                ),
                "total_distinct_items_credited": total_items_credited,
                "currencies": list(currency_summary.values())
            },
            "customer_analysis": customer_analysis,
            "item_analysis": item_analysis,
            "monthly_analysis": monthly_analysis,
            "credit_memo_details": credit_memo_details
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=f"SAP Service Layer error: {str(e)}"
        )

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Sales credit memo analysis failed: {str(e)}"
        )

@router.get("/sales/analysis/returns")
async def get_sales_returns_analysis(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="start_date cannot be later than end_date."
        )

    sap = get_sap_client(request)

    try:
        all_returns = []
        page_size = 100
        skip = 0

        while True:
            response = await sap.get_sales_returns_with_lines(
                top=page_size,
                skip=skip,
                start_date=start_date.isoformat() if start_date else None,
                end_date=end_date.isoformat() if end_date else None
            )

            batch = (
                response.get("value", [])
                if isinstance(response, dict)
                else response
            )

            if not batch:
                break

            all_returns.extend(batch)

            if len(batch) < page_size:
                break

            skip += page_size

        valid_returns = [
            doc for doc in all_returns
            if str(doc.get("Cancelled", "N")).lower()
            not in ("yes", "true", "t", "y")
        ]

        total_returns = len(valid_returns)
        total_return_value = 0.0
        currency_totals = {}
        customer_analysis = {}
        item_analysis = {}
        monthly_analysis = {}
        return_details = []

        total_lines = 0
        total_returned_quantity = 0.0
        source_documents = {}

        for doc in valid_returns:
            doc_entry = doc.get("DocEntry")
            doc_num = doc.get("DocNum")
            doc_date = doc.get("DocDate")
            card_code = doc.get("CardCode")
            card_name = doc.get("CardName")
            currency = doc.get("DocCurrency") or "Unknown"
            doc_total = float(doc.get("DocTotal") or 0)

            total_return_value += doc_total

            currency_totals[currency] = (
                currency_totals.get(currency, 0.0) + doc_total
            )

            customer_key = card_code or "Unknown"

            if customer_key not in customer_analysis:
                customer_analysis[customer_key] = {
                    "customer_code": card_code,
                    "customer_name": card_name,
                    "return_count": 0,
                    "total_return_value": 0.0,
                    "currency": currency,
                    "returned_quantity": 0.0
                }

            customer_analysis[customer_key]["return_count"] += 1
            customer_analysis[customer_key]["total_return_value"] += doc_total

            month = str(doc_date)[:7] if doc_date else "Unknown"

            if month not in monthly_analysis:
                monthly_analysis[month] = {
                    "month": month,
                    "return_count": 0,
                    "total_return_value": 0.0
                }

            monthly_analysis[month]["return_count"] += 1
            monthly_analysis[month]["total_return_value"] += doc_total

            document_lines = doc.get("DocumentLines", [])

            for line in document_lines:
                total_lines += 1

                item_code = line.get("ItemCode") or "Unknown"
                item_description = (
                    line.get("ItemDescription")
                    or line.get("Dscription")
                    or item_code
                )

                quantity = float(line.get("Quantity") or 0)
                line_total = float(line.get("LineTotal") or 0)

                total_returned_quantity += quantity
                customer_analysis[customer_key]["returned_quantity"] += quantity

                if item_code not in item_analysis:
                    item_analysis[item_code] = {
                        "item_code": item_code,
                        "item_description": item_description,
                        "return_line_count": 0,
                        "returned_quantity": 0.0,
                        "total_return_value": 0.0
                    }

                item_analysis[item_code]["return_line_count"] += 1
                item_analysis[item_code]["returned_quantity"] += quantity
                item_analysis[item_code]["total_return_value"] += line_total

                base_type = line.get("BaseType")
                base_entry = line.get("BaseEntry")

                if base_entry is not None:
                    source_key = f"{base_type}:{base_entry}"

                    if source_key not in source_documents:
                        source_documents[source_key] = {
                            "base_type": base_type,
                            "base_entry": base_entry,
                            "return_count": 0
                        }

                    source_documents[source_key]["return_count"] += 1

            return_details.append({
                "doc_entry": doc_entry,
                "doc_num": doc_num,
                "doc_date": doc_date,
                "customer_code": card_code,
                "customer_name": card_name,
                "currency": currency,
                "return_value": doc_total,
                "line_count": len(document_lines)
            })

        return {
            "summary": {
                "total_returns": total_returns,
                "total_return_value": round(total_return_value, 2),
                "total_return_lines": total_lines,
                "total_returned_quantity": round(total_returned_quantity, 2),
                "currency_totals": {
                    currency: round(value, 2)
                    for currency, value in currency_totals.items()
                },
                "source_document_count": len(source_documents)
            },
            "customer_analysis": sorted(
                customer_analysis.values(),
                key=lambda x: x["total_return_value"],
                reverse=True
            ),
            "item_analysis": sorted(
                item_analysis.values(),
                key=lambda x: x["total_return_value"],
                reverse=True
            ),
            "monthly_analysis": sorted(
                monthly_analysis.values(),
                key=lambda x: x["month"]
            ),
            "source_documents": list(source_documents.values()),
            "return_details": return_details
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=f"SAP Service Layer error: {str(e)}"
        )

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Sales returns analysis failed: {str(e)}"
        )



#PURCHASE

# ==========================================
# PROCUREMENT DOCUMENT ENDPOINTS
# ==========================================


@router.get("/purchases/requests")
async def get_purchase_requests(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    supplier_code: str | None = Query(
        default=None, min_length=1, max_length=50
    ),
    status: Literal["all", "open", "closed"] = Query(default="all"),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    return await _get_purchase_route(
        request,
        "get_purchase_requests",
        "requests",
        top, skip, supplier_code, status, start_date, end_date
    )


@router.get("/purchases/quotations")
async def get_purchase_quotations(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    supplier_code: str | None = Query(
        default=None, min_length=1, max_length=50
    ),
    status: Literal["all", "open", "closed"] = Query(default="all"),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    return await _get_purchase_route(
        request,
        "get_purchase_quotations",
        "quotations",
        top, skip, supplier_code, status, start_date, end_date
    )


@router.get("/purchases/orders")
async def get_purchase_orders(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    supplier_code: str | None = Query(
        default=None, min_length=1, max_length=50
    ),
    status: Literal["all", "open", "closed"] = Query(default="all"),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    return await _get_purchase_route(
        request,
        "get_purchase_orders",
        "orders",
        top, skip, supplier_code, status, start_date, end_date
    )


@router.get("/purchases/goods-receipts")
async def get_purchase_goods_receipts(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    supplier_code: str | None = Query(
        default=None, min_length=1, max_length=50
    ),
    status: Literal["all", "open", "closed"] = Query(default="all"),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    return await _get_purchase_route(
        request,
        "get_goods_receipts",
        "goods_receipts",
        top, skip, supplier_code, status, start_date, end_date
    )


@router.get("/purchases/goods-returns")
async def get_purchase_goods_returns(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    supplier_code: str | None = Query(
        default=None, min_length=1, max_length=50
    ),
    status: Literal["all", "open", "closed"] = Query(default="all"),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    return await _get_purchase_route(
        request,
        "get_goods_returns",
        "goods_returns",
        top, skip, supplier_code, status, start_date, end_date
    )


@router.get("/purchases/invoices")
async def get_purchase_invoices(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    supplier_code: str | None = Query(
        default=None, min_length=1, max_length=50
    ),
    status: Literal["all", "open", "closed"] = Query(default="all"),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    return await _get_purchase_route(
        request,
        "get_purchase_invoices",
        "invoices",
        top, skip, supplier_code, status, start_date, end_date
    )


@router.get("/purchases/credit-memos")
async def get_purchase_credit_memos(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    supplier_code: str | None = Query(
        default=None, min_length=1, max_length=50
    ),
    status: Literal["all", "open", "closed"] = Query(default="all"),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    return await _get_purchase_route(
        request,
        "get_purchase_credit_memos",
        "credit_memos",
        top, skip, supplier_code, status, start_date, end_date
    )


@router.get("/purchases/down-payments")
async def get_purchase_down_payments(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    supplier_code: str | None = Query(
        default=None, min_length=1, max_length=50
    ),
    status: Literal["all", "open", "closed"] = Query(default="all"),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    return await _get_purchase_route(
        request,
        "get_purchase_down_payments",
        "down_payments",
        top, skip, supplier_code, status, start_date, end_date
    )
@router.get("/purchases/analysis/by-supplier")
async def get_purchase_analysis_by_supplier(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        invoices = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_invoices",
            start_date,
            end_date
        )

        supplier_summary = {}

        total_invoiced = 0.0
        total_paid = 0.0
        total_outstanding = 0.0

        for invoice in invoices:
            card_code = invoice.get("CardCode")

            if not card_code:
                continue

            invoice_total = _purchase_float(
                invoice.get("DocTotal")
            )

            paid = _purchase_float(
                invoice.get("PaidToDate")
            )

            outstanding = invoice_total - paid

            if card_code not in supplier_summary:
                supplier_summary[card_code] = {
                    "supplier_code": card_code,
                    "supplier_name": invoice.get("CardName"),
                    "invoice_count": 0,
                    "total_invoiced_lc": 0.0,
                    "total_paid_lc": 0.0,
                    "total_outstanding_lc": 0.0,
                    "document_currencies": set()
                }

            supplier = supplier_summary[card_code]

            supplier["invoice_count"] += 1
            supplier["total_invoiced_lc"] += invoice_total
            supplier["total_paid_lc"] += paid
            supplier["total_outstanding_lc"] += outstanding

            currency = invoice.get("DocCurrency")

            if currency:
                supplier["document_currencies"].add(currency)

            total_invoiced += invoice_total
            total_paid += paid
            total_outstanding += outstanding

        suppliers = []

        for supplier in supplier_summary.values():
            supplier["average_invoice_value_lc"] = (
                supplier["total_invoiced_lc"]
                / supplier["invoice_count"]
                if supplier["invoice_count"] else 0
            )

            supplier["document_currencies"] = sorted(
                supplier["document_currencies"]
            )

            suppliers.append(supplier)

        suppliers.sort(
            key=lambda x: x["total_invoiced_lc"],
            reverse=True
        )

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": {
                "total_suppliers": len(suppliers),
                "total_invoices": len(invoices),
                "total_invoiced_lc": total_invoiced,
                "total_paid_lc": total_paid,
                "total_outstanding_lc": total_outstanding
            },
            "suppliers": suppliers
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE BY SUPPLIER ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))
@router.get("/purchases/analysis/by-item")
async def get_purchase_analysis_by_item(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        invoices = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_invoices_with_lines",
            start_date,
            end_date
        )

        item_summary = {}
        total_quantity = 0.0
        total_cost = 0.0

        for invoice in invoices:
            doc_entry = invoice.get("DocEntry")

            for line in invoice.get("DocumentLines", []):
                item_code = line.get("ItemCode")

                if not item_code:
                    continue

                quantity = _purchase_float(
                    line.get("Quantity")
                )

                line_total = _purchase_float(
                    line.get("LineTotal")
                )

                if item_code not in item_summary:
                    item_summary[item_code] = {
                        "item_code": item_code,
                        "item_name": line.get("ItemDescription"),
                        "invoice_count": 0,
                        "total_quantity_purchased": 0.0,
                        "total_purchase_cost_lc": 0.0,
                        "document_currencies": set(),
                        "invoice_entries": set()
                    }

                item = item_summary[item_code]

                item["total_quantity_purchased"] += quantity
                item["total_purchase_cost_lc"] += line_total

                if doc_entry not in item["invoice_entries"]:
                    item["invoice_entries"].add(doc_entry)
                    item["invoice_count"] += 1

                currency = invoice.get("DocCurrency")

                if currency:
                    item["document_currencies"].add(currency)

                total_quantity += quantity
                total_cost += line_total

        items = []

        for item in item_summary.values():
            item["average_purchase_cost_per_invoice_lc"] = (
                item["total_purchase_cost_lc"]
                / item["invoice_count"]
                if item["invoice_count"] else 0
            )

            item["document_currencies"] = sorted(
                item["document_currencies"]
            )

            item.pop("invoice_entries")

            items.append(item)

        items.sort(
            key=lambda x: x["total_purchase_cost_lc"],
            reverse=True
        )

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": {
                "total_items": len(items),
                "total_invoices": len(invoices),
                "total_quantity_purchased": total_quantity,
                "total_purchase_cost_lc": total_cost
            },
            "items": items
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE BY ITEM ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))

@router.get("/purchases/analysis/trends-by-date")
async def get_purchase_analysis_trends_by_date(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        invoices = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_invoices",
            start_date,
            end_date
        )

        daily_summary = {}

        total_value = 0.0

        for invoice in invoices:
            doc_date = invoice.get("DocDate")

            if not doc_date:
                continue

            value = _purchase_float(
                invoice.get("DocTotal")
            )

            if doc_date not in daily_summary:
                daily_summary[doc_date] = {
                    "date": doc_date,
                    "invoice_count": 0,
                    "total_purchase_value_lc": 0.0
                }

            daily_summary[doc_date]["invoice_count"] += 1
            daily_summary[doc_date]["total_purchase_value_lc"] += value

            total_value += value

        trends = sorted(
            daily_summary.values(),
            key=lambda x: x["date"]
        )

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": {
                "total_invoices": len(invoices),
                "total_purchase_value_lc": total_value,
                "total_days_with_purchases": len(trends)
            },
            "trends": trends
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE TRENDS ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))        
@router.get("/purchases/analysis/by-employee")
async def get_purchase_analysis_by_employee(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        orders = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_orders",
            start_date,
            end_date
        )

        employee_summary = {}

        for order in orders:
            employee_code = order.get("SalesPersonCode")

            if employee_code is None:
                employee_code = "Unassigned"

            if employee_code not in employee_summary:
                employee_summary[employee_code] = {
                    "employee_code": employee_code,
                    "order_count": 0,
                    "total_order_value_lc": 0.0,
                    "document_currencies": set()
                }

            employee = employee_summary[employee_code]

            employee["order_count"] += 1
            employee["total_order_value_lc"] += _purchase_float(
                order.get("DocTotal")
            )

            currency = order.get("DocCurrency")

            if currency:
                employee["document_currencies"].add(currency)

        employees = []

        for employee in employee_summary.values():
            employee["document_currencies"] = sorted(
                employee["document_currencies"]
            )

            employees.append(employee)

        employees.sort(
            key=lambda x: x["total_order_value_lc"],
            reverse=True
        )

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": {
                "total_employees": len(employees),
                "total_orders": len(orders),
                "total_order_value_lc": sum(
                    x["total_order_value_lc"] for x in employees
                )
            },
            "employees": employees
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE BY EMPLOYEE ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))
@router.get("/purchases/analysis/by-item-group")
async def get_purchase_analysis_by_item_group(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        invoices = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_invoices_with_lines",
            start_date,
            end_date
        )

        item_groups = {}
        skip = 0
        page_size = 100

        while True:
            result = await sap.get(
                "Items",
                params={
                    "$select": "ItemCode,ItemsGroupCode",
                    "$top": page_size,
                    "$skip": skip
                }
            )

            items = result.get("value", [])

            for item in items:
                item_groups[item.get("ItemCode")] = item.get(
                    "ItemsGroupCode"
                )

            if len(items) < page_size:
                break

            skip += page_size

        group_summary = {}

        for invoice in invoices:
            for line in invoice.get("DocumentLines", []):
                item_code = line.get("ItemCode")

                if not item_code:
                    continue

                group_code = item_groups.get(item_code, "Unknown")

                if group_code not in group_summary:
                    group_summary[group_code] = {
                        "item_group_code": group_code,
                        "total_quantity_purchased": 0.0,
                        "total_purchase_cost_lc": 0.0,
                        "items": set()
                    }

                group = group_summary[group_code]

                group["total_quantity_purchased"] += _purchase_float(
                    line.get("Quantity")
                )

                group["total_purchase_cost_lc"] += _purchase_float(
                    line.get("LineTotal")
                )

                group["items"].add(item_code)

        groups = []

        for group in group_summary.values():
            group["total_items"] = len(group["items"])
            group["items"] = sorted(group["items"])
            groups.append(group)

        groups.sort(
            key=lambda x: x["total_purchase_cost_lc"],
            reverse=True
        )

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": {
                "total_item_groups": len(groups),
                "total_purchase_cost_lc": sum(
                    x["total_purchase_cost_lc"] for x in groups
                )
            },
            "item_groups": groups
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE BY ITEM GROUP ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))
@router.get("/purchases/analysis/by-warehouse")
async def get_purchase_analysis_by_warehouse(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        receipts = await _fetch_all_purchase_documents(
            sap,
            "get_goods_receipts_with_lines",
            start_date,
            end_date
        )

        warehouse_summary = {}

        for receipt in receipts:
            for line in receipt.get("DocumentLines", []):
                warehouse_code = line.get("WarehouseCode")

                if not warehouse_code:
                    warehouse_code = "Unknown"

                if warehouse_code not in warehouse_summary:
                    warehouse_summary[warehouse_code] = {
                        "warehouse_code": warehouse_code,
                        "receipt_count": 0,
                        "total_quantity_received": 0.0,
                        "total_received_value_lc": 0.0,
                        "items": set(),
                        "receipt_entries": set()
                    }

                warehouse = warehouse_summary[warehouse_code]

                warehouse["total_quantity_received"] += _purchase_float(
                    line.get("Quantity")
                )

                warehouse["total_received_value_lc"] += _purchase_float(
                    line.get("LineTotal")
                )

                item_code = line.get("ItemCode")

                if item_code:
                    warehouse["items"].add(item_code)

                doc_entry = receipt.get("DocEntry")

                if doc_entry not in warehouse["receipt_entries"]:
                    warehouse["receipt_entries"].add(doc_entry)
                    warehouse["receipt_count"] += 1

        warehouses = []

        for warehouse in warehouse_summary.values():
            warehouse["total_items"] = len(warehouse["items"])
            warehouse["items"] = sorted(warehouse["items"])
            warehouse.pop("receipt_entries")

            warehouses.append(warehouse)

        warehouses.sort(
            key=lambda x: x["total_received_value_lc"],
            reverse=True
        )

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": {
                "total_warehouses": len(warehouses),
                "total_goods_receipts": len(receipts),
                "total_received_value_lc": sum(
                    x["total_received_value_lc"] for x in warehouses
                )
            },
            "warehouses": warehouses
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE BY WAREHOUSE ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))
@router.get("/purchases/analysis/by-document-status")
async def get_purchase_analysis_by_document_status(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        orders = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_orders",
            start_date,
            end_date
        )

        status_summary = {}

        for order in orders:
            status = order.get("DocumentStatus", "Unknown")

            if status not in status_summary:
                status_summary[status] = {
                    "document_status": status,
                    "order_count": 0,
                    "total_order_value_lc": 0.0
                }

            status_summary[status]["order_count"] += 1

            status_summary[status]["total_order_value_lc"] += (
                _purchase_float(order.get("DocTotal"))
            )

        statuses = list(status_summary.values())

        statuses.sort(
            key=lambda x: x["total_order_value_lc"],
            reverse=True
        )

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": {
                "total_orders": len(orders),
                "total_statuses": len(statuses),
                "total_order_value_lc": sum(
                    x["total_order_value_lc"] for x in statuses
                )
            },
            "statuses": statuses
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE DOCUMENT STATUS ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))
@router.get("/purchases/analysis/by-payment-status")
async def get_purchase_analysis_by_payment_status(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        invoices = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_invoices",
            start_date,
            end_date
        )

        payment_summary = {
            "paid": {
                "invoice_count": 0,
                "total_value_lc": 0.0
            },
            "partially_paid": {
                "invoice_count": 0,
                "total_value_lc": 0.0
            },
            "unpaid": {
                "invoice_count": 0,
                "total_value_lc": 0.0
            }
        }

        total_invoiced = 0.0
        total_paid = 0.0
        total_outstanding = 0.0

        for invoice in invoices:
            total = _purchase_float(invoice.get("DocTotal"))
            paid = _purchase_float(invoice.get("PaidToDate"))

            outstanding = max(total - paid, 0)

            total_invoiced += total
            total_paid += paid
            total_outstanding += outstanding

            if outstanding <= 0:
                status = "paid"
            elif paid > 0:
                status = "partially_paid"
            else:
                status = "unpaid"

            payment_summary[status]["invoice_count"] += 1
            payment_summary[status]["total_value_lc"] += total

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": {
                "total_invoices": len(invoices),
                "total_invoiced_lc": total_invoiced,
                "total_paid_lc": total_paid,
                "total_outstanding_lc": total_outstanding
            },
            "payment_status": payment_summary
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE PAYMENT STATUS ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))
@router.get("/purchases/analysis/orders")
async def get_purchase_orders_analysis(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        orders = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_orders",
            start_date,
            end_date
        )

        summary = _purchase_document_summary(orders)

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": summary,
            "orders": orders
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE ORDERS ANALYSIS ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))
@router.get("/purchases/analysis/quotations")
async def get_purchase_quotations_analysis(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        quotations = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_quotations",
            start_date,
            end_date
        )

        summary = _purchase_document_summary(quotations)

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": summary,
            "quotations": quotations
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE QUOTATIONS ANALYSIS ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))
@router.get("/purchases/analysis/quotation-conversion")
async def get_purchase_quotation_conversion_analysis(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        quotations = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_quotations",
            start_date,
            end_date
        )

        orders = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_orders_with_lines",
            start_date,
            end_date
        )

        converted_entries = set()

        for order in orders:
            for line in order.get("DocumentLines", []):
                base_type = line.get("BaseType")
                base_entry = line.get("BaseEntry")

                if (
                    str(base_type) == "540000006"
                    and base_entry is not None
                ):
                    converted_entries.add(base_entry)

        converted = [
            quotation
            for quotation in quotations
            if quotation.get("DocEntry") in converted_entries
        ]

        quotation_count = len(quotations)
        converted_count = len(converted)

        conversion_rate = (
            converted_count / quotation_count * 100
            if quotation_count else 0
        )

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": {
                "total_quotations": quotation_count,
                "converted_quotations": converted_count,
                "unconverted_quotations": (
                    quotation_count - converted_count
                ),
                "conversion_rate_percent": conversion_rate
            },
            "converted_quotations": converted
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE QUOTATION CONVERSION ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))
@router.get("/purchases/analysis/goods-receipts")
async def get_purchase_goods_receipts_analysis(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        receipts = await _fetch_all_purchase_documents(
            sap,
            "get_goods_receipts",
            start_date,
            end_date
        )

        summary = _purchase_document_summary(receipts)

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": summary,
            "goods_receipts": receipts
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE GOODS RECEIPTS ANALYSIS ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))
@router.get("/purchases/analysis/invoices")
async def get_purchase_invoices_analysis(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        invoices = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_invoices",
            start_date,
            end_date
        )

        summary = _purchase_document_summary(invoices)

        summary["total_paid_lc"] = sum(
            _purchase_float(invoice.get("PaidToDate"))
            for invoice in invoices
        )

        summary["total_outstanding_lc"] = sum(
            max(
                _purchase_float(invoice.get("DocTotal"))
                - _purchase_float(invoice.get("PaidToDate")),
                0
            )
            for invoice in invoices
        )

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": summary,
            "invoices": invoices
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE INVOICES ANALYSIS ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))
@router.get("/purchases/analysis/returns")
async def get_purchase_returns_analysis(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        returns = await _fetch_all_purchase_documents(
            sap,
            "get_goods_returns",
            start_date,
            end_date
        )

        summary = _purchase_document_summary(returns)

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": summary,
            "returns": returns
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE RETURNS ANALYSIS ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))
@router.get("/purchases/analysis/by-cost")
async def get_purchase_analysis_by_cost(
    request: Request,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    _validate_purchase_dates(start_date, end_date)

    sap = get_sap_client(request)

    try:
        invoices = await _fetch_all_purchase_documents(
            sap,
            "get_purchase_invoices_with_lines",
            start_date,
            end_date
        )

        cost_summary = {}

        total_cost = 0.0
        total_quantity = 0.0

        for invoice in invoices:
            card_code = invoice.get("CardCode")
            card_name = invoice.get("CardName")

            for line in invoice.get("DocumentLines", []):
                item_code = line.get("ItemCode")

                if not item_code:
                    continue

                line_total = _purchase_float(
                    line.get("LineTotal")
                )

                quantity = _purchase_float(
                    line.get("Quantity")
                )

                key = (item_code, card_code)

                if key not in cost_summary:
                    cost_summary[key] = {
                        "item_code": item_code,
                        "item_name": line.get("ItemDescription"),
                        "supplier_code": card_code,
                        "supplier_name": card_name,
                        "total_quantity_purchased": 0.0,
                        "total_purchase_cost_lc": 0.0,
                        "invoice_count": 0,
                        "invoice_entries": set()
                    }

                item = cost_summary[key]

                item["total_quantity_purchased"] += quantity
                item["total_purchase_cost_lc"] += line_total

                doc_entry = invoice.get("DocEntry")

                if doc_entry not in item["invoice_entries"]:
                    item["invoice_entries"].add(doc_entry)
                    item["invoice_count"] += 1

                total_cost += line_total
                total_quantity += quantity

        costs = []

        for item in cost_summary.values():
            item["average_unit_purchase_cost_lc"] = (
                item["total_purchase_cost_lc"]
                / item["total_quantity_purchased"]
                if item["total_quantity_purchased"] else 0
            )

            item.pop("invoice_entries")
            costs.append(item)

        costs.sort(
            key=lambda x: x["total_purchase_cost_lc"],
            reverse=True
        )

        return {
            "period": _purchase_period(start_date, end_date),
            "summary": {
                "total_items_and_suppliers": len(costs),
                "total_invoices": len(invoices),
                "total_quantity_purchased": total_quantity,
                "total_purchase_cost_lc": total_cost
            },
            "cost_analysis": costs
        }

    except SAPServiceLayerError as e:
        print("SAP PURCHASE COST ANALYSIS ERROR:", repr(e))
        raise HTTPException(status_code=502, detail=str(e))   
# ==========================================
# FINANCE DOCUMENT ROUTES
# ==========================================

@router.get("/finance/journal-entries")
async def get_journal_entries(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be later than end date."
        )

    return await _get_finance_documents(
        request=request,
        method_name="get_journal_entries",
        response_key="journal_entries",
        top=top,
        skip=skip,
        start_date=start_date,
        end_date=end_date
    )


@router.get("/finance/incoming-payments")
async def get_incoming_payments(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    customer_code: str | None = Query(default=None, min_length=1, max_length=50),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be later than end date."
        )

    return await _get_finance_documents(
        request=request,
        method_name="get_incoming_payments",
        response_key="incoming_payments",
        top=top,
        skip=skip,
        start_date=start_date,
        end_date=end_date,
        customer_code=customer_code
    )


@router.get("/finance/outgoing-payments")
async def get_outgoing_payments(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    supplier_code: str | None = Query(default=None, min_length=1, max_length=50),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be later than end date."
        )

    return await _get_finance_documents(
        request=request,
        method_name="get_outgoing_payments",
        response_key="outgoing_payments",
        top=top,
        skip=skip,
        start_date=start_date,
        end_date=end_date,
        supplier_code=supplier_code
    )


@router.get("/finance/chart-of-accounts")
async def get_chart_of_accounts(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    account_code: str | None = Query(default=None, min_length=1, max_length=50)
):
    sap = get_sap_client(request)

    try:
        result = await sap.get_chart_of_accounts(
            top=top,
            skip=skip,
            account_code=account_code
        )

        accounts = result.get("value", [])

        return {
            "count": len(accounts),
            "items_retrieved": len(accounts),
            "top": top,
            "skip": skip,
            "has_more": len(accounts) == top,
            "next_skip": (
                skip + top if len(accounts) == top else None
            ),
            "accounts": accounts
        }

    except SAPServiceLayerError as e:
        raise HTTPException(
            status_code=502,
            detail=str(e)
        )


@router.get("/finance/account-balance")
async def get_account_balance(
    request: Request,
    account_code: str = Query(
        ...,
        min_length=1,
        max_length=50
    )
):
    return await _get_finance_account_balance(
        request=request,
        account_code=account_code
    )


@router.get("/finance/internal-reconciliations")
async def get_internal_reconciliations(
    request: Request,
    top: int = Query(default=10, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None)
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be later than end date."
        )

    return await _get_finance_documents(
        request=request,
        method_name="get_internal_reconciliations",
        response_key="internal_reconciliations",
        top=top,
        skip=skip,
        start_date=start_date,
        end_date=end_date
    )                                                                                             