"""An operator's corrections: findings, photo details, types, restores.

Each is a new version appended to the history, never an overwrite. The
pages and the API come through the same functions, so the same rules hold
whichever door a correction uses.
"""

from __future__ import annotations

import re

from ..repository import Repository
from .findings import findings_from_lines
from .joint import PHOTO_TYPES, JointNotFound, StaleEdit, joint_for_editing, normalise_photo_type
from .serialization import finding_from_dict, finding_to_dict
from .sheets import generate_sheets, rebuild_if_complete

_INITIALS = re.compile(r"^[A-Z]{2,4}$")


def clean_details(details: dict) -> dict:
    """An operator's photo details, checked and in stored form.

    Type must be one of the four angles. Joint number is free text (it is
    what was painted, which is the point of recording it). RFID is yes, no
    or unknown. Inspector is initials, or none.
    """
    out = {}
    if "photo_type" in details:
        ptype = normalise_photo_type(details["photo_type"])
        if ptype is None:
            raise ValueError("Choose the photo type: BOX, PIN, RH BOX or RH PIN.")
        out["photo_type"] = ptype
    if "joint_number" in details:
        number = (details["joint_number"] or "").strip()
        if len(number) > 40:
            raise ValueError("The joint number read off the photo is too long.")
        out["joint_number"] = number or None
    if "rfid_present" in details:
        value = (details["rfid_present"] or "").strip().lower()
        if value not in ("yes", "no", "unknown", ""):
            raise ValueError("RFID must be yes, no or unknown.")
        out["rfid_present"] = {"yes": True, "no": False}.get(value)
    if "signature" in details:
        initials = (details["signature"] or "").strip().upper()
        # Inspectors paint their mark as INSP-XX; the initials are the record.
        initials = re.sub(r"^INSP[-\s]*", "", initials)
        if initials and not _INITIALS.match(initials):
            raise ValueError("The inspector must be 2 to 4 letters of initials.")
        out["signature"] = initials or None
    return out


def correct_joint(
    repo: Repository, project_id: str, short_number: str, edits: dict, operator_id: str, drive=None
):
    """Save an operator's corrections to a joint's photos, then rebuild once.

    ``edits`` maps a photo type to ``{"lines", "expected", "details"}`` as
    the page shows it. Every photo is checked before anything is written —
    stale, unreadable or invalid, the whole save is refused — and every
    changed photo is then written as its own new version in one transaction:
    all of them or none. Unchanged photos are left alone. Sheets are rebuilt
    once, at the end, when all four types are read.

    ``expected`` is the version the operator was looking at; if a photo has
    moved on since, nothing is saved (StaleEdit).
    """
    joint = joint_for_editing(repo, project_id, short_number, operator_id)
    project = repo.get_project(project_id)
    latest = repo.latest_extractions(joint.id)

    planned, problems = [], []
    for raw_type, edit in edits.items():
        photo_type = normalise_photo_type(raw_type)
        current = latest.get(photo_type) if photo_type else None
        if current is None:
            problems.append(f"{raw_type}: nothing on record to correct")
            continue
        if current.id != edit.get("expected"):
            raise StaleEdit(
                f"The {photo_type} photo changed after you opened it. "
                f"Reload to see the current version; nothing was saved."
            )
        existing = current.findings.get("findings") or []
        if "findings" in edit:
            # Structured, from the API: normalised through the domain types so
            # an API client cannot store a shape the pages could not.
            try:
                findings = [finding_to_dict(finding_from_dict(f)) for f in edit["findings"]]
            except Exception as e:
                problems.append(f"{photo_type}: findings are not well formed: {e}")
                continue
        else:
            findings, errors = findings_from_lines(
                edit.get("lines") or [], project.riser_model, existing
            )
            problems += [f"{photo_type}: {line}: {msg}" for line, msg in errors]
        try:
            changes = clean_details(edit.get("details") or {})
        except ValueError as e:
            problems.append(f"{photo_type}: {e}")
            continue
        new_type = changes.pop("photo_type", photo_type)
        revised = {**current.findings, **changes, "findings": findings, "photo_type": new_type}
        if new_type == photo_type and revised == {**current.findings, "photo_type": photo_type}:
            continue
        planned.append((photo_type, new_type, current, revised, changes))
    if problems:
        raise ValueError("Nothing was saved. " + "; ".join(problems))
    if not planned:
        return {"saved": [], "generation": None, "displaced": []}

    moving_photos = {current.photo_id for _, _, current, _, _ in planned}
    displaced = [
        latest[new].photo_id
        for _, new, _, _, _ in planned
        if new in latest and latest[new].photo_id not in moving_photos
    ]
    saved = []
    with repo.transaction():
        for photo_type, new_type, current, revised, changes in planned:
            record = repo.add_extraction(
                photo_id=current.photo_id,
                source="operator",
                findings=revised,
                photo_type=new_type,
                operator_id=operator_id,
            )
            repo.add_audit(
                event="findings.edited",
                actor="operator",
                project_id=project_id,
                joint_id=joint.id,
                operator_id=operator_id,
                detail={
                    "photo_type": new_type,
                    "from_version": current.version,
                    "to_version": record.version,
                    "moved_from": photo_type if new_type != photo_type else None,
                    "details": {k: v for k, v in changes.items() if current.findings.get(k) != v},
                },
            )
            saved.append(
                {
                    "type": photo_type,
                    "new_type": new_type,
                    "version": record.version,
                    "record": record,
                }
            )

    generation = rebuild_if_complete(repo, joint, project_id, short_number, operator_id, drive)
    return {"saved": saved, "generation": generation, "displaced": displaced}


