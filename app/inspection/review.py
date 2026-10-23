"""What an operator reviews: the queue, a joint, its history, and claims."""

from __future__ import annotations

from lib import inspectors
from lib.riser_model import get_riser_model

from ..access import checked_access, require_role
from ..repository import Repository
from .findings import finding_rows
from .joint import PHOTO_TYPES, JointRecord, joint_status, side_stages
from .replaced import replacement_notes


def claim_joint(repo: Repository, project_id: str, short_number: str, operator_id: str) -> dict:
    """Say that this operator is working a joint.

    Advisory. It stops two people doing the same work by accident; it does not
    stop them doing it deliberately, because contended editing is out of scope
    and refusing outright would imply a conflict-resolution story this system
    does not have.
    """
    require_role(repo, project_id, operator_id, "editor")
    joint = repo.get_or_create_joint(project_id, short_number)
    with repo.transaction():
        claim = repo.set_claim(joint.id, operator_id)
        granted = claim["operator_id"] == operator_id
        if granted:
            repo.add_audit(
                event="joint.claimed",
                actor="operator",
                project_id=project_id,
                joint_id=joint.id,
                operator_id=operator_id,
                detail={},
            )
    return {"granted": granted, "claim": claim}


def release_joint(repo: Repository, project_id: str, short_number: str, operator_id: str) -> bool:
    require_role(repo, project_id, operator_id, "editor")
    joint = repo.get_or_create_joint(project_id, short_number)
    with repo.transaction():
        released = repo.release_claim(joint.id, operator_id)
        if released:
            repo.add_audit(
                event="joint.released",
                actor="operator",
                project_id=project_id,
                joint_id=joint.id,
                operator_id=operator_id,
                detail={},
            )
    return released


def review_queue(repo: Repository, project_id: str, operator_id: str) -> list:
    """Every joint in the project with enough state to decide what to do next.

    Deliberately derived on read rather than maintained as a status column: a
    stored status is a second source of truth that drifts the moment anything
    writes without updating it, and this system has several writers including
    an unattended one.
    """
    require_role(repo, project_id, operator_id, "viewer")
    return _queue(repo, project_id)


def _queue(repo: Repository, project_id: str) -> list:
    """The queue rows, for callers that have already checked access."""
    # One query for the whole project (JointOverview): the dashboard polls
    # this, and per-joint reads would be thousands of round trips a minute.
    rows = [
        {
            "joint_id": o.joint_id,
            "short_number": o.short_number,
            "serial_number": o.serial_number,
            "status": joint_status(o),
            "photos": o.photos,
            "photos_read": o.photos_read,
            "photos_replaced": o.photos_replaced,
            "photo_types": list(o.photo_types),
            "finding_count": o.finding_count,
            "warning_count": o.warning_count,
            "max_condition": o.max_condition,
            "edited": o.edited,
            "sheet_types": list(o.sheet_types),
            "approved": o.all_approved,
            # The latest attempt's state, so a failed or unresolved upload
            # is visible in the queue rather than only in a joint's history.
            "merit_status": o.merit_status,
            "claimed_by": o.claimed_by,
            "claimed_by_email": o.claimed_by_email,
            # The folder was renamed in Drive and the joint did not follow:
            # it is in Merit, or the new number is another joint's.
            "rename_waiting": (
                o.folder_name if o.folder_name and o.folder_name != o.short_number else None
            ),
            "sheets_old_number": o.sheets_old_number,
            "duplicate_types": list(o.duplicate_types),
            "untyped": o.untyped,
            "folder_missing": o.folder_missing,
            "folder_twins": o.folder_twins,
        }
        for o in repo.joint_overview(project_id)
    ]
    for row in rows:
        row["sides"] = side_stages(row)
    return rows


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def joint_history(repo: Repository, project_id: str, short_number: str, operator_id: str) -> dict:
    """Everything on record about how a joint's inspection came to look as it does.

    This is what ADR-0008's three requirements amount to in practice, and it
    is a read rather than a reconstruction — nothing here is inferred, because
    nothing here was ever overwritten:

      * what the vision model first reported, verbatim
      * every change since, and which operator made it
      * which spreadsheets were produced, and the hash of each

    The hashes are the load-bearing part. A sheet cannot be regenerated to
    prove what it contained (ADR-0011), so the hash recorded at the time is
    the only evidence — and a file in Drive that no longer matches its hash
    has been edited since.
    """
    require_role(repo, project_id, operator_id, "viewer")
    joint = repo.get_or_create_joint(project_id, short_number)

    versions = []
    for rec in repo.extraction_history(joint.id):
        versions.append(
            {
                # What an API client sends back in If-Match to correct this version.
                "extraction_id": rec.id,
                "photo_id": rec.photo_id,
                "photo_type": rec.photo_type,
                "version": rec.version,
                "source": rec.source,
                "operator_id": rec.operator_id,
                "finding_count": len(rec.findings.get("findings") or []),
                "recorded_at": _iso(rec.created_at),
                # Only the model's own rows carry it; an operator edit is a
                # revision of an interpretation, not a fresh reading.
                "has_raw_response": bool(rec.raw_response),
            }
        )

    return {
        "short_number": joint.short_number,
        "serial_number": joint.serial_number,
        "findings_versions": versions,
        "sheets": [
            {
                "id": s.id,
                "type": s.type,
                "content_hash": s.content_hash,
                "drive_file_id": s.drive_file_id,
                "generated_by": s.generated_by,
                "built_from": s.built_from,
                "approved_at": _iso(s.approved_at),
                # None on an approved sheet means the system approved it.
                "approved_by": s.approved_by,
            }
            for s in repo.sheets_for(joint.id)
        ],
        # The third audit question: exactly what went to Merit. Each attempt
        # names the sheets by id and hash, and keeps the payload as sent.
        "merit_uploads": [
            {
                "id": u.id,
                "status": u.status,
                "inspection_id": u.inspection_id,
                "riser_id": u.riser_id,
                "sheets": u.sheets,
                "uploaded_by": u.uploaded_by,
                "error": u.error,
                "has_payload": u.payload is not None,
                "started_at": _iso(u.started_at),
                "finished_at": _iso(u.finished_at),
            }
            for u in repo.merit_uploads_for(joint.id)
        ],
        "events": [
            {
                "event": e["event"],
                "actor": e["actor"],
                "operator_id": e.get("operator_id"),
                "occurred_at": _iso(e["occurred_at"]),
                "detail": e.get("detail") or {},
            }
            for e in repo.audit_for(joint.id)
        ],
    }


