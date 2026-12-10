"""EU Financial Sanctions (EEAS) collector."""
import xml.etree.ElementTree as ET
import httpx
import json
from sqlalchemy.orm import Session
from app.models.sanctions import SanctionedEntity
from app.collectors.base import normalize_name, HEADERS

EU_URL = "https://webgate.ec.europa.eu/fsd/fsf/public/files/xmlFullSanctionsList_1_1/content?token=dG9rZW4tMjAxNw"
EU_ALT = "https://webgate.ec.europa.eu/fsd/fsf/public/files/xmlFullSanctionsList_1_1/content"


def collect(db: Session) -> dict:
    content = None
    for url in [EU_URL, EU_ALT]:
        try:
            with httpx.Client(timeout=60, headers=HEADERS, follow_redirects=True) as c:
                r = c.get(url); r.raise_for_status()
            content = r.content
            break
        except Exception:
            continue

    if not content:
        return {"error": "Could not fetch EU sanctions list"}

    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        return {"error": f"XML parse error: {e}"}

    count = 0
    NS = "http://eu.europa.ec/fpi/fsd/export"
    for entry in list(root.iter(f"{{{NS}}}sanctionEntity")) or list(root.iter("sanctionEntity")):
        uid = entry.get("euReferenceNumber") or entry.get("logicalId") or ""
        etype = (entry.get("subjectType") or "entity").lower()
        if etype not in ("individual", "entity", "vessel"):
            etype = "entity"

        # Name — handle both namespaced and non-namespaced
        name_parts = []
        for nm in list(entry.iter(f"{{{NS}}}nameAlias")) or list(entry.iter("nameAlias")):
            whole = nm.get("wholeName") or ""
            first = nm.get("firstName") or ""; last = nm.get("lastName") or ""
            n = whole or f"{first} {last}".strip()
            if n:
                name_parts.append(n[:500])

        full_name = name_parts[0] if name_parts else ""
        aliases   = name_parts[1:] if len(name_parts) > 1 else []

        if not full_name:
            continue

        # Country
        country = ""
        for addr in list(entry.iter(f"{{{NS}}}address")) or list(entry.iter("address")):
            country = (addr.get("countryIso2Code") or addr.get("countryDescription") or "")[:200]; break

        # Date of birth + place of birth (both on the <birthdate> element in EU XML)
        dob = ""
        pob = ""
        for bd in list(entry.iter(f"{{{NS}}}birthdate")) or list(entry.iter("birthdate")):
            if not dob:
                dob = (bd.get("birthdate") or bd.get("date") or bd.text or "").strip()[:50]
            if not pob:
                city = (bd.get("city") or bd.get("place") or "").strip()
                country_pob = (bd.get("countryDescription") or bd.get("countryIso2Code") or "").strip()
                if city and country_pob:
                    pob = f"{city}, {country_pob}"
                elif city:
                    pob = city
                elif country_pob:
                    pob = country_pob
                pob = pob[:200]

        # Reason / listing text
        reason = ""
        for rem in list(entry.iter(f"{{{NS}}}remark")) or list(entry.iter("remark")):
            reason = (rem.text or "").strip()[:1000]; break

        program = "EU Financial Sanctions"
        raw = json.dumps({"uid": uid, "name": full_name, "type": etype})

        existing = db.query(SanctionedEntity).filter_by(source="EU", source_id=uid).first()
        if existing:
            existing.name = normalize_name(full_name)
            existing.name_original = full_name
            existing.aliases = [normalize_name(a) for a in aliases]
            existing.date_of_birth = dob or existing.date_of_birth
            existing.place_of_birth = pob or existing.place_of_birth
            existing.country = country or existing.country
            existing.reason = reason or existing.reason
        else:
            db.add(SanctionedEntity(
                source="EU", source_id=uid, entity_type=etype,
                name=normalize_name(full_name), name_original=full_name,
                aliases=[normalize_name(a) for a in aliases],
                country=country, date_of_birth=dob, place_of_birth=pob,
                reason=reason, program=program, raw_data=raw,
            ))
        count += 1

    db.commit()
    return {"total": count}
