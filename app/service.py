"""The service layer: what happens when a photo arrives, and when sheets are asked for.

This is the headless core of the platform. It knows nothing about HTTP and
nothing about Drive — it takes an image, a repository, and a vision extractor,
and it produces stored findings and generated spreadsheets. Everything it
depends on arrives as a parameter, which is why the tests can drive the whole
path with no database, no network and no API key.

The two entry points mirror the two halves of the workflow the old application
had, and keep them separate for the same reason: extraction happens per photo
as photos arrive, generation happens per joint once enough of them have. Fusing
them would destroy the incremental "extract, review, generate" flow.
"""

from __future__ import annotations

import hashlib
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from lib.extraction import extract_from_image
from lib.joint import process_joint
from lib.notation import parse_photo_type
from lib.riser_model import IncompleteRiserModel, UnknownRiserModel, get_riser_model

from .repository import Repository
from .serialization import extraction_from_dict, extraction_to_dict


PHOTO_TYPES = frozenset({"BOX", "PIN", "RH BOX", "RH PIN"})


def normalise_photo_type(raw) -> Optional[str]:
    """The vision model's type marker, in the one spelling the system uses.

    The prompt itself warns that "RH BOX" may come back as "RH-BOX", "RHBOX"
    or with doubled spaces, so upper-casing is not enough. A bare "RH" names no
    side and is treated as unknown rather than guessed at.
    """
    # Underscores too: "RH_BOX" is what a URL or a tidy-minded model writes,
    # and the core parser only knows the spellings found on painted joints.
    parsed = parse_photo_type((raw or "").replace("_", " "))
    return parsed if parsed in PHOTO_TYPES else None


class ProjectNotFound(Exception):
    """Raised when a project id doesn't resolve. Distinct from a project that
    exists but has nothing in it."""


SHEETS_SUBFOLDER = "spreadsheets"

XLSX_MIME = ("application/vnd.openxmlformats-officedocument"
             ".spreadsheetml.sheet")


@dataclass
class GeneratedSheet:
    """A spreadsheet that was produced, with the bytes still in hand.

    ``process_joint`` writes to a directory, so the bytes are read back here.
    The hash travels with them because it is what makes an upload provable
    later — and only while these exact bytes survive somewhere, which is why
    they are filed rather than rebuilt on demand (ADR-0011).
    """
    sheet_type: str
    filename: str
    content: bytes
    content_hash: str
    cell_count: int
    drive_file_id: Optional[str] = None


@dataclass
class GenerationResult:
    written: list
    errors: list


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Extraction — one photo at a time
# ---------------------------------------------------------------------------

def extract_photo(
    repo: Repository,
    extractor,
    project_id: str,
    short_number: str,
    image,
    filename: Optional[str] = None,
    drive_file_id: Optional[str] = None,
    api_key: str = "",
    drive_version: Optional[str] = None,
):
    """Run the vision model on one photo and record what it said.

    Returns the stored :class:`ExtractionRecord`. The photo's type comes from
    the extraction rather than from the filename — the type is painted on the
    joint, and reading it off a filename is how photos end up on the wrong
    sheet.

    A photo whose extraction fails is still recorded, with the failure in the
    audit trail: knowing a photo was seen and could not be read is a different
    state from never having seen it, and the reconcile pass needs to tell them
    apart to avoid retrying forever.
    """
    project = repo.get_project(project_id)
    if project is None:
        raise ProjectNotFound(project_id)

    joint = repo.get_or_create_joint(project_id, short_number)
    photo = repo.add_photo(joint.id, filename=filename, drive_file_id=drive_file_id)

    # Outside the transaction on purpose: this is a slow network call, and
    # holding a database transaction open across it would pin a connection for
    # the length of a vision request.
    extraction = extract_from_image(
        image, api_key, project.riser_model, extractor=extractor
    )

    with repo.transaction():
        record = repo.add_extraction(
            photo_id=photo.id,
            source="vision_model",
            findings=extraction_to_dict(extraction),
            photo_type=normalise_photo_type(extraction.photo_type),
            raw_response=extraction.raw_json,
            vision_model=getattr(extractor, "model_id", None),
            drive_version=drive_version,
        )

        repo.add_audit(
            event="photo.extracted",
            actor="system",
            project_id=project_id,
            joint_id=joint.id,
            detail={
                "photo_id": photo.id,
                "filename": filename,
                "photo_type": record.photo_type,
                "finding_count": len(extraction.findings or []),
                "warnings": len(extraction.warnings or []),
            },
        )
    return record


