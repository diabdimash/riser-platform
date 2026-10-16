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
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from lib.extraction import extract_from_image
from lib.fill import render_finding_portions
from lib.joint import process_joint
from lib.notation import describe_finding, parse_finding, parse_photo_type, resolve_component
from lib.riser_model import IncompleteRiserModel, UnknownRiserModel, get_riser_model

from .repository import Repository
from .serialization import (
    extraction_from_dict,
    extraction_to_dict,
    finding_from_dict,
    finding_to_dict,
)

PHOTO_TYPES = frozenset({"BOX", "PIN", "RH BOX", "RH PIN"})


def normalise_photo_type(raw) -> str | None:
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


class JointNotFound(Exception):
    """No joint by that short number in the project."""


class JointLocked(Exception):
    """The joint is in Merit; its record no longer changes here.

    Editing after upload would leave the client-visible inspection and this
    system's record disagreeing, with nothing to show which is right.
    """


class StaleEdit(Exception):
    """The findings changed after the operator opened them.

    Saving anyway would silently discard whatever changed them: another
    operator's correction, or a fresh reading of a replaced photo.
    """


SHEETS_SUBFOLDER = "spreadsheets"

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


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
    drive_file_id: str | None = None


@dataclass
class GenerationResult:
    written: list
    errors: list


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Extraction — one photo at a time
# ---------------------------------------------------------------------------


def open_upright(content: bytes):
    """A photo's bytes as an image, turned the way the camera held it.

    Phones store orientation as a tag rather than turning the pixels. Every
    path that reads or shows a photo goes through here, so the vision model
    and the operator always see the same photo the same way up.
    """
    import io

    from PIL import Image, ImageOps

    image = ImageOps.exif_transpose(Image.open(io.BytesIO(content)))
    image.load()
    return image


def read_photo(
    repo: Repository,
    drive,
    extractor,
    project_id: str,
    short_number: str,
    photo,
    operator_id: str | None = None,
    rotation: int = 0,
):
    """Read one Drive photo with the vision model and record what it said.

    The one way a photo in Drive is read — by the unattended pass, by
    "Read again", by "Read now" — so they cannot drift apart.

    The Drive version is taken *before* the download, never after: if the
    file is replaced in between, the bytes are newer than the version
    recorded, the next check sees the newer version, and the photo is read
    again. The other order would label old bytes with the new version and
    the stale reading would look current for good.
    """
    if not photo.drive_file_id:
        raise ValueError("This photo is not in Drive.")
    if rotation % 90:
        raise ValueError("Rotation must be a multiple of 90 degrees.")
    version = repo.get_photo_drive_version(photo.id)
    image = open_upright(drive.download(photo.drive_file_id))
    if rotation % 360:
        # The page rotates clockwise; Pillow counts counter-clockwise.
        image = image.rotate(-(rotation % 360), expand=True)
    return extract_photo(
        repo,
        extractor,
        project_id,
        short_number,
        image,
        filename=photo.filename,
        drive_file_id=photo.drive_file_id,
        drive_version=version,
        operator_id=operator_id,
    )


