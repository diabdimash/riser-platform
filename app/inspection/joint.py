"""A joint: its four photo types, where it has got to, and the rules that
protect its record.

:class:`JointRecord` is where those rules live — locked once in Merit,
stale edits refused, sheets only from all four types, approval only of the
sheets as they are now — so every path that changes a joint asks the same
object rather than repeating the check. Writes still go through the
repository; this decides whether they may.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property

from lib.notation import parse_photo_type

from ..access import ProjectNotFound, checked_access
from ..repository import Project, Repository

# In the order they are shown.
PHOTO_TYPES = ("BOX", "PIN", "RH BOX", "RH PIN")

# The sheets a complete joint produces, and what a Merit inspection is built
# from. merit.py maps each to its layout.
INSPECTION_SHEETS = ("BOX", "PIN", "MAIN_TUBE")

# The photos each sheet is filled from (lib.joint.process_joint): a side's
# sheet from both of that side's photos, MAIN_TUBE from both RH photos. A
# side can be done days before the other: its sheet need not wait.
SHEET_INPUTS = {
    "BOX": ("BOX", "RH BOX"),
    "PIN": ("PIN", "RH PIN"),
    "MAIN_TUBE": ("RH BOX", "RH PIN"),
}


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


def same_joint(painted: str, folder: str) -> bool:
    """Whether the number painted on the steel names the folder's joint.

    Spaces, dashes and case are how people write, not what they mean:
    "PAR 117" on the photo is joint PAR-117. A letter suffix is a different
    joint (PAR-101 is not PAR-101B), and a bare number matches the folder's
    number ("117" for PAR-117), which is how inspectors often paint it.
    """

    def norm(text):
        return re.sub(r"[^A-Z0-9]", "", (text or "").upper())

    a, b = norm(painted), norm(folder)
    if a == b:
        return True
    digits = re.sub(r"^[A-Z]+", "", b)
    return a.isdigit() and a == digits


def natural_key(text: str):
    """J2 before J10, PAR-33 before PAR-101."""
    return [
        int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text or "")
    ]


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


# ---------------------------------------------------------------------------
# The joint's record and its rules
# ---------------------------------------------------------------------------


class JointRecord:
    """One joint's inspection record, read on demand.

    Each fact is fetched the first time a rule needs it, so a check that
    needs only one costs one query. Read it again (a new instance) after
    writing: it describes the record as it was when first asked.
    """

    def __init__(self, repo: Repository, joint, project: Project | None = None):
        self.repo = repo
        self.joint = joint
        self._project = project

    @classmethod
    def find(
        cls, repo: Repository, project_id: str, short_number: str, project: Project | None = None
    ) -> JointRecord:
        joint = repo.find_joint(project_id, short_number)
        if joint is None:
            raise JointNotFound(short_number)
        return cls(repo, joint, project)

    @cached_property
    def project(self) -> Project:
        project = self._project or self.repo.get_project(self.joint.project_id)
        if project is None:
            raise ProjectNotFound(self.joint.project_id)
        return project

    @cached_property
    def latest(self) -> dict:
        """``{photo_type: ExtractionRecord}``: the current extraction of each type."""
        return self.repo.latest_extractions(self.joint.id)

    @cached_property
    def all_sheets(self) -> list:
        return self.repo.sheets_for(self.joint.id)  # oldest first

    @cached_property
    def sheets(self) -> dict:
        """``{sheet_type: SheetRecord}``: the newest sheet of each type.

        Older rows are history: they stay exactly as they were, approved or
        not, and nothing downstream reads them as current.
        """
        return {sheet.type: sheet for sheet in self.all_sheets}

    @cached_property
    def history(self) -> list:
        """Every extraction of every photo, oldest first."""
        return self.repo.extraction_history(self.joint.id)

    @cached_property
    def photos(self) -> dict:
        """``{photo_id: Photo}``: the joint's photos, as Drive has them now."""
        return {p.id: p for p in self.repo.photos_for(self.joint.id)}

    def read_from(self, rec) -> str | None:
        """The Drive content a version of a photo's findings describes.

        A reading describes what the model was sent; an operator's version
        what they were looking at. Operator versions written before that was
        recorded describe whatever the version they corrected did.
        """
        earlier = [
            e for e in self.history if e.photo_id == rec.photo_id and e.version <= rec.version
        ]
        for e in sorted(earlier, key=lambda e: e.version, reverse=True):
            if e.drive_version is not None or e.source != "operator":
                return e.drive_version
        return rec.drive_version

    @property
    def replaced_types(self) -> list:
        """Types whose findings were made from content the photo no longer has.

        The photo was replaced in Drive after it was read: what is on record
        describes the photo that was there before, until it is read again
        or a person says the findings still hold.
        """
        out = []
        for ptype in PHOTO_TYPES:
            rec = self.latest.get(ptype)
            photo = self.photos.get(rec.photo_id) if rec else None
            if photo is not None and self.read_from(rec) != photo.drive_version:
                out.append(ptype)
        return out

    def extraction_of(self, photo_id: str):
        """A photo's current extraction, whatever type it is now; None if never read."""
        return next((e for e in reversed(self.history) if e.photo_id == photo_id), None)

    @cached_property
    def uploads(self) -> list:
        return self.repo.merit_uploads_for(self.joint.id)

    # -- Locked once in Merit ------------------------------------------------

    @property
    def locked(self) -> bool:
        return any(u.status == "saved" for u in self.uploads)

    def ensure_editable(self) -> None:
        if self.locked:
            raise JointLocked(
                f"{self.joint.short_number} has been uploaded to Merit and can no "
                f"longer be changed here."
            )

    # -- Edits are made against the version the operator saw -----------------

    def extraction_to_correct(self, photo_type: str | None, expected_id: str | None):
        """The current extraction of a type, if the operator was looking at it.

        None if the type has none. :class:`StaleEdit` if it has moved
        on since: a correction is to what was seen, not to what is there now.
        """
        current = self.latest.get(photo_type)
        if current is not None and current.id != expected_id:
            raise StaleEdit(
                f"The {photo_type} photo changed after you opened it. "
                f"Reload to see the current version; nothing was saved."
            )
        return current

    # -- Sheets need all four photo types ------------------------------------

    @property
    def missing_types(self) -> list:
        return [t for t in PHOTO_TYPES if t not in self.latest]

    @property
    def current_ids(self) -> set:
        return {rec.id for rec in self.latest.values()}

    @property
    def duplicate_types(self) -> list:
        """Types with two or more photos counting: a person picks the one.
        Until then the sheets those photos feed wait."""
        seen: dict = {}
        for p in self.photos.values():
            if p.type and not p.set_aside:
                seen[p.type] = seen.get(p.type, 0) + 1
        return sorted(t for t, n in seen.items() if n > 1)

    @property
    def buildable_sheets(self) -> list:
        """Sheets whose photos are all read, and none waiting for a choice."""
        waiting = set(self.duplicate_types)
        return [
            t
            for t in INSPECTION_SHEETS
            if all(p in self.latest and p not in waiting for p in SHEET_INPUTS[t])
        ]

    def _other_number(self, sheet) -> bool:
        """Built for the number the joint had before its folder was renamed:
        the number printed on it and in its file name is not this joint's."""
        return sheet.short_number not in (None, self.joint.short_number)

    def _current(self, sheet) -> bool:
        """Built from the findings its own photos have now, for this number.

        Compared on the sheet's own photos only: the box side's sheet is not
        out of date because the pin side arrived. By extraction id, not
        timestamp or version: ids involve no clock, and unlike a version —
        which counts per photo — cannot collide when a type's photo is
        replaced by another whose first extraction is also version 1.
        """
        inputs = SHEET_INPUTS.get(sheet.type, PHOTO_TYPES)
        built = {
            (b.get("photo_type"), b.get("extraction_id"))
            for b in (sheet.built_from or [])
            if b.get("photo_type") in inputs
        }
        now = {(t, self.latest[t].id) for t in inputs if t in self.latest}
        return built == now and not self._other_number(sheet)

    @property
    def sheets_stale(self) -> bool:
        """Sheets exist, and one was built from findings that have changed,
        or for the joint's old number."""
        return any(not self._current(s) for s in self.sheets.values())

    @property
    def old_sheet_number(self) -> str | None:
        """The number a current sheet still carries from before a rename, if any."""
        return next((s.short_number for s in self.sheets.values() if self._other_number(s)), None)

    def needs_sheets(self) -> bool:
        """Some sheet could be built and none was ever built from exactly
        its photos' current findings, for this number."""
        return any(
            not any(s.type == t and self._current(s) for s in self.all_sheets)
            for t in self.buildable_sheets
        )

    def warnings(self) -> list:
        """Every warning on the current findings, photo-level and per finding.

        The bar for approval with nobody watching is none at all: a missing
        component, an unknown inspector or an ambiguous qualifier is where a
        person's judgement is worth more than the model's confidence.
        """
        out: list = []
        for rec in self.latest.values():
            out.extend(rec.findings.get("warnings") or [])
            for finding in rec.findings.get("findings") or []:
                out.extend(finding.get("warnings") or [])
        return out

    # -- Approval: all three sheets, as they are now -------------------------

    @property
    def missing_sheets(self) -> list:
        return [t for t in INSPECTION_SHEETS if t not in self.sheets]

    @property
    def approval_blockers(self) -> list:
        """Why the joint's sheets cannot be approved as they are, if they can't.

        The one rule for approving, by a person or by the system, and for
        uploading: every sheet built, from the findings its photos have now,
        for this number, with no photo replaced and no choice of photo
        pending (ADR-0009, ADR-0018). Each door had its own copy of this
        once, and they drifted: an automatic approval passed sheets the
        approve button refused.
        """
        reasons = []
        if self.missing_sheets:
            reasons.append(f"No {', '.join(self.missing_sheets)} sheet yet.")
        if self.duplicate_types:
            reasons.append(
                f"Two photos are read as {' and '.join(self.duplicate_types)}: choose the one "
                "that counts first."
            )
        if self.replaced_types:
            # The findings describe a photo that is not in Drive any more.
            reasons.append(self.replaced_message())
        if self.sheets_stale:
            old = self.old_sheet_number
            reasons.append(
                f"These sheets still show {old}. Rebuild them, then approve."
                if old
                else "These sheets were built from earlier findings. Rebuild them, then approve."
            )
        return reasons

    @property
    def unapproved_sheets(self) -> list:
        return [t for t in INSPECTION_SHEETS if t in self.sheets and not self._approved(t)]

    @property
    def approved(self) -> bool:
        """All three sheets approved, and still describing the photos in Drive.

        An approval given before a photo was replaced no longer counts: it
        was of findings read from a photo that is not there any more.
        """
        return not self.missing_sheets and not self.unapproved_sheets and not self.replaced_types

    def replaced_message(self) -> str:
        types = self.replaced_types
        names = " and ".join(types)
        return (
            f"The {names} photo{'s were' if len(types) > 1 else ' was'} replaced in Drive "
            f"after {'they were' if len(types) > 1 else 'it was'} read. Read "
            f"{'them' if len(types) > 1 else 'it'} again, or keep the findings, then approve."
        )

    def changed_since(self, reviewed: dict) -> list:
        """Sheets whose content is no longer what the operator reviewed."""
        return [
            t
            for t in INSPECTION_SHEETS
            if t in self.sheets and (reviewed or {}).get(t) != self.sheets[t].content_hash
        ]

    def inspection_sheets(self) -> list:
        return [self.sheets[t] for t in INSPECTION_SHEETS]

    def _approved(self, sheet_type: str) -> bool:
        return self.sheets[sheet_type].approved_at is not None


