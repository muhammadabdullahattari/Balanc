"""Sprint 3 Regional Tax & ZATCA API router."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response

from ledgerpilot.accounting import regional_tax as tax_mod
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.tenancy.service import authorize

router = APIRouter(prefix="/businesses/{business_id}/tax", tags=["regional-tax"])


@router.get("/codes")
def get_tax_codes(
    business_id: UUID,
    identity: Identity,
    db: DB,
    regime: tax_mod.TaxRegimePreset | None = None,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    items = tax_mod.list_tax_codes(db, business_id, regime=regime)
    return {"items": items, "count": len(items)}


@router.post("/presets", status_code=201)
def seed_tax_presets(
    business_id: UUID,
    data: tax_mod.SeedTaxPresetInput,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return tax_mod.seed_regional_tax_preset(db, identity, business_id, data)


@router.get("/returns")
def get_statutory_return(
    business_id: UUID,
    identity: Identity,
    db: DB,
    regime: tax_mod.TaxRegimePreset = "pakistan",
    start: date | None = None,
    end: date | None = None,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    today_dt = date.today()
    resolved_start = start or today_dt.replace(day=1)
    resolved_end = end or today_dt
    return tax_mod.build_statutory_tax_return(
        db, business_id, regime=regime, start=resolved_start, end=resolved_end
    )


@router.get(
    "/returns/export",
    response_class=Response,
    responses={
        200: {
            "content": {
                "text/csv": {"schema": {"type": "string"}},
                "text/html": {"schema": {"type": "string"}},
            }
        }
    },
)
def export_statutory_return(
    business_id: UUID,
    identity: Identity,
    db: DB,
    regime: tax_mod.TaxRegimePreset = "pakistan",
    start: date | None = None,
    end: date | None = None,
    fmt: Literal["csv", "html"] = Query(default="csv", alias="format"),
) -> Response:
    authorize(db, identity, business_id)
    today_dt = date.today()
    resolved_start = start or today_dt.replace(day=1)
    resolved_end = end or today_dt
    data = tax_mod.build_statutory_tax_return(
        db, business_id, regime=regime, start=resolved_start, end=resolved_end
    )
    fname, media_type, body = tax_mod.render_tax_return_pack(data, fmt)
    return Response(
        body,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/calendar")
def get_filing_calendar(
    business_id: UUID,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    items = tax_mod.list_filing_calendar(db, business_id)
    return {"items": items, "count": len(items)}


@router.patch("/calendar/{entry_id}")
def patch_filing_calendar(
    business_id: UUID,
    entry_id: UUID,
    data: tax_mod.FilingCalendarUpdate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return tax_mod.update_filing_calendar_entry(db, identity, business_id, entry_id, data)


@router.get("/zatca/{document_id}")
def get_zatca_bundle(
    business_id: UUID,
    document_id: UUID,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    return tax_mod.build_zatca_for_document(
        db, request.app.state.settings, business_id, document_id
    )