def extract_photo(
    repo: Repository,
    extractor,
    project_id: str,
    short_number: str,
    image,
    filename: str | None = None,
    drive_file_id: str | None = None,
    api_key: str = "",
    drive_version: str | None = None,
    operator_id: str | None = None,
):
    """Run the vision model on one photo and record what it said.

    ``operator_id`` is set when a person asked for the reading (re-reading a
    photo from the review page); unattended readings leave it None.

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
    extraction = extract_from_image(image, api_key, project.riser_model, extractor=extractor)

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
            actor="operator" if operator_id else "system",
            project_id=project_id,
            joint_id=joint.id,
            operator_id=operator_id,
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
    operator_id: str | None = None,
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
                drive_file_id = drive.upload(folder_id, written.filename, content, XLSX_MIME)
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
                produced.append(
                    GeneratedSheet(
                        sheet_type=written.sheet_type,
                        filename=written.filename,
                        content=content,
                        content_hash=digest,
                        cell_count=written.cell_count,
                        drive_file_id=drive_file_id,
                    )
                )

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
    for sheet in repo.sheets_for(joint_id):  # oldest first
        current[sheet.type] = sheet
    return current


class AccessDenied(Exception):
    """Base for the two refusals below, so a caller can catch both."""


class NotAMember(AccessDenied):
    """This operator has no business seeing this project.

    Shown to them as "no such project": confirming the project exists is
    itself information they have no claim to.
    """


class NotPermitted(AccessDenied):
    """A member, but their role does not allow this.

    Shown as a refusal, not as "no such project" — they can already see it.
    """


# Each role includes the ones before it (ADR-0014).
ROLES = ("viewer", "editor", "reviewer", "admin")


def role_allows(role: str | None, minimum: str) -> bool:
    return role in ROLES and ROLES.index(role) >= ROLES.index(minimum)


def require_role(repo: Repository, project_id: str, operator_id: str, minimum: str) -> str:
    """Guard every operator-facing path. Returns the operator's role.

    The backend connects as the service role, so row-level security does not
    apply to it. This is the check that actually separates one customer's
    inspection records from another's, and omitting it fails silently — the
    request succeeds and returns data that should not have left the project
    (see app/auth.py). Every caller names the least role the action needs;
    there is no default to forget.
    """
    return _checked_access(repo, project_id, operator_id, minimum)[1]


def _checked_access(repo, project_id, operator_id, minimum):
    """``(project, role)`` after the same checks, in one read."""
    if minimum not in ROLES:
        raise ValueError(f"Unknown role {minimum!r}")
    access = repo.project_access(project_id, operator_id)
    if access is None:
        raise ProjectNotFound(project_id)
    project, role = access
    if role is None:
        raise NotAMember(f"{operator_id} is not a member of {project_id}")
    if not role_allows(role, minimum):
        raise NotPermitted(f"This needs the {minimum} role; you are {role}.")
    return project, role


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
    return [
        {
            "short_number": o.short_number,
            "serial_number": o.serial_number,
            "status": joint_status(o),
            "photos": o.photos,
            "photos_read": o.photos_read,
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
        }
        for o in repo.joint_overview(project_id)
    ]


# The sheets a complete joint produces, and what a Merit inspection is built
# from. upload.py maps each to its layout.
INSPECTION_SHEETS = ("BOX", "PIN", "MAIN_TUBE")

# Where a joint has got to, furthest first. Keys are stable (the interface
# and the API use them); labels belong to whoever displays them.
JOINT_STATUSES = (
    "uploaded",
    "upload_failed",
    "upload_pending",
    "approved",
    "sheets_ready",
    "read",
    "reading",
    "found",
    "no_photos",
)


def joint_status(o) -> str:
    """One word for where a joint has got to, from its overview row.

    The furthest stage reached wins: a joint whose upload failed is shown as
    that, not as "approved", because the failure is what needs attention.
    """
    if o.merit_status == "saved":
        return "uploaded"
    if o.merit_status == "failed":
        return "upload_failed"
    if o.merit_status == "pending":
        return "upload_pending"
    if o.all_approved and set(INSPECTION_SHEETS) <= set(o.sheet_types):
        return "approved"
    if o.sheet_types:
        return "sheets_ready"
    if o.photos and o.photos_read == o.photos:
        return "read"
    if o.photos_read:
        return "reading"
    if o.photos:
        return "found"
    return "no_photos"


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
                "vision_model": rec.vision_model,
                "finding_count": len(rec.findings.get("findings") or []),
                "recorded_at": rec.created_at.isoformat() if rec.created_at else None,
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
                "occurred_at": e["occurred_at"].isoformat()
                if hasattr(e["occurred_at"], "isoformat")
                else e["occurred_at"],
                "detail": e.get("detail") or {},
            }
            for e in repo.audit_for(joint.id)
        ],
    }


# ---------------------------------------------------------------------------
# The joint review page
# ---------------------------------------------------------------------------


def finding_rows(findings: list, photo_type: str | None, riser_model: str) -> list:
    """What each finding means, for showing beside the text that produced it.

    One row per finding: the component's name, its condition, and the text
    it puts on the sheet, computed by the same renderer that fills the sheet
    so the preview cannot disagree with the spreadsheet. RH photos, and
    anything the renderer cannot place, fall back to a plain-language
    description.
    """
    model = get_riser_model(riser_model)
    spec = model.spec
    objects = [finding_from_dict(d) for d in findings]
    portions, dropped = {}, set()
    side = {"BOX": "Box", "PIN": "Pin"}.get(photo_type or "")
    if side:
        try:
            portions, dropped = render_finding_portions(objects, model.config(side), spec)
        except Exception:
            portions, dropped = {}, set()

    rows = []
    for d, f in zip(findings, objects, strict=True):
        raw = f.raw_text or ""
        if raw in portions:
            notes = portions[raw]
        elif raw in dropped:
            notes = "Not on this side's sheet: ignored"
        else:
            try:
                notes = describe_finding(f, spec=spec) or ""
            except Exception:
                notes = ""
        code = resolve_component(f.component, spec) if f.component else ""
        rows.append(
            {
                "raw_text": raw,
                "component": code,
                "component_name": spec.components.get(code, f.component or "?"),
                # False when the text names no component this riser model has:
                # nothing from the row would reach a sheet.
                "recognised": code in spec.components,
                "condition": f.condition,
                "notes": notes,
                "warnings": list(d.get("warnings") or []),
            }
        )
    return rows


def preview_lines(
    lines: list, photo_type: str | None, riser_model: str, current: list | None = None
) -> list:
    """What each line an operator is typing would mean, before saving.

    One entry per line, in order, so the page can update each row beside
    the box being typed in: None for a blank line, ``{"error": ...}`` for a
    line that cannot be read, otherwise the same row :func:`finding_rows`
    gives a saved finding.
    """
    spec = get_riser_model(riser_model).spec
    unused = list(current or [])
    parsed = []
    for line in (raw.strip() for raw in lines):
        if not line:
            parsed.append(None)
            continue
        kept = next((d for d in unused if (d.get("raw_text") or "") == line), None)
        if kept is not None:
            unused.remove(kept)
            parsed.append(kept)
            continue
        try:
            parsed.append(finding_to_dict(parse_finding(line, spec=spec)))
        except Exception as e:
            parsed.append({"error": f"Could not read this line: {e}"})
    readable = [d for d in parsed if d is not None and "error" not in d]
    rows = iter(finding_rows(readable, photo_type, riser_model))
    return [None if d is None else d if "error" in d else next(rows) for d in parsed]


def _findings_from_lines(lines: list, riser_model: str, current: list):
    """Lines of inspector shorthand back into findings.

    A line identical to one already on record keeps that finding as the
    model interpreted it: re-parsing would lose whatever the model read off
    the photo that the text alone does not carry. Only changed or new lines
    are parsed.
    """
    spec = get_riser_model(riser_model).spec
    unused = list(current)
    findings, errors = [], []
    for line in (raw.strip() for raw in lines):
        if not line:
            continue
        kept = next((d for d in unused if (d.get("raw_text") or "") == line), None)
        if kept is not None:
            unused.remove(kept)
            findings.append(kept)
            continue
        try:
            findings.append(finding_to_dict(parse_finding(line, spec=spec)))
        except Exception as e:
            errors.append((line, f"Could not read this line: {e}"))
    return findings, errors


def _ensure_editable(repo: Repository, joint) -> None:
    if any(u.status == "saved" for u in repo.merit_uploads_for(joint.id)):
        raise JointLocked(
            f"{joint.short_number} has been uploaded to Merit and can no longer be changed here."
        )


def _joint_for_editing(repo, project_id, short_number, operator_id):
    require_role(repo, project_id, operator_id, "editor")
    joint = repo.find_joint(project_id, short_number)
    if joint is None:
        raise JointNotFound(short_number)
    _ensure_editable(repo, joint)
    return joint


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
    joint = _joint_for_editing(repo, project_id, short_number, operator_id)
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
            findings, errors = _findings_from_lines(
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

    generation = _rebuild_if_complete(repo, joint, project_id, short_number, operator_id, drive)
    return {"saved": saved, "generation": generation, "displaced": displaced}


def reread_photo(
    repo: Repository,
    drive,
    extractor,
    project_id: str,
    short_number: str,
    photo_id: str,
    operator_id: str,
    rotation: int = 0,
):
    """Have the vision model read one photo again, optionally turned first.

    The new reading becomes the current version; everything before it,
    corrections included, stays in the history and can be restored. Sheets
    are rebuilt when the joint has all four types.
    """
    joint = _joint_for_editing(repo, project_id, short_number, operator_id)
    photo = repo.get_photo(photo_id)
    if photo is None or photo.joint_id != joint.id:
        raise JointNotFound(short_number)
    record = read_photo(
        repo,
        drive,
        extractor,
        project_id,
        short_number,
        photo,
        operator_id=operator_id,
        rotation=rotation,
    )
    return {
        "record": record,
        "generation": _rebuild_if_complete(
            repo, joint, project_id, short_number, operator_id, drive
        ),
    }


def _rebuild_if_complete(repo, joint, project_id, short_number, operator_id, drive):
    """Rebuild the joint's sheets if all four types are read; else None."""
    if PHOTO_TYPES.issubset(repo.latest_extractions(joint.id)):
        return generate_sheets(repo, project_id, short_number, operator_id=operator_id, drive=drive)
    return None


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
    joint = _joint_for_editing(repo, project_id, short_number, operator_id)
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


