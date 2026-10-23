"""A joint folder renamed in Drive, as the record tells it.

The pass applies a rename (``drive_sync``): the joint follows its folder,
and what came from the number follows the new one. This reads back what
happened from the joint's own trail, for whoever shows it: whether a rename
is waiting for a person and why, and whether one that went through still
asks something of them.
"""

from __future__ import annotations

# Why a rename was not applied, as joint.rename_held records it.
HELD_BECAUSE = {
    "in_merit": "already in Merit",
    "taken": "the number is another joint's",
}


def serial_cleared(detail: dict) -> bool:
    """The rename took away a serial: the config file had none for the new
    number, and the old one belongs to the old number."""
    return "serial_to" in detail and detail["serial_to"] is None and bool(detail.get("serial_from"))


def serial_change(detail: dict) -> str:
    """`` · serial A → B`` or `` · serial cleared`` for a rename that changed
    the serial, or nothing."""
    if "serial_to" not in detail or detail.get("serial_to") == detail.get("serial_from"):
        return ""
    if detail["serial_to"] is None:
        return " · serial cleared"
    return f" · serial {detail.get('serial_from') or 'none'} → {detail['serial_to']}"


def rename_state(repo, joint, record) -> tuple:
    """``(waiting, done)`` for a joint's folder rename.

    ``waiting``: the folder has another name in Drive and the joint did not
    follow: ``{"to", "reason"}``, the reason as joint.rename_held gave it.
    ``done``: the rename that gave the joint its number, while it still asks
    something of a person (sheets printing the old number, or no serial now):
    ``{"from", "serial_from", "serial_to", "serial_cleared", "old_sheets"}``.
    """
    audit = repo.audit_for(joint.id)
    waiting = None
    if joint.drive_folder_name and joint.drive_folder_name != joint.short_number:
        held = _last(audit, "joint.rename_held", "to", joint.drive_folder_name)
        waiting = {"to": joint.drive_folder_name, "reason": (held or {}).get("reason")}
    done = None
    renamed = _last(audit, "joint.renamed", "to", joint.short_number)
    if renamed is not None:
        cleared = joint.serial_number is None and serial_cleared(renamed)
        if record.old_sheet_number or cleared:
            done = {
                "from": renamed.get("from"),
                "serial_from": renamed.get("serial_from"),
                "serial_to": renamed.get("serial_to"),
                "serial_cleared": cleared,
                "old_sheets": record.old_sheet_number is not None,
            }
    return waiting, done


def _last(audit: list, event: str, key: str, value) -> dict | None:
    """The detail of the newest entry of this event whose ``key`` is ``value``."""
    for entry in reversed(audit):
        detail = entry.get("detail") or {}
        if entry["event"] == event and detail.get(key) == value:
            return detail
    return None