# ---------------------------------------------------------------------------
# Generation — one joint at a time
# ---------------------------------------------------------------------------

def _output_folder(repo: Repository, drive, project) -> str:
    """The project's spreadsheets folder, created on first use.

    A subfolder of the project's own folder, so the service account's access
    is inherited rather than granted a second time — a separate folder is one
    more share to remember, and forgetting it leaves automation blind to a
    project an operator can see perfectly well (ADR-0006).

    The resolved id is stored, not the name: looking it up by name each time
    would split output across two folders the moment someone renames one.
    """
    if project.output_drive_folder_id:
        return project.output_drive_folder_id

    folder_id = drive.create_folder(project.drive_folder_id, SHEETS_SUBFOLDER)
    repo.set_project_output_folder(project.id, folder_id)
    return folder_id


def generate_sheets(
    repo: Repository,
    project_id: str,
    short_number: str,
    operator_id: Optional[str] = None,
    drive=None,
) -> GenerationResult:
    """Build a joint's spreadsheets from the findings currently on record.

    Uses the latest version of each photo's findings, so an operator's edits
    are picked up without anything having to tell this function they happened.

    Generation runs unattended (ADR-0009), so ``operator_id`` is optional: when
    absent the work is attributed to the system, and the resulting sheets carry
    no approval. A generated sheet is not evidence that anyone accepted it.
    """
    project = repo.get_project(project_id)
    if project is None:
        raise ProjectNotFound(project_id)

    joint = repo.get_or_create_joint(project_id, short_number)
    stored = repo.latest_extractions(joint.id)

    if not stored:
        return GenerationResult(written=[], errors=["No findings recorded for this joint."])

    # An unusable riser model is a joint-level failure — no sheet can be built
    # without it — and is reported rather than raised, matching process_joint's
    # own contract.
    try:
        get_riser_model(project.riser_model)
    except (UnknownRiserModel, IncompleteRiserModel) as e:
        return GenerationResult(written=[], errors=[f"Riser model: {e}"])

    by_type = {ptype: extraction_from_dict(rec.findings) for ptype, rec in stored.items()}
    built_from = [
        {"photo_type": ptype, "extraction_id": rec.id, "version": rec.version}
        for ptype, rec in sorted(stored.items())
    ]

    # process_joint writes files, so it gets a scratch directory and the bytes
    # are read back. Phase 2 replaces this with a Drive destination; the
    # boundary stays here so that change touches one function.
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        result = process_joint(by_type, project.riser_model, out, short_number)

        folder_id = None
        if drive is not None and project.drive_folder_id:
            folder_id = _output_folder(repo, drive, project)

        # Two passes on purpose. Uploads are network calls and must not
        # happen inside a transaction — one slow upload would hold a database
        # connection for its whole duration. So every sheet is filed first,
        # then every row and the audit entry are written together.
        #
        # Filing before recording keeps the failure honest: an upload that
        # succeeds without its row leaves a file nothing points at, which is
        # visible and fixable. A row without its file is a lie the audit trail
        # then repeats.
        uploaded = []
        for written in result.written:
            content = written.path.read_bytes()
            drive_file_id = None
            if folder_id is not None:
                drive_file_id = drive.upload(
                    folder_id, written.filename, content, XLSX_MIME
                )
            uploaded.append((written, content, _hash(content), drive_file_id))

        produced = []
        with repo.transaction():
            for written, content, digest, drive_file_id in uploaded:
                repo.add_sheet(
                    joint_id=joint.id,
                    sheet_type=written.sheet_type,
                    content_hash=digest,
                    built_from=built_from,
                    generated_by="operator" if operator_id else "system",
                    generator_id=operator_id,
                    drive_file_id=drive_file_id,
                )
                produced.append(GeneratedSheet(
                    sheet_type=written.sheet_type,
                    filename=written.filename,
                    content=content,
                    content_hash=digest,
                    cell_count=written.cell_count,
                    drive_file_id=drive_file_id,
                ))

            repo.add_audit(
                event="sheets.generated",
                actor="operator" if operator_id else "system",
                project_id=project_id,
                joint_id=joint.id,
                operator_id=operator_id,
                detail={
                    "written": [x.sheet_type for x in produced],
                    "errors": result.errors,
                    "built_from": built_from,
                },
            )

    return GenerationResult(written=produced, errors=result.errors)


