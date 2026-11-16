"""Friendly, discoverable list endpoints (one per catalog entity).

Each is a thin wrapper over query_service.list_records, so behaviour,
validation and response shape are identical to /api/sap/records/{slug}.
"""
from datetime import date

from fastapi import APIRouter, Query, Request

from app.api.deps import get_sap_client
from app.services import query_service

router = APIRouter(prefix="/api/sap")

# (path, catalog slug, tag)
LIST_ROUTES = [
    # Sales documents not covered elsewhere
    ("/sales/credit-memos", "sales-credit-memos", "Sales"),
    ("/sales/returns", "sales-returns", "Sales"),
    ("/sales/down-payments", "sales-down-payments", "Sales"),
    ("/drafts", "drafts", "Sales"),

    # Inventory
    ("/inventory/transfers", "stock-transfers", "Inventory"),
    ("/inventory/transfer-requests", "stock-transfer-requests", "Inventory"),
    ("/inventory/goods-receipts", "goods-receipts", "Inventory"),
    ("/inventory/goods-issues", "goods-issues", "Inventory"),
    ("/inventory/postings", "inventory-postings", "Inventory"),
    ("/inventory/countings", "inventory-countings", "Inventory"),
    ("/inventory/bin-locations", "bin-locations", "Inventory"),
    ("/inventory/pick-lists", "pick-lists", "Inventory"),

    # Production
    ("/production/orders", "production-orders", "Production"),
    ("/production/bill-of-materials", "bill-of-materials", "Production"),

    # Finance
    ("/finance/deposits", "deposits", "Finance"),
    ("/finance/checks", "checks", "Finance"),
    ("/finance/bank-pages", "bank-pages", "Finance"),
    ("/finance/budgets", "budgets", "Finance"),
    ("/finance/credit-cards", "credit-cards", "Finance"),

    # CRM / service
    ("/crm/activities", "activities", "CRM"),
    ("/crm/opportunities", "sales-opportunities", "CRM"),
    ("/crm/service-calls", "service-calls", "CRM"),
    ("/crm/service-contracts", "service-contracts", "CRM"),
    ("/crm/equipment-cards", "equipment-cards", "CRM"),
    ("/crm/campaigns", "campaigns", "CRM"),

    # Master data
    ("/master/item-groups", "item-groups", "Master data"),
    ("/master/business-partner-groups", "business-partner-groups", "Master data"),
    ("/master/price-lists", "price-lists", "Master data"),
    ("/master/special-prices", "special-prices", "Master data"),
    ("/master/sales-employees", "sales-employees", "Master data"),
    ("/master/employees", "employees", "Master data"),
    ("/master/payment-terms", "payment-terms", "Master data"),
    ("/master/shipping-types", "shipping-types", "Master data"),
    ("/master/currencies", "currencies", "Master data"),
    ("/master/tax-groups", "tax-groups", "Master data"),
    ("/master/countries", "countries", "Master data"),
    ("/master/territories", "territories", "Master data"),
    ("/master/industries", "industries", "Master data"),
    ("/master/projects", "projects", "Master data"),
    ("/master/distribution-rules", "distribution-rules", "Master data"),
    ("/master/profit-centers", "profit-centers", "Master data"),
    ("/master/branches", "branches", "Master data"),
    ("/master/departments", "departments", "Master data"),
    ("/master/units-of-measure", "units-of-measure", "Master data"),
    ("/master/uom-groups", "uom-groups", "Master data"),
    ("/master/manufacturers", "manufacturers", "Master data"),
    ("/master/alternative-items", "alternative-items", "Master data"),

    # Admin / metadata
    ("/admin/users", "users", "Admin"),
    ("/admin/user-fields", "user-fields", "Admin"),
    ("/admin/user-tables", "user-tables", "Admin"),
    ("/admin/user-objects", "user-objects", "Admin"),
]


def _make_endpoint(slug: str):
    async def endpoint(
        request: Request,
        top: int = Query(default=20, ge=1, le=100),
        skip: int = Query(default=0, ge=0),
        select: str | None = Query(default=None, description="Comma-separated field names"),
        filter: list[str] | None = Query(
            default=None,
            description="Repeatable 'Field operator value', e.g. 'DocTotal gt 1000'",
        ),
        search: str | None = Query(default=None, min_length=1, max_length=100),
        orderby: str | None = Query(default=None),
        status: str | None = Query(default=None, pattern="^(open|closed)$"),
        include_cancelled: bool = Query(default=True),
        include_lines: bool = Query(default=False),
        start_date: date | None = Query(default=None),
        end_date: date | None = Query(default=None),
    ):
        return await query_service.list_records(
            get_sap_client(request), slug,
            top=top, skip=skip, select=select, filters=filter, search=search,
            orderby=orderby, status=status, include_cancelled=include_cancelled,
            include_lines=include_lines, start_date=start_date, end_date=end_date,
        )

    endpoint.__name__ = "list_" + slug.replace("-", "_")
    return endpoint


for _path, _slug, _tag in LIST_ROUTES:
    router.add_api_route(
        _path,
        _make_endpoint(_slug),
        methods=["GET"],
        tags=[_tag],
        summary=f"List {_slug.replace('-', ' ')}",
        name="list_" + _slug.replace("-", "_"),
    )
