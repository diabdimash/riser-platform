"""A joint's spreadsheets, built from the findings on record and filed in Drive.

Built once all four photo types are read: a partial set produces a sheet
that is wrong rather than incomplete, since a component nobody photographed
is written as "not inspected". Sheets are kept, never rebuilt to prove
what they held (ADR-0011).
"""

from __future__ import annotations

import hashlib
import tempfile
from dataclasses import dataclass
from pathlib import Path

from lib.joint import process_joint
from lib.riser_model import IncompleteRiserModel, UnknownRiserModel, get_riser_model

from ..access import ProjectNotFound
from ..repository import Repository
from .joint import SHEET_INPUTS, JointRecord, joint_for_editing
from .serialization import extraction_from_dict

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
    record = JointRecord(repo, joint)
    stored = record.latest

    if not stored:
        return GenerationResult(written=[], errors=["No findings recorded for this joint."])

    # An unusable riser model is a joint-level failure — no sheet can be built
    # without it — and is reported rather than raised, matching process_joint's
    # own contract.
    try:
        get_riser_model(project.riser_model)
    except (UnknownRiserModel, IncompleteRiserModel) as e:
        return GenerationResult(written=[], errors=[f"Riser model: {e}"])

    # A side's sheet once both its photos are read; MAIN_TUBE once both RH
    # photos are. Only those photos go in, so nothing is half filled.
    buildable = record.buildable_sheets
    if not buildable:
        return GenerationResult(written=[], errors=[_not_buildable(record)])
    inputs = {t for sheet in buildable for t in SHEET_INPUTS[sheet]}
    stored = {t: rec for t, rec in stored.items() if t in inputs}

    by_type = {ptype: extraction_from_dict(rec.findings) for ptype, rec in stored.items()}
    built_from = [
        {"photo_type": ptype, "extraction_id": rec.id, "version": rec.version}
        for ptype, rec in sorted(stored.items())
    ]

    # process_joint writes files, so it gets a scratch directory; the bytes
    # are read back and filed in Drive.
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
        for written in (w for w in result.written if w.sheet_type in buildable):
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
                    short_number=joint.short_number,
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


def _not_buildable(record: JointRecord) -> str:
    if record.duplicate_types:
        return (
            f"Two photos are read as {' and '.join(record.duplicate_types)}: choose the one "
            "that counts first."
        )
    return (
        "A sheet needs both photos of a side read (BOX and RH BOX, or PIN and RH PIN); "
        "missing " + ", ".join(record.missing_types) + "."
    )


def rebuild_sheets(
    repo: Repository, project_id: str, short_number: str, operator_id: str, drive=None
):
    """Build the joint's sheets again from its current findings, on request."""
    record = joint_for_editing(repo, project_id, short_number, operator_id)
    if not record.buildable_sheets:
        raise ValueError(_not_buildable(record))
    return generate_sheets(repo, project_id, short_number, operator_id=operator_id, drive=drive)


def rebuild_if_complete(repo: Repository, joint, operator_id: str | None = None, drive=None):
    """After a change: rebuild the joint's sheets if any can be built.

    None if none can, which is not a failure — sheets wait for the rest.
    """
    if not JointRecord(repo, joint).buildable_sheets:
        return None
    return generate_sheets(
        repo, joint.project_id, joint.short_number, operator_id=operator_id, drive=drive
    )
