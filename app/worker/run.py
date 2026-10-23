"""The unattended pass — what runs when nobody is watching.

Started on a schedule (see ``render.yaml``). It calls the core in
process rather than going over HTTP, which is why it needs no credentials of
its own: the HTTP layer is what demands a signed-in operator, and there is no
operator here. Work it does is attributed to the system, which is a different
fact from work a person did and is recorded as such (ADR-0006).

The pass is idempotent and safe to interrupt. Run it twice, or kill it halfway,
and nothing is duplicated or lost — every step asks the database what still
needs doing rather than carrying a plan forward from an earlier step. A crashed
run costs the work that was in flight and nothing else.

Per project:

  1. reconcile against Drive              — cheap; finds new photographs
  2. extract whatever lacks findings      — the expensive step, and bounded
  3. generate sheets for joints that are complete and out of date
  4. Autonomous projects only: approve the clean joints, flag the rest
  5. upload approved joints to Merit that have never been attempted
  6. file the daily report, once it is 18:00 in the project's time zone
  7. copy the audit trail into the project's Drive folder

Step 4 is the only place the autonomy setting changes anything, which is what
ADR-0009 says it should be: everything before the gate happens either way, and
only the gate moves. Step 5 does not care who approved a joint — an operator
in an Assisted project, or the system in an Autonomous one. Approval is the
permission; the upload is mechanical.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from ..drive_sync import ReconcileResult, reconcile_project
from ..inspection.extraction import read_photo
from ..inspection.joint import JointRecord
from ..inspection.sheets import generate_sheets
from ..merit import UploadRefused, ready_for_upload, upload_joint
from ..projects import sync_config
from ..reports import daily

logger = logging.getLogger(__name__)

# Where the audit copy lives. The leading underscore keeps reconcile from
# mistaking it for a joint folder.
AUDIT_FOLDER = "_audit"


@dataclass
class ProjectRun:
    project_id: str
    name: str = ""
    reconciled: bool = False
    extracted: int = 0
    extraction_failures: int = 0
    generated: int = 0
    approved: int = 0
    flagged: int = 0
    uploaded: int = 0
    upload_failures: int = 0
    audit_exported: bool = False
    report_filed: bool = False
    errors: list = field(default_factory=list)


# ---------------------------------------------------------------------------


def run_project(
    repo, drive, extractor, project_id: str, max_extractions: int | None = None, merit=None
) -> ProjectRun:
    """One project's unattended pass.

    ``max_extractions`` bounds what a single run will spend. Two thousand
    photographs dropped into a folder should not become one unbounded run; the
    next pass picks up where this one stopped, because the queue is a question
    asked of the database each time rather than something held in memory.

    ``merit`` None skips uploading entirely — a deployment with no Merit
    account configured still extracts and generates.
    """
    project = repo.get_project(project_id)
    if project is None:
        return ProjectRun(project_id, errors=[f"No project {project_id!r}."])
    run = ProjectRun(project_id, name=project.name)

    result = reconcile_project(repo, drive, project_id)
    if result.error:
        # Nothing after this can be trusted: the database no longer reflects
        # Drive, so extracting or generating would act on a stale picture.
        run.errors.append(f"reconcile: {result.error}")
        return run
    run.reconciled = True
    config = sync_config(repo, drive, project, force=True)
    if config.error:
        run.errors.append(f"config file: {config.error}")

    _extract_pending(repo, drive, extractor, project, run, max_extractions)
    for joint in repo.list_joints(project_id):
        _build_and_gate(repo, drive, project, joint, run)
    if merit is not None and project.merit_site_id:
        _upload_approved(repo, drive, merit, project, run)
    try:
        # After everything else, so the evening report shows the pass's work.
        run.report_filed = daily.file_if_due(repo, drive, project, datetime.now(UTC)) is not None
    except Exception as e:
        run.errors.append(f"daily report: {e}")
        logger.exception("daily report failed for %s", project_id)
    try:
        export_audit(repo, drive, project)
        run.audit_exported = True
    except Exception as e:
        run.errors.append(f"audit export: {e}")
        logger.exception("audit export failed for %s", project_id)
    return run


def _extract_pending(repo, drive, extractor, project, run, max_extractions) -> None:
    """Read every photo owed a reading, up to this pass's limit.

    Not the photos of a joint in Merit: its record is locked, and a photo
    replaced after the upload stays marked replaced for a person to see,
    rather than changing what was sent. Left out before the limit is taken,
    so such photos can never use up a pass's share.
    """
    joints_by_id = {j.id: j for j in repo.list_joints(project.id)}
    locked = {jid for jid, j in joints_by_id.items() if JointRecord(repo, j).locked}
    pending = [
        pid
        for pid in repo.pending_extraction(project.id)
        if (photo := repo.get_photo(pid)) is not None and photo.joint_id not in locked
    ]
    if max_extractions is not None:
        pending = pending[:max_extractions]
    for photo_id in pending:
        try:
            _extract_one(repo, drive, extractor, project, joints_by_id, photo_id)
            run.extracted += 1
        except Exception as e:
            # One unreadable photograph must not stop the pass. It stays in
            # the queue, is tried again next time, and stays visible here
            # rather than being dropped.
            run.extraction_failures += 1
            run.errors.append(f"extract {photo_id}: {e}")
            logger.exception("extraction failed for photo %s", photo_id)


def _build_and_gate(repo, drive, project, joint, run) -> None:
    """Build a complete joint's out-of-date sheets; in an Autonomous project,
    approve them if nothing warns, or flag the joint for a person."""
    record = JointRecord(repo, joint)
    if record.locked or not record.needs_sheets():
        # In Merit; or not every type read yet, or the sheets already match.
        return
    try:
        outcome = generate_sheets(repo, project.id, joint.short_number, drive=drive)
    except Exception as e:
        run.errors.append(f"generate {joint.short_number}: {e}")
        logger.exception("generation failed for %s", joint.short_number)
        return
    run.errors.extend(f"{joint.short_number}: {e}" for e in outcome.errors)
    if not outcome.written:
        return
    run.generated += 1
    if project.autonomy == "autonomous":
        _autonomous_gate(repo, project, record, run)


def _autonomous_gate(repo, project, record, run) -> None:
    """Earned autonomy is not blanket autonomy: a joint the model was unsure
    about still goes to a person (ADR-0009)."""
    joint = record.joint
    if JointRecord(repo, joint).missing_sheets:
        # One side done: approval, by anyone, waits for the whole joint.
        return
    warnings = record.warnings()
    if warnings:
        run.flagged += 1
        repo.add_audit(
            event="joint.flagged_for_review",
            actor="system",
            project_id=project.id,
            joint_id=joint.id,
            detail={"warnings": warnings},
        )
        return
    # Fresh: the sheets were built after the record was first read.
    fresh = JointRecord(repo, joint)
    if fresh.replaced_types:
        # Replaced while this pass worked on it: the next pass reads it.
        return
    approving = list(fresh.sheets.values())
    with repo.transaction():
        count = repo.approve_sheets([s.id for s in approving], approver_id=None)
        repo.add_audit(
            event="joint.auto_approved",
            actor="system",
            project_id=project.id,
            joint_id=joint.id,
            detail={"sheets": count, "reason": "no warnings, autonomous project"},
        )
    run.approved += 1


def run_joints(
    repo,
    drive,
    extractor,
    project_id: str,
    shorts: list,
    operator_id: str,
    read: bool = True,
    max_extractions: int | None = None,
) -> ProjectRun:
    """The dashboard's bulk actions, for the joints a person ticked.

    ``read``: look in Drive for new photos (cheap), read each ticked joint's
    photos owed a reading, then build the sheets of those now out of date. Otherwise: build every complete joint's sheets
    again from its current findings. Joints in Merit are left alone. The
    work is the person's, and recorded as theirs.
    """
    project = repo.get_project(project_id)
    if project is None:
        return ProjectRun(project_id, errors=[f"No project {project_id!r}."])
    run = ProjectRun(project_id, name=project.name)
    if read:
        result = reconcile_project(repo, drive, project_id)
        if result.error:
            run.errors.append(f"reconcile: {result.error}")
            return run
        run.reconciled = True
    wanted = set(shorts)
    joints = [j for j in repo.list_joints(project_id) if j.short_number in wanted]
    if read:
        _read_joints(repo, drive, extractor, project, joints, operator_id, run, max_extractions)
    for joint in joints:
        record = JointRecord(repo, joint)
        if record.locked or not record.buildable_sheets or (read and not record.needs_sheets()):
            continue
        try:
            outcome = generate_sheets(
                repo, project_id, joint.short_number, operator_id=operator_id, drive=drive
            )
        except Exception as e:
            run.errors.append(f"sheets {joint.short_number}: {e}")
            logger.exception("generation failed for %s", joint.short_number)
            continue
        run.errors.extend(f"{joint.short_number}: {e}" for e in outcome.errors)
        if outcome.written:
            run.generated += 1
    return run


def _read_joints(repo, drive, extractor, project, joints, operator_id, run, max_extractions):
    """Read every photo of these joints owed a reading, up to the limit."""
    pending = set(repo.pending_extraction(project.id))
    for joint in joints:
        if JointRecord(repo, joint).locked:
            continue
        for photo in repo.photos_for(joint.id):
            if photo.id not in pending:
                continue
            if (
                max_extractions is not None
                and run.extracted + run.extraction_failures >= max_extractions
            ):
                run.errors.append(
                    f"Stopped at {max_extractions} photos; run it again for the rest."
                )
                return
            try:
                read_photo(
                    repo, drive, extractor, project.id, joint.short_number, photo, operator_id
                )
                run.extracted += 1
            except Exception as e:
                run.extraction_failures += 1
                run.errors.append(f"read {joint.short_number} {photo.filename}: {e}")
                logger.exception("extraction failed for photo %s", photo.id)


def run_all(
    repo, drive, extractor, max_extractions_per_project: int | None = None, merit=None
) -> list:
    """Every active project, one after another.

    A failing project does not stop the rest. One unshared Drive folder should
    not mean nothing ran tonight.
    """
    runs = []
    for project in repo.list_active_projects():
        try:
            runs.append(
                run_project(
                    repo,
                    drive,
                    extractor,
                    project.id,
                    max_extractions=max_extractions_per_project,
                    merit=merit,
                )
            )
        except Exception as e:
            logger.exception("pass failed for project %s", project.id)
            runs.append(ProjectRun(project.id, name=project.name, errors=[str(e)]))
    return runs


def check_drives(repo, drive, min_age_seconds: int = 120) -> list:
    """Every active project's Drive check, and nothing else: no reading, no
    sheets, no uploads, so no cost but one change-stream call per project.

    Run every few minutes, so moves, renames and new photos reach every page
    within minutes rather than at the hourly pass. A project checked moments
    ago, by a dashboard opening or the hourly pass, is left alone.
    ``[(project, ReconcileResult)]``.
    """
    out = []
    for project in repo.list_active_projects():
        try:
            out.append((project, reconcile_project(repo, drive, project.id, min_age_seconds)))
        except Exception as e:
            logger.exception("Drive check failed for project %s", project.id)
            out.append((project, ReconcileResult(error=str(e))))
    return out


# ---------------------------------------------------------------------------


def _extract_one(repo, drive, extractor, project, joints_by_id, photo_id) -> None:
    photo = repo.get_photo(photo_id)
    if photo is None or not photo.drive_file_id:
        raise ValueError("photo is not backed by a Drive file")
    joint = joints_by_id.get(photo.joint_id)
    if joint is None:
        raise ValueError(f"photo belongs to unknown joint {photo.joint_id}")
    read_photo(repo, drive, extractor, project.id, joint.short_number, photo)


def _upload_approved(repo, drive, merit, project, run: ProjectRun) -> None:
    """Send every approved, never-attempted joint to Merit.

    A joint with an earlier attempt of any kind is left alone: a failure may
    have left a blank inspection in Merit, and retrying unattended would add
    another every hour. Those wait for an operator, who can see why.
    """
    lookup = None
    for joint in repo.list_joints(project.id):
        if not ready_for_upload(repo, joint):
            continue
        try:
            if lookup is None:
                # Once per project per pass, and only if something is ready.
                lookup = merit.riser_lookup(project.merit_site_id)
            upload_joint(repo, drive, merit, project.id, joint.short_number, riser_lookup=lookup)
            run.uploaded += 1
        except UploadRefused as e:
            # Nothing was sent. Usually a missing serial number; it will be
            # tried again next pass, once someone has fixed what it names.
            run.errors.append(f"upload {joint.short_number}: {e}")
        except Exception as e:
            run.upload_failures += 1
            run.errors.append(f"upload {joint.short_number}: {e}")
            logger.exception("upload failed for %s", joint.short_number)


def export_audit(repo, drive, project) -> str | None:
    """Write the project's audit trail into its own Drive folder.

    The database is authoritative; this is the recovery copy. It lives in Drive
    because the trail is the one thing that cannot be rebuilt from Drive
    (ADR-0008), so keeping a copy beside the files it describes means losing
    the database — or the database account — does not lose the record.

    It is a whole-trail rewrite each pass, which is simple and correct while
    trails are small. Anyone with edit access to the folder can alter the copy;
    that is acceptable for a recovery copy and is why the database, not this
    file, is what the history endpoint reads.
    """
    if not project.drive_folder_id:
        return None
    entries = repo.audit_for_project(project.id)
    lines = [json.dumps(e, default=str, sort_keys=True) for e in entries]
    folder = drive.create_folder(project.drive_folder_id, AUDIT_FOLDER)
    return drive.upload(
        folder, "audit.jsonl", ("\n".join(lines) + "\n").encode("utf-8"), "application/x-ndjson"
    )
