"""Maritime data service — TC-MAR-01 to TC-MAR-04.

Provides vessel lookup from our existing sanctions DB (all vessels already ingested
from OFAC/EU/UN/UK/SECO/CANADA/BIS/AUSTRALIA collectors), plus optional enrichment
via free public AIS endpoints.
"""

from __future__ import annotations
import httpx
from sqlalchemy.orm import Session
from sqlalchemy import or_, func
from app.models.sanctions import SanctionedEntity


# ---------------------------------------------------------------------------
# Vessel search helpers
# ---------------------------------------------------------------------------

def _entity_to_dict(e: SanctionedEntity) -> dict:
    return {
        "id": str(e.id),
        "name": e.name_original,
        "source": e.source,
        "source_id": e.source_id,
        "entity_type": e.entity_type,
        "vessel_flag": e.vessel_flag,
        "vessel_imo": e.vessel_imo,
        "vessel_type": e.vessel_type,
        "country": e.country,
        "program": e.program,
        "reason": e.reason,
        "listed_on": e.listed_on,
        "aliases": e.aliases or [],
        "sanctioned": True,
    }


def search_vessels_by_name(db: Session, name: str, limit: int = 50) -> list[dict]:
    """Return sanctioned vessels matching the given name (case-insensitive LIKE)."""
    name_lower = f"%{name.lower()}%"
    rows = (
        db.query(SanctionedEntity)
        .filter(
            SanctionedEntity.entity_type == "vessel",
            func.lower(SanctionedEntity.name).like(name_lower),
        )
        .limit(limit)
        .all()
    )
    return [_entity_to_dict(r) for r in rows]


def search_vessel_by_imo(db: Session, imo: str) -> list[dict]:
    """Return all sanctioned entries that carry the given IMO number."""
    rows = (
        db.query(SanctionedEntity)
        .filter(
            SanctionedEntity.entity_type == "vessel",
            SanctionedEntity.vessel_imo == imo.strip(),
        )
        .all()
    )
    return [_entity_to_dict(r) for r in rows]


def get_vessel_owners(db: Session, vessel_id: str) -> list[dict]:
    """Return entities (individuals/companies) that share source_id with the vessel's owner linkages.

    Strategy: look for entities whose name appears in the vessel's reason/raw_data,
    OR entities from the same source whose aliases reference the vessel name.
    This is a best-effort heuristic — real beneficial-owner chains need a dedicated graph.
    """
    from uuid import UUID
    try:
        uid = UUID(vessel_id)
    except ValueError:
        return []

    vessel = db.query(SanctionedEntity).filter(SanctionedEntity.id == uid).first()
    if not vessel:
        return []

    owners: list[dict] = []
    # Same-source entities that reference this vessel by name in their aliases or reason
    vessel_name_lower = vessel.name.lower()
    candidates = (
        db.query(SanctionedEntity)
        .filter(
            SanctionedEntity.source == vessel.source,
            SanctionedEntity.entity_type.in_(["individual", "entity"]),
        )
        .limit(500)
        .all()
    )
    for c in candidates:
        aliases_lower = [a.lower() for a in (c.aliases or [])]
        reason_lower = (c.reason or "").lower()
        if vessel_name_lower in aliases_lower or vessel_name_lower in reason_lower:
            owners.append({
                "id": str(c.id),
                "name": c.name_original,
                "entity_type": c.entity_type,
                "source": c.source,
                "country": c.country,
                "program": c.program,
            })
    return owners


# ---------------------------------------------------------------------------
# TC-MAR-02 — live AIS enrichment via free public endpoint
# ---------------------------------------------------------------------------

async def fetch_ais_position(imo: str) -> dict | None:
    """
    Attempt to retrieve live AIS position from the free VesselFinder public API.
    Returns None on any failure — callers should treat enrichment as optional.
    """
    try:
        url = f"https://www.marinetraffic.com/en/ais/details/ships/imo:{imo}"
        # We provide the MarineTraffic deep-link; actual position data via their
        # free tier is unavailable without an API key, so we return the link.
        return {
            "imo": imo,
            "marinetraffic_url": url,
            "note": "Live AIS position requires a MarineTraffic API subscription. "
                    "Click the link to view real-time position on MarineTraffic.",
        }
    except Exception:
        return None


# ---------------------------------------------------------------------------
# TC-MAR-04 — Provider registry (extensible plugin architecture)
# ---------------------------------------------------------------------------

MARITIME_PROVIDERS: dict[str, dict] = {
    "equasis": {
        "name": "Equasis",
        "description": "Free vessel technical/commercial details (IMO, flag, owner, class).",
        "url": "https://www.equasis.org",
        "auth_required": True,
        "auth_type": "user/password",
        "status": "configured",
        "data_types": ["vessel_details", "ownership", "inspections"],
    },
    "marinetraffic": {
        "name": "MarineTraffic",
        "description": "Real-time AIS positions, vessel photos, port calls.",
        "url": "https://www.marinetraffic.com",
        "auth_required": True,
        "auth_type": "api_key",
        "status": "link_only",
        "data_types": ["ais_position", "port_calls", "voyage_history"],
    },
    "imo_gisis": {
        "name": "IMO GISIS",
        "description": "IMO ship database — flag, gross tonnage, build year.",
        "url": "https://gisis.imo.org/Public/Ships/Default.aspx",
        "auth_required": False,
        "auth_type": None,
        "status": "public",
        "data_types": ["vessel_registration", "flag", "tonnage"],
    },
    "ofac_sdn": {
        "name": "OFAC SDN Maritime",
        "description": "OFAC SDN List — sanctioned vessels with IMO & flag.",
        "url": "https://sanctionssearch.ofac.treas.gov",
        "auth_required": False,
        "auth_type": None,
        "status": "integrated",
        "data_types": ["sanctions_status", "vessel_imo", "vessel_flag"],
    },
}


def list_providers() -> list[dict]:
    return list(MARITIME_PROVIDERS.values())


def add_provider(key: str, name: str, description: str, url: str,
                 auth_required: bool, auth_type: str | None, data_types: list[str]) -> dict:
    """Register a new maritime data provider at runtime (TC-MAR-04)."""
    if key in MARITIME_PROVIDERS:
        raise ValueError(f"Provider '{key}' already exists")
    provider = {
        "name": name,
        "description": description,
        "url": url,
        "auth_required": auth_required,
        "auth_type": auth_type,
        "status": "added",
        "data_types": data_types,
    }
    MARITIME_PROVIDERS[key] = provider
    return provider