def rebuild_sheets(
    repo: Repository, project_id: str, short_number: str, operator_id: str, drive=None
):
    """Build the joint's sheets again from its current findings, on request."""
    joint = _joint_for_editing(repo, project_id, short_number, operator_id)
    missing = PHOTO_TYPES - set(repo.latest_extractions(joint.id))
    if missing:
        raise ValueError(
            "Sheets need all four photo types read; missing " + ", ".join(sorted(missing)) + "."
        )
    return generate_sheets(repo, project_id, short_number, operator_id=operator_id, drive=drive)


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
    joint = _joint_for_editing(repo, project_id, short_number, operator_id)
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


def needs_attention(row: dict) -> bool:
    """Whether a person should look at this joint before anything moves on.

    A failed or unresolved upload; sheets built from findings that carry
    warnings; or every photo read and still an angle missing — which means a
    photo's angle was misread, and nothing more will happen on its own.
    """
    if row["status"] in ("upload_failed", "upload_pending"):
        return True
    if row["status"] == "sheets_ready" and row["warning_count"]:
        return True
    return row["status"] == "read" and len(row["photo_types"]) < 4


def next_step(row: dict) -> str:
    """One sentence on what this joint is waiting for."""
    status = row["status"]
    if status == "uploaded":
        return "Uploaded to Merit. The record is locked."
    if status == "upload_failed":
        return "The Merit upload failed. See History for what is in Merit."
    if status == "upload_pending":
        return "An upload is in progress, or never reported back."
    if status == "approved":
        return "Approved. It will be uploaded to Merit."
    if status == "sheets_ready":
        if row["warning_count"]:
            return (
                f"Check the {row['warning_count']} warning(s) against the "
                f"photos, correct anything wrong, then approve."
            )
        return "No warnings. Check the sheets, then approve."
    missing = [t for t in ("BOX", "PIN", "RH BOX", "RH PIN") if t not in row["photo_types"]]
    if status in ("read", "reading") and row["photos_read"] == row["photos"]:
        return (
            "Every photo is read, but none is marked "
            + ", ".join(missing)
            + ". Check each photo's type."
        )
    if status in ("found", "reading"):
        return "Photos waiting to be read: on the next automatic pass, or Process now."
    return "No photos in this joint's Drive folder yet."