# ---------------------------------------------------------------------------
# Review — what an operator does between extraction and upload
# ---------------------------------------------------------------------------

def current_sheets(repo: Repository, joint_id: str) -> dict:
    """``{sheet_type: SheetRecord}`` — the newest sheet of each type.

    Older rows are history: they stay exactly as they were, approved or not,
    and nothing downstream reads them as current.
    """
    current = {}
    for sheet in repo.sheets_for(joint_id):        # oldest first
        current[sheet.type] = sheet
    return current


class NotAMember(Exception):
    """This operator has no business seeing this project."""


def require_member(repo: Repository, project_id: str, operator_id: str) -> None:
    """Guard every operator-facing path.

    The backend connects as the service role, so row-level security does not
    apply to it. This is the check that actually separates one customer's
    inspection records from another's, and omitting it fails silently — the
    request succeeds and returns data that should not have left the project
    (see app/auth.py).
    """
    if repo.get_project(project_id) is None:
        raise ProjectNotFound(project_id)
    if not repo.is_member(project_id, operator_id):
        raise NotAMember(f"{operator_id} is not a member of {project_id}")


def save_findings(
    repo: Repository,
    project_id: str,
    short_number: str,
    photo_type: str,
    findings: dict,
    operator_id: str,
) -> "object":
    """Record an operator's corrections as a new version.

    Never overwrites: the vision model's original and every prior edit stay
    exactly as they were, and the newest version is simply what generation
    reads (ADR-0008). Correcting an inspection record means adding to it.
    """
    require_member(repo, project_id, operator_id)

    requested = photo_type
    photo_type = normalise_photo_type(photo_type)
    if photo_type is None:
        raise ValueError(f"Unknown photo type {requested!r}.")

    joint = repo.get_or_create_joint(project_id, short_number)
    current = repo.latest_extractions(joint.id).get(photo_type)
    if current is None:
        raise ValueError(f"No {photo_type} findings on record for {short_number}.")

    with repo.transaction():
        revised = repo.add_extraction(
            photo_id=current.photo_id,
            source="operator",
            findings=findings,
            photo_type=photo_type,
            operator_id=operator_id,
        )

        repo.add_audit(
            event="findings.edited",
            actor="operator",
            project_id=project_id,
            joint_id=joint.id,
            operator_id=operator_id,
            detail={
                "photo_type": photo_type,
                "from_version": current.version,
                "to_version": revised.version,
            },
        )
    return revised


def claim_joint(repo: Repository, project_id: str, short_number: str,
                operator_id: str) -> dict:
    """Say that this operator is working a joint.

    Advisory. It stops two people doing the same work by accident; it does not
    stop them doing it deliberately, because contended editing is out of scope
    and refusing outright would imply a conflict-resolution story this system
    does not have.
    """
    require_member(repo, project_id, operator_id)
    joint = repo.get_or_create_joint(project_id, short_number)
    with repo.transaction():
        claim = repo.set_claim(joint.id, operator_id)
        granted = claim["operator_id"] == operator_id
        if granted:
            repo.add_audit(event="joint.claimed", actor="operator",
                           project_id=project_id, joint_id=joint.id,
                           operator_id=operator_id, detail={})
    return {"granted": granted, "claim": claim}


