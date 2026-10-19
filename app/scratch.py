"""Single test mode: try photos without making an inspection record.

A scratchpad (spec decision 5). An editor drops in up to four photos, the
vision model reads them, they correct what it read, and download the sheets
it would make. Nothing is saved to the project, nothing enters the audit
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
    thumbnail: bytes = b""  # a small JPEG of the photo, for the page only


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
                thumbnail=_thumbnail(image),
            )
        )
    return photos


def build_sheets(
    repo: Repository, project_id: str, operator_id: str, edited: list, label: str
) -> bytes:
    """A zip of the sheets the edited readings would make.

    ``edited`` is one ``{"photo_type", "reading", "lines"}`` per photo, as the
    page sends it back. The page is not trusted: every finding goes through
    the domain types again, as a correction from the API does. A line that
    cannot be read stops the build, so it is fixed rather than dropped; a
    sheet that cannot be made is explained in ``notes.txt`` beside the rest.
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
        reading = dict(item.get("reading") or {})
        try:
            current = [finding_to_dict(finding_from_dict(f)) for f in reading.get("findings") or []]
        except Exception:
            current = []
        findings, errors = findings_from_lines(
            item.get("lines") or [], project.riser_model, current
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
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for written in result.written:
                z.writestr(written.filename, written.path.read_bytes())
            notes += list(result.errors)
            if notes:
                z.writestr("notes.txt", "\n".join(notes) + "\n")
    return out.getvalue()


def _thumbnail(image) -> bytes:
    small = image.convert("RGB")
    small.thumbnail((360, 360))
    out = io.BytesIO()
    small.save(out, format="JPEG", quality=75)
    return out.getvalue()
