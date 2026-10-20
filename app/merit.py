"""Merit: the gate, and what lies past it — approval, then upload.

Approval and upload are the only steps a person must stand behind
(ADR-0009). Everything before them is reversible and runs unattended;
upload creates a record in a client-visible system that this one cannot
take back. So this module is strict where the rest is forgiving:

  * Nothing is sent unless every sheet is approved, and approved *as it is
    now* — an operator approves the exact sheets they reviewed, by hash, so
    a regeneration that lands while they are looking cannot be approved by
    accident.

  * What is sent is read back from the approved files themselves, and their
    bytes must still hash to what was recorded. A sheet edited by hand in
    Drive since it was generated is refused rather than uploaded, because
    "exactly which spreadsheet went to Merit" would otherwise stop being
    answerable (ADR-0011).

  * The attempt is recorded before Merit is touched, and every step after is
    recorded as it happens (ADR-0012). Merit's API creates a blank inspection
    and then fills it, and neither can be undone from here, so the one thing
    that must never happen is Merit holding an inspection this system has no
    record of making.

Approval is permission to upload. In an Assisted project an operator gives
it; in an Autonomous one the system gives it for clean joints. Either way the
upload itself is mechanical, and the unattended pass carries it out.
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from typing import Protocol

from lib.merit.client import MeritAPIError
from lib.merit.payload import RISER_TYPE_FOR_MODEL, build_merit_payload
from lib.riser_model import get_riser_model
from lib.writer import read_filled_sheet

from .access import ProjectNotFound, checked_access, require_role
from .inspection.joint import INSPECTION_SHEETS, JointRecord
from .inspection.review import review_queue
from .projects import sync_config
from .repository import Repository, UploadInProgress


class MeritUnavailable(Exception):
    """Merit could not be reached or would not let us in."""


class Merit(Protocol):
    def riser_lookup(self, site_id: str) -> dict:
        """``{serial_number: riser_id}`` for every riser at the site."""
        ...

    def create_inspection(self, riser_id: str, kind: str = "standard") -> dict:
        """Have Merit create a blank inspection; returns its template.

        Not idempotent and cannot be undone from here: every call leaves an
        inspection in Merit. Callers record the attempt before calling.
        """
        ...

    def save_inspection(self, payload: dict) -> None:
        """Send the filled inspection. Raises if Merit does not accept it."""
        ...


# The layout each inspection sheet is read back with. All three or nothing
# (JointRecord.approved): an inspection with a side missing is a partial
# record in a system that shows it to the client as complete.
SHEET_LAYOUTS = dict(zip(INSPECTION_SHEETS, ("Box", "Pin", "MainTube"), strict=True))

INSPECTION_KIND = "standard"


class ApprovalRefused(Exception):
    """The sheets cannot be approved as asked. Nothing was changed."""


class UploadRefused(Exception):
    """The joint is not ready to upload. Nothing was sent to Merit."""


class UploadFailed(Exception):
    """Merit was written to and the attempt did not complete.

    Unlike a refusal, this may have left something behind in Merit — the
    attempt's record names the inspection, if one was created.
    """

    def __init__(self, message: str, upload_id: str, inspection_id: str | None = None):
        super().__init__(message)
        self.upload_id = upload_id
        self.inspection_id = inspection_id


# ---------------------------------------------------------------------------
# Approval
# ---------------------------------------------------------------------------


def approve_joint(
    repo: Repository, project_id: str, short_number: str, operator_id: str, reviewed: dict
) -> int:
    """An operator accepts a joint's sheets, as they reviewed them.

    ``reviewed`` maps each sheet type to the content hash the operator was
    looking at. If any no longer matches the current sheet — because the
    unattended pass regenerated the joint in the meantime — nothing is
    approved, and the operator reviews again.
    """
    require_role(repo, project_id, operator_id, "reviewer")
    record = JointRecord(repo, repo.get_or_create_joint(project_id, short_number))
    joint = record.joint
    if record.missing_sheets:
        raise ApprovalRefused(f"No {', '.join(record.missing_sheets)} sheet to approve yet.")
    if record.replaced_types:
        # The findings describe a photo that is not in Drive any more.
        raise ApprovalRefused(record.replaced_message())
    if record.sheets_stale:
        # Approving these would send Merit sheets that disagree with the
        # findings on record.
        raise ApprovalRefused(
            "These sheets were built from earlier findings. Rebuild them, then approve."
        )
    changed = record.changed_since(reviewed)
    if changed:
        raise ApprovalRefused(f"{', '.join(changed)} changed since it was reviewed; review again.")

    sheets = record.inspection_sheets()
    with repo.transaction():
        count = repo.approve_sheets([s.id for s in sheets], operator_id)
        repo.add_audit(
            event="joint.approved",
            actor="operator",
            project_id=project_id,
            joint_id=joint.id,
            operator_id=operator_id,
            detail={"sheets": _describe(sheets)},
        )
    return count


def approve_joints(repo: Repository, project_id: str, shorts: list, operator_id: str) -> dict:
    """Approve several joints' sheets as they are now (the dashboard's bulk action).

    Each joint goes through :func:`approve_joint` with its current sheets, so
    the same rules hold: all three sheets, built from the current findings.
    Joints those rules refuse are skipped with the reason, not forced.
    """
    require_role(repo, project_id, operator_id, "reviewer")
    approved, skipped = [], []
    for short in shorts:
        joint = repo.find_joint(project_id, short)
        if joint is None:
            skipped.append((short, "no such joint"))
            continue
        record = JointRecord(repo, joint)
        if record.locked:
            skipped.append((short, "already in Merit"))
            continue
        if record.approved:
            skipped.append((short, "already approved"))
            continue
        current = {t: sheet.content_hash for t, sheet in record.sheets.items()}
        try:
            approve_joint(repo, project_id, short, operator_id, current)
        except ApprovalRefused as e:
            skipped.append((short, str(e)))
            continue
        approved.append(short)
    return {"approved": approved, "skipped": skipped}


def upload_joints(
    repo: Repository, drive, merit, project_id: str, shorts: list, operator_id: str
) -> dict:
    """Upload several approved joints to Merit (the dashboard's bulk action).

    The site's risers are looked up once. A joint that is not ready is
    skipped with the reason; if Merit cannot be reached, the rest wait.
    """
    project, _ = checked_access(repo, project_id, operator_id, "reviewer")
    uploaded, skipped, failed = [], [], []
    lookup = None
    for short in shorts:
        joint = repo.find_joint(project_id, short)
        if joint is None or not ready_for_upload(repo, joint):
            skipped.append((short, "not approved, or already sent"))
            continue
        blockers = upload_blockers(project, joint)
        if blockers:
            skipped.append((short, blockers[0]))
            continue
        try:
            if lookup is None:
                lookup = merit.riser_lookup(project.merit_site_id)
            record = upload_joint(
                repo, drive, merit, project_id, short, operator_id, riser_lookup=lookup
            )
        except UploadRefused as e:
            skipped.append((short, str(e)))
            continue
        except UploadFailed as e:
            failed.append((short, str(e)))
            continue
        except (MeritAPIError, MeritUnavailable) as e:
            failed.append((short, f"Merit could not be reached: {e}"))
            break
        uploaded.append((short, record.inspection_id))
    return {"uploaded": uploaded, "skipped": skipped, "failed": failed}


def gate_status(record: JointRecord, project) -> dict:
    """Where a joint stands at the gate: approval, then Merit. For showing it.

    Reads only what ``record`` already holds, so the joint page pays nothing
    extra for it.
    """
    approvals = [s for s in record.sheets.values() if s.approved_at is not None]
    last_approval = max(approvals, key=lambda s: s.approved_at) if approvals else None
    uploads = record.uploads
    return {
        "sheets_complete": not record.missing_sheets,
        "stale": record.sheets_stale,
        "approved": record.approved,
        # A photo replaced after it was read: approval waits for it.
        "replaced": record.replaced_message() if record.replaced_types else None,
        # Approved before the photo changed: shown, but it no longer counts.
        "approval_withdrawn": bool(record.replaced_types)
        and not record.missing_sheets
        and not record.unapproved_sheets,
        # None with an approval means the system approved (Autonomous).
        "approved_by": last_approval.approved_by if last_approval else None,
        "approved_at": last_approval.approved_at if last_approval else None,
        "warnings": len(record.warnings()),
        "hashes": {t: s.content_hash for t, s in record.sheets.items()},
        "attempt": uploads[-1] if uploads else None,
        "uploaded": next((u for u in reversed(uploads) if u.status == "saved"), None),
        "blockers": upload_blockers(project, record.joint),
    }


def uploads_overview(repo: Repository, project_id: str, operator_id: str) -> dict:
    """The project's joints past the gate, grouped by what they need.

    ``waiting``: approved, never sent. ``attention``: the latest attempt
    failed or never reported back — a person decides, since retrying alone
    could leave another blank inspection in Merit. ``uploaded``: in Merit.
    """
    rows = review_queue(repo, project_id, operator_id)
    latest, saved = {}, {}
    for attempt in repo.project_merit_uploads(project_id):  # oldest first
        latest[attempt.joint_id] = attempt
        if attempt.status == "saved":
            saved[attempt.joint_id] = attempt
    groups: dict = {"waiting": [], "attention": [], "uploaded": []}
    for row in rows:
        attempt = latest.get(row["joint_id"])
        if row["status"] == "approved":
            groups["waiting"].append({"row": row, "attempt": attempt})
        elif row["status"] in ("upload_failed", "upload_pending"):
            groups["attention"].append(
                {"row": row, "attempt": attempt, "uploaded": saved.get(row["joint_id"])}
            )
        elif row["status"] == "uploaded":
            groups["uploaded"].append({"row": row, "attempt": saved.get(row["joint_id"])})
    return groups


def ready_for_upload(repo: Repository, joint) -> bool:
    """Approved, complete, and never attempted.

    What the unattended pass asks before uploading. A joint with any earlier
    attempt — saved, failed or unresolved — is left to an operator: retrying
    a failure unattended would leave a fresh blank inspection in Merit every
    hour.
    """
    record = JointRecord(repo, joint)
    return record.approved and not record.uploads


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------


def upload_joint(
    repo: Repository,
    drive,
    merit,
    project_id: str,
    short_number: str,
    operator_id: str | None = None,
    force: bool = False,
    riser_lookup: dict | None = None,
):
    """Send a joint's approved sheets to Merit. Returns the attempt's record.

    ``operator_id`` None means the system is uploading (the unattended
    pass). ``force`` is an operator's override: upload again although the
    joint was uploaded before, or although an earlier attempt never reported
    back. It is never set unattended.

    ``riser_lookup`` lets a caller uploading many joints fetch the site's
    risers once rather than per joint.
    """
    project = repo.get_project(project_id)
    if project is None:
        raise ProjectNotFound(project_id)
    if operator_id is not None:
        require_role(repo, project_id, operator_id, "reviewer")
    # Merit matches on the serial number: take it from the config file as
    # it is now, not as it was at the last check (ADR-0017).
    sync_config(repo, drive, project, force=True)
    joint = repo.get_or_create_joint(project_id, short_number)

    model, sheets = _check_ready(repo, project, joint, force)
    fills = _read_approved(drive, model, sheets)
    riser_id = _find_riser(merit, project, joint, riser_lookup)
    upload = _record_attempt(repo, project_id, joint, operator_id, riser_id, sheets, force)
    inspection_id, payload = _send(
        repo, merit, project_id, joint, operator_id, upload, model, riser_id, fills
    )

    with repo.transaction():
        repo.finish_merit_upload(upload.id, "saved", payload=payload)
        repo.add_audit(
            event="merit.uploaded",
            actor=_actor(operator_id),
            project_id=project_id,
            joint_id=joint.id,
            operator_id=operator_id,
            detail={
                "upload_id": upload.id,
                "inspection_id": inspection_id,
                "riser_id": riser_id,
                "sheets": _describe(sheets),
            },
        )
    return next(u for u in repo.merit_uploads_for(joint.id) if u.id == upload.id)


def _actor(operator_id):
    return "operator" if operator_id else "system"


def upload_blockers(project, joint) -> list:
    """What stops this joint going to Merit that no approval can fix."""
    blockers = []
    if not project.merit_site_id:
        blockers.append("The project has no Merit site set.")
    if not joint.serial_number:
        blockers.append(f"{joint.short_number} has no serial number; import the joint dictionary.")
    model = get_riser_model(project.riser_model)
    if model.name not in RISER_TYPE_FOR_MODEL:
        blockers.append(f"Merit upload is not supported for {model.name}.")
    return blockers


def _check_ready(repo, project, joint, force):
    """Step 1: everything that can be checked without Merit."""
    blockers = upload_blockers(project, joint)
    if blockers:
        raise UploadRefused(blockers[0])
    model = get_riser_model(project.riser_model)

    record = JointRecord(repo, joint)
    if record.missing_sheets:
        raise UploadRefused(f"No {', '.join(record.missing_sheets)} sheet yet.")
    if record.unapproved_sheets:
        raise UploadRefused(f"{', '.join(record.unapproved_sheets)} not approved.")
    if record.replaced_types:
        raise UploadRefused(record.replaced_message())
    if not force:
        _refuse_if_attempted(record.uploads)
    return model, record.inspection_sheets()


def _read_approved(drive, model, sheets):
    """Step 2: read back exactly what was approved, refusing hand edits."""
    fills = {}
    for sheet in sheets:
        if not sheet.drive_file_id:
            raise UploadRefused(f"The {sheet.type} sheet was never filed in Drive.")
        content = drive.download(sheet.drive_file_id)
        if hashlib.sha256(content).hexdigest() != sheet.content_hash:
            raise UploadRefused(
                f"The {sheet.type} sheet has been edited in Drive since it was "
                f"generated. Correct the findings instead, so the record and "
                f"the upload agree."
            )
        fills[sheet.type] = _read_fill(content, model.config(SHEET_LAYOUTS[sheet.type]))
    return fills


def _find_riser(merit, project, joint, riser_lookup):
    """Step 3: the joint's riser record at the project's Merit site."""
    lookup = riser_lookup if riser_lookup is not None else merit.riser_lookup(project.merit_site_id)
    riser_id = lookup.get(joint.serial_number.strip())
    if not riser_id:
        raise UploadRefused(f"Serial {joint.serial_number} is not a riser at this Merit site.")
    return riser_id


def _record_attempt(repo, project_id, joint, operator_id, riser_id, sheets, force):
    """Step 4: record the attempt before Merit is written to (ADR-0012)."""
    with repo.transaction():
        prior = repo.merit_uploads_for(joint.id)
        if not force:
            # Again, inside the transaction: another upload may have finished
            # since step 1, and the pending-row index only stops two that
            # overlap, not one that follows the other.
            _refuse_if_attempted(prior)
        for stale in (u for u in prior if u.status == "pending"):
            repo.finish_merit_upload(stale.id, "abandoned", error="Overridden by an operator.")
            repo.add_audit(
                event="merit.upload_abandoned",
                actor=_actor(operator_id),
                project_id=project_id,
                joint_id=joint.id,
                operator_id=operator_id,
                detail={"upload_id": stale.id, "inspection_id": stale.inspection_id},
            )
        try:
            upload = repo.start_merit_upload(joint.id, riser_id, _describe(sheets), operator_id)
        except UploadInProgress:
            raise UploadRefused(f"An upload of {joint.short_number} is already running.") from None
        repo.add_audit(
            event="merit.upload_started",
            actor=_actor(operator_id),
            project_id=project_id,
            joint_id=joint.id,
            operator_id=operator_id,
            detail={
                "upload_id": upload.id,
                "riser_id": riser_id,
                "sheets": _describe(sheets),
                "forced": force,
            },
        )
    return upload


def _send(repo, merit, project_id, joint, operator_id, upload, model, riser_id, fills):
    """Step 5: write to Merit, recording each step as it lands."""
    inspection_id, payload = None, None
    try:
        template = merit.create_inspection(riser_id, INSPECTION_KIND)
        inspection_id = template["data"]["inspection"]["id"]
        with repo.transaction():
            repo.set_merit_inspection(upload.id, inspection_id)
            repo.add_audit(
                event="merit.inspection_created",
                actor=_actor(operator_id),
                project_id=project_id,
                joint_id=joint.id,
                operator_id=operator_id,
                detail={"upload_id": upload.id, "inspection_id": inspection_id},
            )
        payload = build_merit_payload(
            template,
            fills["BOX"],
            fills["PIN"],
            fills["MAIN_TUBE"],
            model.config("Box"),
            model.config("Pin"),
            model.config("MainTube"),
            expected_model=model.name,
            expected_inspection_kind=INSPECTION_KIND,
        )
        merit.save_inspection(payload)
    except Exception as e:
        error = f"{type(e).__name__}: {e}"[:2000]
        with repo.transaction():
            repo.finish_merit_upload(upload.id, "failed", payload=payload, error=error)
            repo.add_audit(
                event="merit.upload_failed",
                actor=_actor(operator_id),
                project_id=project_id,
                joint_id=joint.id,
                operator_id=operator_id,
                detail={"upload_id": upload.id, "inspection_id": inspection_id, "error": error},
            )
        raise UploadFailed(error, upload.id, inspection_id) from e
    return inspection_id, payload


# ---------------------------------------------------------------------------


def _refuse_if_attempted(prior) -> None:
    saved = [u for u in prior if u.status == "saved"]
    if saved:
        raise UploadRefused(
            f"Already uploaded as Merit inspection {saved[-1].inspection_id}. "
            f"Uploading again creates a second inspection; force it if that "
            f"is intended."
        )
    pending = [u for u in prior if u.status == "pending"]
    if pending:
        where = (
            f"inspection {pending[-1].inspection_id}"
            if pending[-1].inspection_id
            else "no inspection id yet"
        )
        raise UploadRefused(
            f"An earlier upload never reported back ({where}). Check Merit, "
            f"then force a new upload if nothing arrived."
        )


def _describe(sheets) -> list:
    return [
        {
            "sheet_id": s.id,
            "type": s.type,
            "content_hash": s.content_hash,
            "drive_file_id": s.drive_file_id,
        }
        for s in sheets
    ]


def _read_fill(content: bytes, config: dict):
    """Cell values back out of an approved sheet's bytes."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sheet.xlsx"
        path.write_bytes(content)
        return read_filled_sheet(path, config)
