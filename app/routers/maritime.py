"""Maritime router — TC-MAR-01 to TC-MAR-04."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import Optional, List
from app.database import get_db
from app.routers.deps import get_current_user
from app.services import maritime_service

router = APIRouter(prefix="/maritime", tags=["maritime"])


# ---------------------------------------------------------------------------
# TC-MAR-01 — Vessel search (by name or IMO)
# ---------------------------------------------------------------------------

@router.get("/vessels/search")
def search_vessels(
    name: Optional[str] = Query(None, description="Vessel name (partial match)"),
    imo: Optional[str] = Query(None, description="IMO number"),
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Search sanctioned vessels by name or IMO number."""
    if not name and not imo:
        raise HTTPException(status_code=400, detail="Provide at least one of: name, imo")

    results = []
    if imo:
        results = maritime_service.search_vessel_by_imo(db, imo)
    elif name:
        results = maritime_service.search_vessels_by_name(db, name)

    return {"total": len(results), "vessels": results}


# ---------------------------------------------------------------------------
# TC-MAR-02 — Live AIS position / flag enrichment
# ---------------------------------------------------------------------------

@router.get("/vessels/{vessel_id}/ais")
async def get_vessel_ais(
    vessel_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Get live AIS position link for a vessel (by our DB id or IMO)."""
    # Try to look up IMO from our DB first
    from sqlalchemy.orm import Session as _S
    from app.models.sanctions import SanctionedEntity
    from uuid import UUID

    imo = vessel_id  # assume caller may pass raw IMO
    try:
        uid = UUID(vessel_id)
        entity = db.query(SanctionedEntity).filter(SanctionedEntity.id == uid).first()
        if entity and entity.vessel_imo:
            imo = entity.vessel_imo
    except ValueError:
        pass

    ais = await maritime_service.fetch_ais_position(imo)
    if not ais:
        # Return tracking links even if AIS live data unavailable
        return {
            "imo": imo,
            "marinetraffic_url": f"https://www.marinetraffic.com/en/ais/details/ships/imo:{imo}",
            "note": "Live AIS requires MarineTraffic API subscription.",
        }
    return ais


# ---------------------------------------------------------------------------
# TC-MAR-03 — Vessel ↔ beneficial owner linkage
# ---------------------------------------------------------------------------

@router.get("/vessels/{vessel_id}/owners")
def get_vessel_owners(
    vessel_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Return sanctioned entities linked as beneficial owners of a vessel."""
    owners = maritime_service.get_vessel_owners(db, vessel_id)
    return {"vessel_id": vessel_id, "owners": owners}


# ---------------------------------------------------------------------------
# TC-MAR-04 — Provider registry
# ---------------------------------------------------------------------------

@router.get("/providers")
def list_providers(current_user=Depends(get_current_user)):
    """List all registered maritime data providers."""
    return {"providers": maritime_service.list_providers()}


class ProviderCreate(BaseModel):
    key: str
    name: str
    description: str
    url: str
    auth_required: bool = False
    auth_type: Optional[str] = None
    data_types: List[str] = []


@router.post("/providers", status_code=201)
def add_provider(
    body: ProviderCreate,
    current_user=Depends(get_current_user),
):
    """Register a new maritime data provider (admin/analyst)."""
    try:
        provider = maritime_service.add_provider(
            key=body.key,
            name=body.name,
            description=body.description,
            url=body.url,
            auth_required=body.auth_required,
            auth_type=body.auth_type,
            data_types=body.data_types,
        )
        return {"message": "Provider added", "provider": provider}
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