def release_joint(repo: Repository, project_id: str, short_number: str,
                  operator_id: str) -> bool:
    require_member(repo, project_id, operator_id)
    joint = repo.get_or_create_joint(project_id, short_number)
    with repo.transaction():
        released = repo.release_claim(joint.id, operator_id)
        if released:
            repo.add_audit(event="joint.released", actor="operator",
                           project_id=project_id, joint_id=joint.id,
                           operator_id=operator_id, detail={})
    return released


def review_queue(repo: Repository, project_id: str, operator_id: str) -> list:
    """Every joint in the project with enough state to decide what to do next.

    Deliberately derived on read rather than maintained as a status column: a
    stored status is a second source of truth that drifts the moment anything
    writes without updating it, and this system has several writers including
    an unattended one.
    """
    require_member(repo, project_id, operator_id)

    rows = []
    for joint in repo.list_joints(project_id):
        latest = repo.latest_extractions(joint.id)
        claim = repo.get_claim(joint.id)
        conditions = [
            f.get("condition")
            for rec in latest.values()
            for f in (rec.findings.get("findings") or [])
            if isinstance(f.get("condition"), int)
        ]
        sheets = current_sheets(repo, joint.id)
        uploads = repo.merit_uploads_for(joint.id)
        rows.append({
            "short_number": joint.short_number,
            "serial_number": joint.serial_number,
            "sheet_types": sorted(sheets),
            "approved": bool(sheets) and all(
                s.approved_at is not None for s in sheets.values()),
            # The latest attempt's state, so a failed or unresolved upload
            # is visible in the queue rather than only in a joint's history.
            "merit_status": uploads[-1].status if uploads else None,
            "photo_types": sorted(latest),
            "finding_count": sum(
                len(r.findings.get("findings") or []) for r in latest.values()
            ),
            "max_condition": max(conditions) if conditions else None,
            "edited": any(r.source == "operator" for r in latest.values()),
            "claimed_by": claim["operator_id"] if claim else None,
        })
    return rows


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def joint_history(repo: Repository, project_id: str, short_number: str,
                  operator_id: str) -> dict:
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
    require_member(repo, project_id, operator_id)
    joint = repo.get_or_create_joint(project_id, short_number)

    versions = []
    for rec in repo.extraction_history(joint.id):
        versions.append({
            "photo_id": rec.photo_id,
            "photo_type": rec.photo_type,
            "version": rec.version,
            "source": rec.source,
            "operator_id": rec.operator_id,
            "vision_model": rec.vision_model,
            "finding_count": len(rec.findings.get("findings") or []),
            "recorded_at": rec.created_at.isoformat() if rec.created_at else None,
            # Only the model's own rows carry it; an operator edit is a
            # revision of an interpretation, not a fresh reading.
            "has_raw_response": bool(rec.raw_response),
        })

    return {
        "short_number": joint.short_number,
        "serial_number": joint.serial_number,
        "findings_versions": versions,
        "sheets": [
            {"id": s.id, "type": s.type, "content_hash": s.content_hash,
             "drive_file_id": s.drive_file_id, "generated_by": s.generated_by,
             "built_from": s.built_from,
             "approved_at": _iso(s.approved_at),
             # None on an approved sheet means the system approved it.
             "approved_by": s.approved_by}
            for s in repo.sheets_for(joint.id)
        ],
        # The third audit question: exactly what went to Merit. Each attempt
        # names the sheets by id and hash, and keeps the payload as sent.
        "merit_uploads": [
            {"id": u.id, "status": u.status, "inspection_id": u.inspection_id,
             "riser_id": u.riser_id, "sheets": u.sheets,
             "uploaded_by": u.uploaded_by, "error": u.error,
             "has_payload": u.payload is not None,
             "started_at": _iso(u.started_at),
             "finished_at": _iso(u.finished_at)}
            for u in repo.merit_uploads_for(joint.id)
        ],
        "events": [
            {"event": e["event"], "actor": e["actor"],
             "operator_id": e.get("operator_id"),
             "occurred_at": e["occurred_at"].isoformat()
             if hasattr(e["occurred_at"], "isoformat") else e["occurred_at"],
             "detail": e.get("detail") or {}}
            for e in repo.audit_for(joint.id)
        ],
    }
