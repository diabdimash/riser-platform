"""The unattended pass — what runs when nobody is watching.

Started on a schedule (see ``render.yaml``). It calls the service layer in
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
  6. copy the audit trail into the project's Drive folder

Step 4 is the only place the autonomy setting changes anything, which is what
ADR-0009 says it should be: everything before the gate happens either way, and
only the gate moves. Step 5 does not care who approved a joint — an operator
in an Assisted project, or the system in an Autonomous one. Approval is the
permission; the upload is mechanical.
"""

from __future__ import annotations

import io
import json
import logging
from dataclasses import dataclass, field
from typing import Optional

from . import service, upload
from .reconcile import reconcile_project

logger = logging.getLogger(__name__)

# A joint is ready for sheets once all four angles have been read. Generating
# from a partial set produces a spreadsheet that is wrong rather than merely
# incomplete: a component nobody photographed is written as "not inspected" at
# condition 5, which reads as a finding, not a blank.
EXPECTED_TYPES = service.PHOTO_TYPES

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
    errors: list = field(default_factory=list)


# ---------------------------------------------------------------------------

def run_project(repo, drive, extractor, project_id: str,
                max_extractions: Optional[int] = None,
                merit=None) -> ProjectRun:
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

    # 1. Reconcile ------------------------------------------------------------
    result = reconcile_project(repo, drive, project_id)
    if result.error:
        # Nothing after this can be trusted: the database no longer reflects
        # Drive, so extracting or generating would act on a stale picture.
        run.errors.append(f"reconcile: {result.error}")
        return run
    run.reconciled = True

    # 2. Extract --------------------------------------------------------------
    pending = repo.pending_extraction(project_id)
    if max_extractions is not None:
        pending = pending[:max_extractions]

    joints_by_id = {j.id: j for j in repo.list_joints(project_id)}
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

    # 3 & 4. Generate, then the gate -------------------------------------------
    for joint in repo.list_joints(project_id):
        latest = repo.latest_extractions(joint.id)
        if not EXPECTED_TYPES.issubset(latest):
            continue                      # not every angle read yet
        if not _out_of_date(repo, joint, latest):
            continue                      # sheets already match these findings

        try:
            outcome = service.generate_sheets(repo, project_id,
                                              joint.short_number, drive=drive)
        except Exception as e:
            run.errors.append(f"generate {joint.short_number}: {e}")
            logger.exception("generation failed for %s", joint.short_number)
            continue

        run.errors.extend(f"{joint.short_number}: {e}" for e in outcome.errors)
        if not outcome.written:
            continue
        run.generated += 1

        if project.autonomy != "autonomous":
            continue                      # Assisted: a person approves

        warnings = _warnings(latest)
        if warnings:
            # Earned autonomy is not blanket autonomy. A joint the model was
            # unsure about still goes to a person (ADR-0009).
            run.flagged += 1
            repo.add_audit(event="joint.flagged_for_review", actor="system",
                           project_id=project_id, joint_id=joint.id,
                           detail={"warnings": warnings})
            continue

        approving = list(service.current_sheets(repo, joint.id).values())
        with repo.transaction():
            count = repo.approve_sheets([s.id for s in approving],
                                        approver_id=None)
            repo.add_audit(event="joint.auto_approved", actor="system",
                           project_id=project_id, joint_id=joint.id,
                           detail={"sheets": count,
                                   "reason": "no warnings, autonomous project"})
        run.approved += 1

    # 5. Upload ---------------------------------------------------------------
    if merit is not None and project.merit_site_id:
        _upload_approved(repo, drive, merit, project, run)

    # 6. Off-site copy of the trail -------------------------------------------
    try:
        export_audit(repo, drive, project)
        run.audit_exported = True
    except Exception as e:
        run.errors.append(f"audit export: {e}")
        logger.exception("audit export failed for %s", project_id)

    return run


def run_all(repo, drive, extractor,
            max_extractions_per_project: Optional[int] = None,
            merit=None) -> list:
    """Every active project, one after another.

    A failing project does not stop the rest. One unshared Drive folder should
    not mean nothing ran tonight.
    """
    runs = []
    for project in repo.list_active_projects():
        try:
            runs.append(run_project(repo, drive, extractor, project.id,
                                    max_extractions=max_extractions_per_project,
                                    merit=merit))
        except Exception as e:
            logger.exception("pass failed for project %s", project.id)
            runs.append(ProjectRun(project.id, name=project.name, errors=[str(e)]))
    return runs


# ---------------------------------------------------------------------------

