"""A joint: its four photo types, where it has got to, and the rules
that protect its record.
"""

from __future__ import annotations

from lib.notation import parse_photo_type

from ..access import require_role
from ..repository import Repository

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


# The sheets a complete joint produces, and what a Merit inspection is built
# from. merit.py maps each to its layout.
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


def current_sheets(repo: Repository, joint_id: str) -> dict:
    """``{sheet_type: SheetRecord}`` — the newest sheet of each type.

    Older rows are history: they stay exactly as they were, approved or not,
    and nothing downstream reads them as current.
    """
    current = {}
    for sheet in repo.sheets_for(joint_id):  # oldest first
        current[sheet.type] = sheet
    return current


def ensure_editable(repo: Repository, joint) -> None:
    if any(u.status == "saved" for u in repo.merit_uploads_for(joint.id)):
        raise JointLocked(
            f"{joint.short_number} has been uploaded to Merit and can no longer be changed here."
        )


def joint_for_editing(repo, project_id, short_number, operator_id):
    require_role(repo, project_id, operator_id, "editor")
    joint = repo.find_joint(project_id, short_number)
    if joint is None:
        raise JointNotFound(short_number)
    ensure_editable(repo, joint)
    return joint