def joint_review(repo: Repository, project_id: str, short_number: str, operator_id: str) -> dict:
    """Everything the review page shows about one joint."""
    project, role = _checked_access(repo, project_id, operator_id, "viewer")
    joint = repo.find_joint(project_id, short_number)
    if joint is None:
        raise JointNotFound(short_number)

    queue = _queue(repo, project_id)
    row = next(r for r in queue if r["short_number"] == short_number)
    photos = repo.photos_for(joint.id)
    latest = repo.latest_extractions(joint.id)

    angles = []
    for ptype in ("BOX", "PIN", "RH BOX", "RH PIN"):
        rec = latest.get(ptype)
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
        angles.append(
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
            }
        )
    shown = {a["photo"].id for a in angles if a["photo"]}
    read_ids = {e.photo_id for e in repo.extraction_history(joint.id)}
    unplaced = [
        {
            "photo": ph,
            "photo_version": ph.drive_version,
            # Read but not placed (angle unknown, or displaced by
            # another photo of the same angle) vs never read at all.
            "read": ph.id in read_ids,
        }
        for ph in photos
        if ph.id not in shown
    ]

    from lib import inspectors

    sheets = current_sheets(repo, joint.id)
    latest_ids = {a["extraction"].id for a in angles if a["extraction"]}
    stale = bool(sheets) and any(
        {b.get("extraction_id") for b in (s.built_from or [])} != latest_ids
        for s in sheets.values()
    )
    return {
        "project": project,
        "role": role,
        "joint": joint,
        "row": row,
        "queue": queue,
        "angles": angles,
        "unplaced": unplaced,
        "sheets": sheets,
        # Built from findings that have since changed: shown, not hidden.
        "sheets_stale": stale,
        "claim": repo.get_claim(joint.id),
        "locked": row["status"] == "uploaded",
        "next_step": next_step(row),
        "inspectors": inspectors.list_active(),
    }