def _extract_one(repo, drive, extractor, project, joints_by_id, photo_id) -> None:
    from PIL import Image

    photo = repo.get_photo(photo_id)
    if photo is None or not photo.drive_file_id:
        raise ValueError("photo is not backed by a Drive file")
    joint = joints_by_id.get(photo.joint_id)
    if joint is None:
        raise ValueError(f"photo belongs to unknown joint {photo.joint_id}")

    # The version is read *before* the download, never after. If the file is
    # replaced in between, the bytes are newer than the version recorded, and
    # the next reconcile bumps the version and the photo is read again. The
    # other order would label old bytes with the new version, and the stale
    # reading would then look current for good.
    version = repo.get_photo_drive_version(photo.id)
    image = Image.open(io.BytesIO(drive.download(photo.drive_file_id)))
    image.load()
    service.extract_photo(repo, extractor, project.id, joint.short_number,
                          image, filename=photo.filename,
                          drive_file_id=photo.drive_file_id,
                          drive_version=version)


def _upload_approved(repo, drive, merit, project, run: ProjectRun) -> None:
    """Send every approved, never-attempted joint to Merit.

    A joint with an earlier attempt of any kind is left alone: a failure may
    have left a blank inspection in Merit, and retrying unattended would add
    another every hour. Those wait for an operator, who can see why.
    """
    lookup = None
    for joint in repo.list_joints(project.id):
        if not upload.ready_for_upload(repo, joint):
            continue
        try:
            if lookup is None:
                # Once per project per pass, and only if something is ready.
                lookup = merit.riser_lookup(project.merit_site_id)
            upload.upload_joint(repo, drive, merit, project.id,
                                joint.short_number, riser_lookup=lookup)
            run.uploaded += 1
        except upload.UploadRefused as e:
            # Nothing was sent. Usually a missing serial number; it will be
            # tried again next pass, once someone has fixed what it names.
            run.errors.append(f"upload {joint.short_number}: {e}")
        except Exception as e:
            run.upload_failures += 1
            run.errors.append(f"upload {joint.short_number}: {e}")
            logger.exception("upload failed for %s", joint.short_number)


def _out_of_date(repo, joint, latest) -> bool:
    """Whether no sheet was built from exactly the current findings.

    Compared by extraction id, not timestamp and not version number. Ids come
    from the database where no clock is involved, and unlike a version — which
    counts per photograph — an id cannot collide when a joint's BOX photo is
    replaced by a different one whose first reading is also version 1.
    """
    current = {(t, rec.id) for t, rec in latest.items()}
    for sheet in repo.sheets_for(joint.id):
        built = {(b.get("photo_type"), b.get("extraction_id"))
                 for b in (sheet.built_from or [])}
        if built == current:
            return False
    return True


def _warnings(latest) -> list:
    """Every warning on the current findings.

    The bar for passing the gate unattended is none at all. The warnings the
    extraction layer already raises — an expected component missing, an
    unknown inspector, an ambiguous qualifier — are exactly where a person's
    judgement is worth more than the model's confidence.
    """
    out = []
    for rec in latest.values():
        out.extend(rec.findings.get("warnings") or [])
        for finding in rec.findings.get("findings") or []:
            out.extend(finding.get("warnings") or [])
    return out


def export_audit(repo, drive, project) -> Optional[str]:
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
    return drive.upload(folder, "audit.jsonl",
                        ("\n".join(lines) + "\n").encode("utf-8"),
                        "application/x-ndjson")


# ---------------------------------------------------------------------------

def main() -> int:
    """Entry point for the scheduled job: ``python -m app.worker``."""
    import os

    from lib.vision import ApiVisionExtractor

    from .admin import load_local_env
    from .google_drive import GoogleDrive
    from .merit import LiveMerit, MeritUnavailable
    from .postgres import PostgresRepository

    load_local_env()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")

    cap = os.environ.get("WORKER_MAX_EXTRACTIONS_PER_PROJECT")
    try:
        merit = LiveMerit.from_env()
    except MeritUnavailable as e:
        logger.warning("Merit uploads disabled: %s", e)
        merit = None

    runs = run_all(
        PostgresRepository.from_env(),
        GoogleDrive.from_env(),
        ApiVisionExtractor(os.environ["ANTHROPIC_API_KEY"]),
        max_extractions_per_project=int(cap) if cap else None,
        merit=merit,
    )

    for r in runs:
        logger.info("%s: extracted=%d failed=%d generated=%d approved=%d "
                    "flagged=%d uploaded=%d upload_failed=%d errors=%d",
                    r.name or r.project_id, r.extracted, r.extraction_failures,
                    r.generated, r.approved, r.flagged, r.uploaded,
                    r.upload_failures, len(r.errors))
        for e in r.errors:
            logger.warning("%s: %s", r.name or r.project_id, e)

    # Non-zero only when nothing could run at all, so the scheduler surfaces a
    # broken deployment without paging on one stubborn photograph.
    return 1 if runs and all(not r.reconciled for r in runs) else 0


if __name__ == "__main__":
    raise SystemExit(main())
