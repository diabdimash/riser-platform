"""Single test mode: try photos without making an inspection record.

A scratchpad (spec decision 5). An editor drops in up to four photos, the
vision model reads them, they correct what it read, see the sheets it would
make and download them. Nothing is saved to the project, nothing enters the audit
trail, nothing goes near Merit. Between steps the findings travel in the
page, not on the server, so there is nothing to clean up and nothing that
could be mistaken for a joint. The one thing kept is the cost: each reading
is logged against whoever asked for it.

The reading, the line parsing and the sheets are the inspection's own code,
so what test mode shows is what a joint with those photos would get.
"""

from __future__ import annotations

import io
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from lib.extraction import extract_from_image
from lib.joint import process_joint
from lib.riser_model import get_riser_model

from .access import checked_access
from .inspection.corrections import clean_details
from .inspection.extraction import open_upright
from .inspection.findings import finding_rows, findings_from_lines
from .inspection.joint import normalise_photo_type
from .inspection.serialization import (
    extraction_from_dict,
    extraction_to_dict,
    finding_from_dict,
    finding_to_dict,
)
from .repository import Repository

MAX_PHOTOS = 4
# Bigger than any phone photo; a limit on what one upload may make the
# server hold in memory.
MAX_PHOTO_BYTES = 25_000_000


@dataclass
class ScratchPhoto:
    """One photo as read: what the page shows, and sends back to build sheets."""

    filename: str
    photo_type: str | None
    reading: dict  # the extraction, as the inspection stores one
    rows: list = field(default_factory=list)  # what each finding means
    picture: bytes = b""  # a JPEG of the photo, big enough to read, for the page only
    thumbnail: bytes = b""  # a small one, for the strip of photos


@dataclass
class ScratchSheets:
    """The sheets the edited readings make, and what could not be made."""

    files: list = field(default_factory=list)  # (sheet_type, filename, xlsx bytes)
    notes: list = field(default_factory=list)

    def zip(self) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for _, filename, content in self.files:
                z.writestr(filename, content)
            if self.notes:
                z.writestr("notes.txt", "\n".join(self.notes) + "\n")
        return out.getvalue()


def read_photos(
    repo: Repository, extractor, project_id: str, operator_id: str, uploads: list
) -> list:
    """Read each ``(filename, bytes)`` with the vision model. Saves nothing
    but the record of the spend."""
    project, _ = checked_access(repo, project_id, operator_id, "editor")
    if not uploads:
        raise ValueError("Choose at least one photo.")
    if len(uploads) > MAX_PHOTOS:
        raise ValueError(f"Up to {MAX_PHOTOS} photos at a time: one joint's worth.")
    images = []
    for filename, content in uploads:
        if len(content) > MAX_PHOTO_BYTES:
            raise ValueError(f"{filename} is too large to be a photo.")
        try:
            images.append((filename, open_upright(content)))
        except Exception:
            raise ValueError(f"{filename} could not be read as an image.") from None

    # Logged before the requests: a failure halfway has still spent money.
    repo.log_vision_spend(
        project.id, operator_id, len(images), getattr(extractor, "model_id", None)
    )
    photos = []
    for filename, image in images:
        extraction = extract_from_image(image, "", project.riser_model, extractor=extractor)
        reading = extraction_to_dict(extraction)
        ptype = normalise_photo_type(extraction.photo_type)
        photos.append(
            ScratchPhoto(
                filename=filename,
                photo_type=ptype,
                reading=reading,
                rows=finding_rows(reading.get("findings") or [], ptype, project.riser_model),
                picture=_jpeg(image, 1400, 78),
                thumbnail=_jpeg(image, 320, 72),
            )
        )
    return photos


def build_sheets(
    repo: Repository, project_id: str, operator_id: str, edited: list, label: str
) -> ScratchSheets:
    """The sheets the edited readings would make.

    ``edited`` is one ``{"photo_type", "reading", "lines", "details"}`` per
    photo, as the page sends it back; ``details`` are the joint number, RFID
    and inspector as the editor left them. The page is not trusted: every finding goes through
    the domain types again, as a correction from the API does. A line that
    cannot be read stops the build, so it is fixed rather than dropped; a
    sheet that cannot be made is explained in the notes beside the rest.
    A line naming no component of the riser model counts as unreadable.
    """
    project, _ = checked_access(repo, project_id, operator_id, "editor")
    by_type, notes, problems = {}, [], []
    for item in edited:
        ptype = normalise_photo_type(item.get("photo_type"))
        if ptype is None:
            continue  # a photo with no type cannot go on any sheet
        if ptype in by_type:
            notes.append(f"Two photos were marked {ptype}; the first was used.")
            continue
        try:
            reading = with_details(item.get("reading") or {}, item.get("details") or {})
        except ValueError as e:
            problems.append(f"{ptype}: {e}")
            continue
        findings, errors = findings_from_lines(
            item.get("lines") or [], project.riser_model, _checked_findings(reading)
        )
        problems += [f"{ptype}: {line}: {message}" for line, message in errors]
        # A line naming no component of this riser model would vanish from
        # the sheets without a word: here the download is the result, so say.
        problems += [
            f'{ptype}: "{row["raw_text"]}" names no {project.riser_model} component'
            for row in finding_rows(findings, ptype, project.riser_model)
            if not row["recognised"]
        ]
        by_type[ptype] = extraction_from_dict(
            {**reading, "findings": findings, "photo_type": ptype}
        )
    if problems:
        raise ValueError("No sheets were built. " + "; ".join(problems))
    if not by_type:
        raise ValueError("Mark at least one photo's type: BOX, PIN, RH BOX or RH PIN.")

    get_riser_model(project.riser_model)  # an unusable model fails here, plainly
    label = re.sub(r"[^A-Za-z0-9._-]", "_", (label or "").strip()) or "TEST"
    with tempfile.TemporaryDirectory() as tmp:
        result = process_joint(by_type, project.riser_model, Path(tmp), label)
        if not result.written:
            raise ValueError("No sheets could be built: " + "; ".join(result.errors))
        files = [(w.sheet_type, w.filename, w.path.read_bytes()) for w in result.written]
    return ScratchSheets(files=files, notes=notes + list(result.errors))


def explain_lines(riser_model: str, photo_type, reading: dict, lines: list) -> list:
    """What each line means and would put on the sheet, as the page shows
    it. A line that cannot be read is left out here; building says why."""
    findings, _ = findings_from_lines(lines, riser_model, _checked_findings(reading))
    return finding_rows(findings, normalise_photo_type(photo_type), riser_model)


def with_details(reading: dict, details: dict) -> dict:
    """The reading with the editor's joint number, RFID and inspector, checked
    as a correction on a joint is. Raises ValueError on one that is not."""
    return {**reading, **clean_details(details)}


def _checked_findings(reading: dict) -> list:
    """The reading's findings through the domain types again: the page that
    sent them back is not trusted."""
    try:
        return [finding_to_dict(finding_from_dict(f)) for f in reading.get("findings") or []]
    except Exception:
        return []


def _jpeg(image, size: int, quality: int) -> bytes:
    """The photo as a JPEG no larger than ``size``. The big one is enough to
    read the markings zoomed in, and still small enough to travel in the page
    (it is sent back with every build)."""
    small = image.convert("RGB")
    small.thumbnail((size, size))
    out = io.BytesIO()
    small.save(out, format="JPEG", quality=quality)
    return out.getvalue()
