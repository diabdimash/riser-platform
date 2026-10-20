"""A photo replaced in Drive after it was read, as the review page tells it.

Three moments, one note each: the photo was replaced and its findings now
describe the one that was there before; it was read again, and this is what
the new photo changed; or a person said the findings still hold for it. The
facts are the record's (JointRecord.replaced_types, the versions, the trail);
this only puts them side by side.
"""

from __future__ import annotations

from .joint import JointRecord
from .timeline import version_changes


def replacement_notes(repo, record: JointRecord, spec) -> dict:
    """``{photo_type: note}`` for each photo type with something to say.

    ``note["kind"]`` is ``replaced``, ``reread`` or ``kept``. ``at`` is when;
    ``by`` an operator id, where a person did it.
    """
    replaced = set(record.replaced_types)
    trail: list | None = None

    def audit() -> list:
        nonlocal trail
        if trail is None:
            trail = list(repo.audit_for(record.joint.id))
        return trail

    notes: dict = {}
    for ptype, rec in record.latest.items():
        if ptype in replaced:
            event = _last(audit(), "photo.replaced", rec.photo_id)
            notes[ptype] = {
                "kind": "replaced",
                "at": event["occurred_at"] if event else None,
                "filename": (event or {}).get("detail", {}).get("filename"),
                # Whose findings are out of date: a correction is lost on reading again.
                "corrected_by": rec.operator_id if rec.source == "operator" else None,
                "version": rec.version,
            }
            continue
        before = _previous(record, rec)
        if before is None:
            continue
        if rec.source != "operator" and record.read_from(before) != rec.drive_version:
            notes[ptype] = {
                "kind": "reread",
                "at": rec.created_at,
                "changes": version_changes(before, rec, spec),
                "before": before,
                # The version it replaced was a person's: offer it back.
                "replaced_correction": before.source == "operator",
            }
        elif rec.source == "operator":
            kept = next(
                (
                    e
                    for e in reversed(audit())
                    if e["event"] == "findings.kept"
                    and (e.get("detail") or {}).get("photo_id") == rec.photo_id
                    and (e.get("detail") or {}).get("to_version") == rec.version
                ),
                None,
            )
            if kept:
                notes[ptype] = {"kind": "kept", "at": kept["occurred_at"], "by": rec.operator_id}
    return notes


def _previous(record: JointRecord, rec):
    """The version of the same photo just before this one."""
    earlier = [e for e in record.history if e.photo_id == rec.photo_id and e.version < rec.version]
    return max(earlier, key=lambda e: e.version) if earlier else None


def _last(trail: list, event: str, photo_id: str):
    return next(
        (
            e
            for e in reversed(trail)
            if e["event"] == event and (e.get("detail") or {}).get("photo_id") == photo_id
        ),
        None,
    )
