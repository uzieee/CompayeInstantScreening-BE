"""OFAC SDN + Consolidated List collector."""
import xml.etree.ElementTree as ET
import httpx
import json
from sqlalchemy.orm import Session
from app.models.sanctions import SanctionedEntity
from app.collectors.base import normalize_name, HEADERS, check_and_update_hash

OFAC_SDN_URL = "https://sanctionslist.ofac.treas.gov/Home/SdnList"
OFAC_CONS_URL = "https://sanctionslist.ofac.treas.gov/Home/ConsolidatedList"

OFAC_NS = "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/XML"


def _tag(name: str) -> str:
    return f"{{{OFAC_NS}}}{name}"


def _parse_ofac_xml(xml_bytes: bytes, db: Session, source: str = "OFAC") -> int:
    root = ET.fromstring(xml_bytes)
    # Try namespaced first, then bare
    entries = list(root.iter(_tag("sdnEntry"))) or list(root.iter("sdnEntry"))

    count = 0
    def _t(el, tag):
        """Find child by namespaced or bare tag."""
        child = el.find(_tag(tag)) or el.find(tag)
        return (child.text or "").strip() if child is not None else ""

    for entry in entries:
        uid      = _t(entry, "uid")
        last     = _t(entry, "lastName")
        first    = _t(entry, "firstName")
        sdn_type = _t(entry, "sdnType").lower()

        full_name = f"{first} {last}".strip() if first else last

        # Aliases
        aliases = []
        for aka in list(entry.iter(_tag("aka"))) or list(entry.iter("aka")):
            a_first = _t(aka, "firstName"); a_last = _t(aka, "lastName")
            alias = f"{a_first} {a_last}".strip() if a_first else a_last
            if alias:
                aliases.append(alias)

        # Programs
        programs = [
            (p.text or "").strip()
            for p in list(entry.iter(_tag("program"))) or list(entry.iter("program"))
            if p.text
        ]

        # Date of birth
        dob = ""
        for dob_el in list(entry.iter(_tag("dateOfBirth"))) or list(entry.iter("dateOfBirth")):
            dob = (dob_el.text or "").strip(); break

        # Place of birth
        pob = ""
        for pob_el in list(entry.iter(_tag("placeOfBirth"))) or list(entry.iter("placeOfBirth")):
            pob = (pob_el.text or "").strip()[:200]; break

        # Nationality
        nationality = ""
        for cit in list(entry.iter(_tag("citizenship"))) or list(entry.iter("citizenship")):
            for field in ["uid", "country"]:
                el = cit.find(_tag(field)) or cit.find(field)
                if el is not None and el.text:
                    nationality = el.text.strip()[:200]; break
            if nationality:
                break

        # Vessel-specific: IMO number and flag (from <idList>)
        vessel_imo = ""
        vessel_flag = ""
        country = ""
        for id_el in list(entry.iter(_tag("id"))) or list(entry.iter("id")):
            id_type = (_t(id_el, "idType") or "").lower()
            id_val  = (_t(id_el, "idNumber") or "").strip()
            if "imo" in id_type and id_val:
                vessel_imo = id_val[:50]
            elif "flag" in id_type and id_val:
                vessel_flag = id_val[:100]
            elif "vessel" in id_type and "registration" in id_type and id_val:
                vessel_flag = id_val[:100]
        # Country from <addressList>
        for addr in list(entry.iter(_tag("address"))) or list(entry.iter("address")):
            c_el = addr.find(_tag("country")) or addr.find("country")
            if c_el is not None and c_el.text:
                country = c_el.text.strip()[:200]; break

        raw = json.dumps({
            "uid": uid, "name": full_name, "type": sdn_type,
            "programs": programs, "aliases": aliases,
        })

        # Truncate to column limits
        full_name = full_name[:500]
        nationality = nationality[:200]
        dob = dob[:50]

        existing = db.query(SanctionedEntity).filter_by(source=source, source_id=uid).first()
        if existing:
            existing.name = normalize_name(full_name)
            existing.name_original = full_name
            existing.aliases = [normalize_name(a) for a in aliases]
            existing.entity_type = sdn_type or "entity"
            existing.date_of_birth = dob
            existing.place_of_birth = pob
            existing.nationality = nationality
            existing.country = country or existing.country
            existing.program = "; ".join(programs)
            existing.raw_data = raw
            if vessel_imo: existing.vessel_imo = vessel_imo
            if vessel_flag: existing.vessel_flag = vessel_flag
        else:
            db.add(SanctionedEntity(
                source=source,
                source_id=uid,
                entity_type=sdn_type or "entity",
                name=normalize_name(full_name),
                name_original=full_name,
                aliases=[normalize_name(a) for a in aliases],
                date_of_birth=dob,
                place_of_birth=pob,
                nationality=nationality,
                country=country,
                vessel_imo=vessel_imo or None,
                vessel_flag=vessel_flag or None,
                program="; ".join(programs),
                raw_data=raw,
            ))
        count += 1

    try:
        db.commit()
    except Exception as e:
        db.rollback()
        raise e
    return count


def collect(db: Session) -> dict:
    results = {}
    with httpx.Client(timeout=120, headers=HEADERS, follow_redirects=True) as client:
        for label, url in [
            ("sdn", "https://www.treasury.gov/ofac/downloads/sdn.xml"),
            ("consolidated", "https://www.treasury.gov/ofac/downloads/consolidated/consolidated.xml"),
        ]:
            try:
                r = client.get(url); r.raise_for_status()
                if not check_and_update_hash(db, f"OFAC_{label}", r.content):
                    results[label] = "skipped_no_change"
                    break
                n = _parse_ofac_xml(r.content, db, "OFAC")
                results[label] = n
                break  # one success is enough
            except Exception as e:
                results[f"{label}_error"] = str(e)

    return results