def save_findings(
    repo: Repository,
    project_id: str,
    short_number: str,
    photo_type: str,
    reading: dict,
    operator_id: str,
    expected_extraction_id: str,
    drive=None,
):
    """One photo's corrections given as structured findings (the API's form).

    The same path as the pages — :func:`correct_joint` — so the same rules
    hold whichever door a correction comes through: the version being
    corrected must be the current one, an uploaded joint is locked, and the
    sheets are rebuilt. Returns the new version, or None if nothing changed.
    """
    details = {}
    for key in ("photo_type", "joint_number", "signature"):
        if key in reading:
            details[key] = reading[key] or ""
    if "rfid_present" in reading:
        details["rfid_present"] = {True: "yes", False: "no"}.get(reading["rfid_present"], "unknown")
    result = correct_joint(
        repo,
        project_id,
        short_number,
        {
            photo_type: {
                "findings": reading.get("findings") or [],
                "expected": expected_extraction_id,
                "details": details,
            }
        },
        operator_id,
        drive=drive,
    )
    return result["saved"][0]["record"] if result["saved"] else None


def assign_angle(
    repo: Repository,
    project_id: str,
    short_number: str,
    photo_id: str,
    angle: str,
    operator_id: str,
    drive=None,
):
    """Say which angle a photo shows, keeping what was read off it.

    For a photo the model read but could not place, or placed wrongly, when
    reading it again would only cost money. Needs a reading to correct: a
    photo never read is read first.
    """
    joint = joint_for_editing(repo, project_id, short_number, operator_id)
    photo = repo.get_photo(photo_id)
    if photo is None or photo.joint_id != joint.id:
        raise JointNotFound(short_number)
    new_type = normalise_photo_type(angle)
    if new_type is None:
        raise ValueError("Choose the photo type: BOX, PIN, RH BOX or RH PIN.")
    current = next(
        (e for e in reversed(repo.extraction_history(joint.id)) if e.photo_id == photo_id), None
    )
    if current is None:
        raise ValueError("This photo has not been read yet. Read it first.")

    displaced = repo.latest_extractions(joint.id).get(new_type)
    with repo.transaction():
        record = repo.add_extraction(
            photo_id=photo_id,
            source="operator",
            findings={**current.findings, "photo_type": new_type},
            photo_type=new_type,
            operator_id=operator_id,
        )
        repo.add_audit(
            event="findings.edited",
            actor="operator",
            project_id=project_id,
            joint_id=joint.id,
            operator_id=operator_id,
            detail={
                "photo_type": new_type,
                "from_version": current.version,
                "to_version": record.version,
                "moved_from": current.photo_type,
                "displaced_photo_id": displaced.photo_id if displaced else None,
            },
        )
    generation = None
    if PHOTO_TYPES.issubset(repo.latest_extractions(joint.id)):
        generation = generate_sheets(
            repo, project_id, short_number, operator_id=operator_id, drive=drive
        )
    return {
        "record": record,
        "generation": generation,
        "displaced": displaced.photo_id if displaced else None,
    }


def restore_version(
    repo: Repository,
    project_id: str,
    short_number: str,
    extraction_id: str,
    operator_id: str,
    drive=None,
):
    """Make an earlier version of a photo's findings current again.

    By adding it as a new version, never by deleting what came after: the
    restore is itself recorded, and can itself be undone.
    """
    joint = joint_for_editing(repo, project_id, short_number, operator_id)
    old = next((e for e in repo.extraction_history(joint.id) if e.id == extraction_id), None)
    if old is None:
        raise JointNotFound(short_number)
    current = next(
        (e for e in reversed(repo.extraction_history(joint.id)) if e.photo_id == old.photo_id), None
    )
    if current is not None and current.findings == old.findings:
        return {"record": None, "generation": None}

    ptype = old.findings.get("photo_type") or old.photo_type
    with repo.transaction():
        record = repo.add_extraction(
            photo_id=old.photo_id,
            source="operator",
            findings=old.findings,
            photo_type=normalise_photo_type(ptype),
            operator_id=operator_id,
        )
        repo.add_audit(
            event="findings.restored",
            actor="operator",
            project_id=project_id,
            joint_id=joint.id,
            operator_id=operator_id,
            detail={
                "restored_version": old.version,
                "to_version": record.version,
                "photo_id": old.photo_id,
            },
        )
    generation = None
    if PHOTO_TYPES.issubset(repo.latest_extractions(joint.id)):
        generation = generate_sheets(
            repo, project_id, short_number, operator_id=operator_id, drive=drive
        )
    return {"record": record, "generation": generation}
