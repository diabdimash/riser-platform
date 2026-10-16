"""Converting domain objects to and from the JSON stored in ``extraction``.

The findings column holds whatever comes out of here, so this pair has to
round-trip exactly: an extraction read back from the database must produce the
same sheets as the one that was just written. A field quietly dropped here
becomes a spreadsheet that differs from the one an operator approved.
"""

from __future__ import annotations

from lib.domain import DamageClause, Extraction, Finding


def clause_to_dict(c: DamageClause) -> dict:
    return {
        "damage": c.damage,
        "location": c.location,
        "iw_ow": c.iw_ow,
        "zones": list(c.zones or []),
        "condition": c.condition,
        "note": c.note,
    }


def clause_from_dict(d: dict) -> DamageClause:
    return DamageClause(
        damage=d.get("damage", "") or "",
        location=d.get("location"),
        iw_ow=d.get("iw_ow"),
        zones=list(d.get("zones") or []),
        condition=d.get("condition"),
        note=d.get("note", "") or "",
    )


def finding_to_dict(f: Finding) -> dict:
    d = {
        "component": f.component,
        "condition": f.condition,
        "clauses": [clause_to_dict(c) for c in (f.clauses or [])],
        "raw_text": f.raw_text,
        "warnings": list(f.warnings or []),
    }
    # Riser Guard is recorded as a dynamic attribute rather than a field: the
    # parser normalises the component to BM and flags it, and the notes
    # renderer reads the flag to write "Riser Guard, no buoyancy". Losing it
    # in a round-trip changes the text on the sheet without changing any
    # condition, which is exactly the kind of difference nobody notices.
    if getattr(f, "_is_riser_guard", False):
        d["is_riser_guard"] = True
    return d


def finding_from_dict(d: dict) -> Finding:
    f = Finding(
        component=d.get("component", "") or "",
        condition=d.get("condition"),
        clauses=[clause_from_dict(c) for c in (d.get("clauses") or [])],
        raw_text=d.get("raw_text", "") or "",
        warnings=list(d.get("warnings") or []),
    )
    if d.get("is_riser_guard"):
        # lib's own convention: a flag set on the instance, not a field.
        f._is_riser_guard = True  # type: ignore[attr-defined]
    return f


def extraction_to_dict(ex: Extraction) -> dict:
    return {
        "joint_number": ex.joint_number,
        "rfid_present": ex.rfid_present,
        "photo_type": ex.photo_type,
        "signature": ex.signature,
        "findings": [finding_to_dict(f) for f in (ex.findings or [])],
        "warnings": list(ex.warnings or []),
    }


def extraction_from_dict(d: dict) -> Extraction:
    return Extraction(
        joint_number=d.get("joint_number"),
        rfid_present=d.get("rfid_present"),
        photo_type=d.get("photo_type"),
        signature=d.get("signature"),
        findings=[finding_from_dict(f) for f in (d.get("findings") or [])],
        warnings=list(d.get("warnings") or []),
        raw_json="",
    )
