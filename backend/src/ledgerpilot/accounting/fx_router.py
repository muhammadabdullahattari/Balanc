"""Sprint 5 Multi-Currency FX Rates & Month-End Revaluation Router."""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Query, Request

from ledgerpilot.accounting import fx as fx_mod
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.tenancy.service import authorize, get_business

router = APIRouter(prefix="/businesses/{business_id}/fx", tags=["multi-currency-fx"])


@router.get("/rates")
def get_fx_rates(
    business_id: UUID,
    identity: Identity,
    db: DB,
    limit: int = Query(default=100, ge=1, le=250),
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    business = get_business(db, business_id)
    items = fx_mod.list_fx_rates(db, business_id, limit=limit)
    return {"base_currency": business.currency, "items": items, "count": len(items)}


@router.get("/quote")
def get_fx_quote(
    business_id: UUID,
    identity: Identity,
    db: DB,
    from_currency: str = Query(..., min_length=3, max_length=3),
    to_currency: str | None = Query(default=None, min_length=3, max_length=3),
    as_of: date | None = None,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    business = get_business(db, business_id)
    target = to_currency or business.currency
    return fx_mod.resolve_fx_rate(db, business_id, from_currency, target, as_of=as_of)


@router.post("/rates", status_code=201)
def post_manual_fx_rate(
    business_id: UUID,
    data: fx_mod.FxManualRateInput,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return fx_mod.upsert_manual_fx_rate(db, identity, business_id, data)


@router.post("/rates/refresh")
def post_refresh_fx_rates(
    business_id: UUID,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner", "accountant", "bookkeeper"})
    cache = getattr(request.app.state, "report_cache", None)
    return fx_mod.refresh_fx_rates_live(db, report_cache=cache)


@router.get("/revaluation-preview")
def get_fx_revaluation_preview(
    business_id: UUID,
    identity: Identity,
    db: DB,
    as_of: date | None = None,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    return fx_mod.preview_fx_revaluation(db, business_id, as_of or date.today())


@router.post("/revalue", status_code=201)
def post_fx_revalue(
    business_id: UUID,
    data: fx_mod.FxRevalueInput,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return fx_mod.post_fx_revaluation(db, identity, business_id, data)


@router.get("/revaluations")
def get_fx_revaluations(
    business_id: UUID,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    items = fx_mod.list_fx_revaluation_runs(db, business_id)
    return {"items": items, "count": len(items)}
