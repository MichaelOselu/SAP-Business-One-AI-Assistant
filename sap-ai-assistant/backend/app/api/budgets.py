"""Budgets and targets entered in MIKE (not in SAP). They unlock vs-budget reports, attainment alerts and the briefing."""
import math

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.auth import get_store, require
from app.core import security
from app.services import report_service

router = APIRouter(prefix="/api/budgets", tags=["Budgets"])

VALID = {("sales", "company"), ("sales", "salesperson"), ("project", "project")}


class BudgetRow(BaseModel):
    kind: str
    dimension: str
    key: str = Field(min_length=1, max_length=40)
    year: int
    month: int
    amount: float


class BudgetIn(BaseModel):
    rows: list[BudgetRow] = Field(min_length=1, max_length=1000)


def _check(r: BudgetRow) -> dict:
    if (r.kind, r.dimension) not in VALID:
        raise HTTPException(400, f"Unsupported budget type: {r.kind}/{r.dimension}.")
    if not math.isfinite(r.amount) or r.amount < 0 or r.amount > 1e13:
        raise HTTPException(400, "Amounts must be between 0 and 10 trillion.")
    key = "all" if r.dimension == "company" else r.key.strip()
    if r.kind == "project":
        if (r.year, r.month) != (0, 0):
            raise HTTPException(400, "A project cost budget is one figure for the whole project (year 0, month 0).")
    elif not (2000 <= r.year <= 2100 and 1 <= r.month <= 12):
        raise HTTPException(400, "Sales budgets need a year (2000-2100) and a month (1-12).")
    return {**r.model_dump(), "key": key}


@router.get("")
async def list_budgets(request: Request, kind: str | None = None, year: int | None = None, user: dict = Depends(require(security.ANALYTICS))):
    return {"budgets": await get_store(request).list_budgets(kind, year), "can_edit": security.has_permission(user["role"], security.BUDGETS_MANAGE)}


@router.put("")
async def save_budgets(body: BudgetIn, request: Request, user: dict = Depends(require(security.BUDGETS_MANAGE))):
    rows = [_check(r) for r in body.rows]
    store = get_store(request)
    await store.upsert_budgets(rows, user["username"])
    report_service.clear_cache()
    await store.audit(user["username"], "budget_save", None, {"rows": len(rows), "kinds": sorted({f"{r['kind']}/{r['dimension']}" for r in rows})})
    return {"saved": len(rows)}


@router.delete("", status_code=204)
async def delete_budget(request: Request, kind: str, dimension: str, key: str, year: int, user: dict = Depends(require(security.BUDGETS_MANAGE))):
    if (kind, dimension) not in VALID:
        raise HTTPException(400, "Unsupported budget type.")
    store = get_store(request)
    await store.delete_budgets(kind, dimension, "all" if dimension == "company" else key, year)
    report_service.clear_cache()
    await store.audit(user["username"], "budget_delete", key, {"kind": kind, "dimension": dimension, "year": year})