# ---------------------------------------------------------------------------
# Keeping a joint in step with Drive while someone looks at it
# ---------------------------------------------------------------------------


def check_joint_drive(
    repo: Repository, drive, project_id: str, short_number: str, operator_id: str
):
    """Look at the joint's Drive folder now and record what changed.

    Anyone who can see the joint may cause this: it reads Drive and records
    what is there, which is what the periodic pass would do anyway, and costs
    nothing. Reading new photos costs money and is :func:`read_new_photos`.
    """
    from .reconcile import sync_joint

    project, _ = _checked_access(repo, project_id, operator_id, "viewer")
    joint = repo.find_joint(project_id, short_number)
    if joint is None:
        raise JointNotFound(short_number)
    return sync_joint(repo, drive, project, joint)


def read_new_photos(
    repo: Repository, drive, extractor, project_id: str, short_number: str, operator_id: str
) -> dict:
    """Read every photo of this joint not yet read at its current content,
    then rebuild the sheets if all four types are read."""
    joint = _joint_for_editing(repo, project_id, short_number, operator_id)
    photos = {p.id: p for p in repo.photos_for(joint.id)}
    pending = [pid for pid in repo.pending_extraction(project_id) if pid in photos]
    read, failed = [], []
    for pid in pending:
        try:
            read.append(
                read_photo(
                    repo,
                    drive,
                    extractor,
                    project_id,
                    short_number,
                    photos[pid],
                    operator_id=operator_id,
                )
            )
        except Exception as e:
            failed.append(f"{photos[pid].filename}: {e}")
    generation = (
        _rebuild_if_complete(repo, joint, project_id, short_number, operator_id, drive)
        if read
        else None
    )
    return {"read": read, "failed": failed, "generation": generation}