def joint_review(repo: Repository, project_id: str, short_number: str, operator_id: str) -> dict:
    """Everything the review page shows about one joint."""
    project, role = checked_access(repo, project_id, operator_id, "viewer")
    record = JointRecord.find(repo, project_id, short_number)
    joint = record.joint

    queue = _queue(repo, project_id)
    row = next(r for r in queue if r["short_number"] == short_number)
    photos = repo.photos_for(joint.id)
    notes = replacement_notes(repo, record, get_riser_model(project.riser_model).spec)

    types: list[dict] = []
    for ptype in PHOTO_TYPES:
        rec = record.latest.get(ptype)
        photo = None
        if rec is not None:
            photo = next((ph for ph in photos if ph.id == rec.photo_id), None)
        if photo is None:
            photo = next((ph for ph in photos if ph.type == ptype), None)
        rows = (
            finding_rows(rec.findings.get("findings") or [], ptype, project.riser_model)
            if rec
            else []
        )
        warnings = list(rec.findings.get("warnings") or []) if rec else []
        types.append(
            {
                "type": ptype,
                "photo": photo,
                "photo_version": photo.drive_version if photo else None,
                "extraction": rec,
                "rows": rows,
                "warnings": warnings,
                # Photo-level and per-finding together: what the gate counts.
                "warning_count": len(warnings) + sum(len(r["warnings"]) for r in rows),
                "signature": rec.findings.get("signature") if rec else None,
                # Replaced in Drive, read again since, or kept: see replaced.py.
                "change": notes.get(ptype),
            }
        )
    shown = {t["photo"].id for t in types if t["photo"]}
    read_ids = {e.photo_id for e in record.history}
    unplaced = [
        {
            "photo": ph,
            "photo_version": ph.drive_version,
            # Read but not placed (type unknown, or displaced by another
            # photo of the same type) vs never read at all.
            "read": ph.id in read_ids,
        }
        for ph in photos
        if ph.id not in shown
    ]

    return {
        "project": project,
        "role": role,
        "joint": joint,
        # The facts already read, for whoever shows more of this joint.
        "record": record,
        "row": row,
        "queue": queue,
        "types": types,
        "unplaced": unplaced,
        "sheets": record.sheets,
        # Built from findings that have since changed: shown, not hidden.
        "sheets_stale": record.sheets_stale,
        # From the overview row: the same live claim, without another query.
        "claim": {"operator_id": row["claimed_by"], "email": row["claimed_by_email"]}
        if row["claimed_by"]
        else None,
        "locked": record.locked,
        "inspectors": inspectors.list_active(),
    }