def joint_for_editing(repo: Repository, project_id, short_number, operator_id) -> JointRecord:
    """The joint, if this operator may change it and it may still be changed."""
    project, _ = checked_access(repo, project_id, operator_id, "editor")
    record = JointRecord.find(repo, project_id, short_number, project)
    record.ensure_editable()
    return record


# ---------------------------------------------------------------------------
# Where a joint has got to, from the project overview
# ---------------------------------------------------------------------------

# Furthest first. Keys are stable (the interface and the API use them);
# labels belong to whoever displays them.
JOINT_STATUSES = (
    "uploaded",
    "upload_failed",
    "upload_pending",
    "photo_replaced",
    "approved",
    "sheets_ready",
    "side_done",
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
    if o.photos_replaced and o.photo_types:
        # Its findings, and any sheets or approval built on them, describe a
        # photo that is not in Drive any more.
        return "photo_replaced"
    if o.all_approved and set(INSPECTION_SHEETS) <= set(o.sheet_types):
        return "approved"
    if set(INSPECTION_SHEETS) <= set(o.sheet_types):
        return "sheets_ready"
    if o.sheet_types:
        # One side's sheet built, the other side to come. Approval waits
        # for the whole joint.
        return "side_done"
    if o.photos and o.photos_read == o.photos:
        return "read"
    if o.photos_read:
        return "reading"
    if o.photos:
        return "found"
    return "no_photos"


# A joint's two sides: what each is made of (the photos its sheet is filled
# from), and the sheet it ends on.
SIDES = (("box", SHEET_INPUTS["BOX"], "BOX"), ("pin", SHEET_INPUTS["PIN"], "PIN"))

# Where one side has got to, furthest last. Keys are stable; labels are the
# page's.
SIDE_STAGES = ("none", "photos", "read", "sheets", "approved", "uploaded")


def side_stages(row: dict) -> dict:
    """``{"box": stage, "pin": stage}`` from a queue row.

    A side is read once either of its photo types is; its sheet is the BOX
    or PIN sheet. Before reading, a photo's type is not known, so both sides
    show photos as soon as the joint has any.
    """
    out = {}
    for side, types, sheet in SIDES:
        if row["status"] == "uploaded":
            stage = "uploaded"
        elif sheet in row["sheet_types"]:
            # The same stage, and colour, as the joint's status says.
            approved = row["status"] in ("approved", "upload_pending", "upload_failed")
            stage = "approved" if approved else "sheets"
        elif any(t in row["photo_types"] for t in types):
            stage = "read"
        elif row["photos"]:
            stage = "photos"
        else:
            stage = "none"
        out[side] = stage
    return out


@dataclass(frozen=True)
class Flag:
    """Something about a joint a person should hear about.

    ``key`` is stable; ``label`` is a chip's few words, ``title`` a sentence.
    ``level``: crit (the joint cannot be trusted as it stands), warn (a person
    has something to do). ``subject`` is what it is about, where that varies:
    the photo type read twice, the side half read.
    """

    key: str
    level: str
    label: str
    title: str
    subject: str | None = None


def joint_flags(row: dict) -> list:
    """What a joint asks of a person, decided once, from its overview row.

    The dashboard's Flags column, needs_attention and the joint page's panel
    all read this, so a flag cannot mean one thing in one place and another
    elsewhere. Most urgent first.
    """
    flags = []
    if row.get("folder_missing"):
        flags.append(
            Flag(
                "folder_gone",
                "crit",
                "folder gone",
                "Its folder is no longer in the project's Drive folder.",
            )
        )
    if row.get("folder_twins"):
        n = row["folder_twins"] + 1
        flags.append(
            Flag(
                "two_folders",
                "warn",
                f"{n} folders named {row['short_number']}",
                f"{n} folders in the project's folder are named {row['short_number']}. "
                "The joint keeps the one it had; the photos in the others are not read. "
                "Rename or merge them in Drive.",
            )
        )
    for ptype in row.get("duplicate_types") or []:
        flags.append(
            Flag(
                "two_photos",
                "warn",
                f"two {ptype} photos",
                f"Two photos read as {ptype}: choose the one that counts.",
                ptype,
            )
        )
    if row.get("rename_waiting"):
        flags.append(
            Flag(
                "rename_waiting",
                "warn",
                "rename waiting",
                f"Folder renamed to {row['rename_waiting']} in Drive; the joint keeps "
                f"{row['short_number']} until a person decides.",
            )
        )
    if row.get("sheets_old_number"):
        flags.append(
            Flag(
                "old_number",
                "warn",
                "sheets show old number",
                "Built for the joint's number before its folder was renamed.",
            )
        )
    if row["status"] in ("read", "side_done"):
        # Every photo read, something off. One whole side with the other not
        # photographed yet is not: that side is often inspected days later.
        types = set(row["photo_types"])
        for side, pair, _sheet in SIDES:
            present = [t for t in pair if t in types]
            if len(present) == 1:
                missing = next(t for t in pair if t not in types)
                flags.append(
                    Flag(
                        "half_side",
                        "warn",
                        "half a side",
                        f"{present[0]} is read but {missing} is not: a photo is missing "
                        "or was misread.",
                        side,
                    )
                )
        if row.get("untyped"):
            n = row["untyped"]
            flags.append(
                Flag(
                    "untyped",
                    "warn",
                    "type not found",
                    f"{n} photo{'s' if n != 1 else ''} read without a type.",
                )
            )
    return sorted(flags, key=lambda f: f.level != "crit")


def needs_attention(row: dict) -> bool:
    """Whether a person should look at this joint before anything moves on.

    Anything joint_flags raises; a failed or unresolved upload; a photo
    replaced after it was read; sheets built from findings that carry
    warnings.
    """
    if joint_flags(row):
        return True
    if row["status"] in ("upload_failed", "upload_pending", "photo_replaced"):
        return True
    return row["status"] == "sheets_ready" and bool(row["warning_count"])
