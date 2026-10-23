"""A joint's history told as it happened, newest first, in plain words.

The facts are the audit trail's and the versioned findings' (ADR-0008);
nothing here is inferred beyond putting two versions of a photo side by side
to say what changed between them. Each entry is one thing that happened:
who did it, what it was, and, for a reading or a correction, exactly which
markings and details it set.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from lib.notation import resolve_component
from lib.riser_model import get_riser_model

from ..access import checked_access
from ..repository import Repository
from .joint import JointNotFound, JointRecord

# The kinds of entry, and which filter on the page each belongs to.
GROUPS = {
    "read": "changes",
    "edit": "changes",
    "restore": "changes",
    "reread": "changes",
    "sheets": "sheets",
    "approve": "sheets",
    "flag": "sheets",
    "merit": "merit",
    "drive": "drive",
    "replaced": "drive",
}

DETAILS = (
    ("photo_type", "Type"),
    ("joint_number", "Joint # on photo"),
    ("rfid_present", "RFID tag"),
    ("signature", "Inspector"),
)


def joint_timeline(repo: Repository, project_id: str, short_number: str, operator_id: str) -> dict:
    """``{"days": [{"label", "items"}], "standing": {...}}`` for the page."""
    project, _ = checked_access(repo, project_id, operator_id, "viewer")
    joint = repo.find_joint(project_id, short_number)
    if joint is None:
        raise JointNotFound(short_number)
    record = JointRecord(repo, joint)
    spec = get_riser_model(project.riser_model).spec
    zone = _zone(project.report_timezone)

    versions = list(repo.extraction_history(joint.id))
    audit = list(repo.audit_for(joint.id))
    people = {v.operator_id for v in versions} | {e.get("operator_id") for e in audit}
    emails = repo.emails_for([p for p in people if p])
    current = {r.id for r in record.latest.values()}
    restored = {
        (e["detail"].get("photo_id"), e["detail"].get("to_version")): e["detail"].get(
            "restored_version"
        )
        for e in audit
        if e["event"] == "findings.restored" and e.get("detail")
    }
    kept = {
        (e["detail"].get("photo_id"), e["detail"].get("to_version"))
        for e in audit
        if e["event"] == "findings.kept" and e.get("detail")
    }

    entries = []
    previous: dict = {}
    for rec in sorted(versions, key=lambda r: (r.created_at, r.version)):
        before = previous.get(rec.photo_id)
        previous[rec.photo_id] = rec
        entry = _version_entry(rec, before, spec, emails, rec.id in current, restored)
        if before is not None and record.read_from(before) != record.read_from(rec):
            _of_new_photo(entry, rec, before, spec, kept)
        entries.append(entry)
    for event in audit:
        entry = _event_entry(event, emails)
        if entry:
            entries.append(entry)
    entries.sort(key=lambda e: e["at"], reverse=True)

    return {"days": _by_day(entries, zone), "standing": _standing(record, audit, emails, zone)}


# ---------------------------------------------------------------------------
# Readings and corrections


def _version_entry(rec, before, spec, emails, is_current, restored) -> dict:
    ptype = rec.photo_type or "a photo of unknown type"
    findings = rec.findings.get("findings") or []
    warnings = rec.findings.get("warnings") or []
    entry = _entry(rec.created_at, "read", None, "")
    entry["version"] = {"extraction_id": rec.id, "number": rec.version, "current": is_current}
    if rec.source != "operator":
        entry.update(
            who="Vision model",
            what=f"read the {ptype} photo",
            note=f"{_count(len(findings), 'finding')} · {_count(len(warnings), 'warning')}",
            changes=[_change("+", _name(f, spec), f.get("raw_text") or "") for f in findings],
        )
        return entry
    back_to = restored.get((rec.photo_id, rec.version))
    entry.update(
        kind="restore" if back_to else "edit",
        who=emails.get(rec.operator_id, "An operator"),
        what=f"restored the {ptype} photo to version {back_to}"
        if back_to
        else f"corrected the {ptype} photo",
        tag=(f"{ptype} v{rec.version}", "plain"),
        changes=version_changes(before, rec, spec) if before else [],
    )
    return entry


def version_changes(before, after, spec) -> list:
    """What changed from one version of a photo's findings to the next:
    details, then markings by component."""
    changes = []
    for key, label in DETAILS:
        old, new = _detail(before, key), _detail(after, key)
        if old != new:
            changes.append(_change("~", label, old, new))
    old_lines = _by_component(before.findings.get("findings") or [], spec)
    new_lines = _by_component(after.findings.get("findings") or [], spec)
    for component in list(dict.fromkeys([*old_lines, *new_lines])):
        olds = [r for r in old_lines.get(component, []) if r not in new_lines.get(component, [])]
        news = [r for r in new_lines.get(component, []) if r not in old_lines.get(component, [])]
        name = component[1]
        for old, new in zip(olds, news, strict=False):
            changes.append(_change("~", name, old, new))
        for old in olds[len(news) :]:
            changes.append(_change("−", name, old))
        for new in news[len(olds) :]:
            changes.append(_change("+", name, new))
    return changes


def _by_component(findings, spec) -> dict:
    out: dict = {}
    for f in findings:
        out.setdefault((_code(f, spec), _name(f, spec)), []).append(
            (f.get("raw_text") or "").strip()
        )
    return out


def _detail(rec, key):
    if key == "photo_type":
        return rec.photo_type or "unknown"
    value = rec.findings.get(key)
    if key == "rfid_present":
        return {True: "present", False: "missing"}.get(value, "not visible")
    return value or ("no signature" if key == "signature" else "—")


def _code(f, spec):
    try:
        return resolve_component(f.get("component"), spec) if f.get("component") else ""
    except Exception:
        return f.get("component") or ""


def _name(f, spec):
    code = _code(f, spec)
    return spec.components.get(code, f.get("component") or "Unrecognised")


def _of_new_photo(entry, rec, before, spec, kept) -> None:
    """A version made after the photo was replaced: say so, and show what
    the new photo changed rather than everything it reads."""
    ptype = rec.photo_type or "a photo of unknown type"
    if (rec.photo_id, rec.version) in kept:
        entry.update(what=f"kept the {ptype} findings for the new photo", changes=[])
        return
    if rec.source == "operator":
        return
    changes = version_changes(before, rec, spec)
    entry.update(
        what=f"read the new {ptype} photo",
        tag=(f"{ptype} v{rec.version}", "plain"),
        note=f"Compared with version {before.version}, from the earlier photo"
        + ("" if changes else ": nothing changed")
        + ".",
        changes=changes,
    )
    # What changed is the point: open, like a correction's.
    entry["kind"] = "reread"


# ---------------------------------------------------------------------------
# Everything else the audit trail recorded


def _event_entry(event, emails):
    """One audit event as a line of the history, or None for the quiet ones."""
    describe = _DESCRIBE.get(event["event"])
    if describe is None:
        return None
    detail = event.get("detail") or {}
    who = emails.get(event.get("operator_id")) if event.get("operator_id") else None
    return describe(event["occurred_at"], who, detail)


def _sheets_built(at, who, detail):
    written = " · ".join(t.replace("_", " ") for t in detail.get("written") or [])
    built_from = ", ".join(
        f"{b['photo_type']} v{b['version']}" for b in detail.get("built_from") or []
    )
    entry = _entry(at, "sheets", who or "System", "built the sheets")
    entry["note"] = " · ".join(
        x for x in (written, f"from {built_from}" if built_from else "") if x
    )
    if detail.get("errors"):
        entry["tag"] = (_count(len(detail["errors"]), "problem"), "warn")
        entry["note"] += " · " + "; ".join(detail["errors"][:3])
    return entry


def _approved(at, who, detail):
    return _entry(at, "approve", who or "Someone", "approved the sheets")


def _auto_approved(at, who, detail):
    entry = _entry(at, "approve", "System", "approved the sheets automatically")
    entry["note"] = "No warnings, and the project approves clean joints by itself."
    return entry


def _flagged(at, who, detail):
    entry = _entry(at, "flag", "System", "left the joint for a person to check")
    warnings = detail.get("warnings") or []
    entry["note"] = f"{_count(len(warnings), 'warning')}: " + "; ".join(
        str(w) for w in warnings[:3]
    )
    return entry


def _drive(at, who, detail):
    # Replacements recorded one by one (photo.replaced) are not counted twice.
    replaced = 0 if detail.get("replacements_listed") else detail.get("photos_replaced") or 0
    parts = [
        _count(detail.get("photos_discovered") or 0, "new photo"),
        _count(replaced, "replaced photo"),
        _count(detail.get("photos_removed") or 0, "removed photo"),
    ]
    said = [p for p in parts if not p.startswith("0 ")]
    if not said:
        return None
    return _entry(at, "drive", "Drive", ", ".join(said) + " in the joint's folder")


def _replaced(at, who, detail):
    ptype = detail.get("photo_type")
    entry = _entry(at, "replaced", "Drive", f"replaced the {ptype or 'unplaced'} photo")
    entry["tag"] = ("findings out of date", "warn")
    entry["note"] = (
        f"{detail.get('filename') or 'The file'} has new content. Its findings describe the "
        "photo that was there before until it is read again or they are kept."
    )
    return entry


def _moved(at, who, detail):
    ptype = detail.get("photo_type")
    route = f"from {detail.get('from_joint') or '?'} to {detail.get('to_joint') or '?'}"
    entry = _entry(at, "drive", "Drive", f"moved the {ptype or 'unplaced'} photo {route}")
    entry["note"] = (
        f"{detail.get('filename') or 'The file'} was moved to another joint's folder. "
        "Its findings went with it."
    )
    return entry


def _serial_change(detail) -> str:
    """`` · serial A → B`` for a rename that changed it, or nothing."""
    if "serial_to" not in detail or detail.get("serial_to") == detail.get("serial_from"):
        return ""
    if detail.get("serial_to") is None:
        return " · serial cleared"
    return f" · serial {detail.get('serial_from') or 'none'} → {detail['serial_to']}"


def _renamed_joint(at, who, detail):
    entry = _entry(
        at,
        "drive",
        "Drive",
        f"renamed the joint's folder from {detail.get('from')} to {detail.get('to')}"
        + _serial_change(detail),
    )
    entry["note"] = "Photos and findings stay; the sheets are rebuilt with the new number."
    return entry


_HELD_BECAUSE = {
    "in_merit": "already in Merit",
    "taken": "the number is another joint's",
}


def _rename_held(at, who, detail):
    why = _HELD_BECAUSE.get(detail.get("reason") or "", "waiting for a person")
    entry = _entry(
        at, "drive", "Drive", f"renamed the folder to {detail.get('to')} · not applied: {why}"
    )
    entry["tag"] = ("waiting for a person", "warn")
    return entry


def _folder_gone(at, who, detail):
    entry = _entry(at, "drive", "Drive", "no longer holds the joint's folder in the project")
    entry["tag"] = ("folder gone", "bad")
    entry["note"] = (
        "Deleted, in the trash, or moved elsewhere. Photos, findings and sheets are kept."
    )
    return entry


def _folder_back(at, who, detail):
    back = "the joint is back in the project" if detail.get("was_removed") else "flag cleared"
    return _entry(at, "drive", "Drive", f"has the joint's folder again · {back}")


def _photo_chosen(at, who, detail):
    entry = _entry(
        at,
        "edit",
        who or "Someone",
        f"chose {detail.get('filename')} as the {detail.get('photo_type')} photo",
    )
    aside = detail.get("set_aside") or []
    if aside:
        entry["note"] = "Set aside, still in Drive: " + ", ".join(aside)
    return entry


def _joint_removed(at, who, detail):
    entry = _entry(at, "drive", who or "Someone", "took the joint out of the project")
    entry["note"] = "Its folder was removed from Drive. This history is kept."
    entry["tag"] = ("removed", "bad")
    return entry


def _upload_started(at, who, detail):
    entry = _entry(at, "merit", who or "System", "started the upload to Merit")
    if detail.get("forced"):
        entry["tag"] = ("forced", "warn")
    return entry


def _inspection_created(at, who, detail):
    return _entry(
        at, "merit", "Merit", f"created inspection {detail.get('inspection_id') or ''}".strip()
    )


def _uploaded(at, who, detail):
    entry = _entry(at, "merit", who or "System", "uploaded the joint to Merit")
    if detail.get("inspection_id"):
        entry["note"] = f"Inspection {detail['inspection_id']}"
    return entry


def _upload_failed(at, who, detail):
    entry = _entry(at, "merit", "Merit", "refused the upload")
    entry["tag"] = ("failed", "warn")
    entry["note"] = str(detail.get("error") or "")
    return entry


def _upload_abandoned(at, who, detail):
    return _entry(at, "merit", "System", "gave up on an upload that never reported back")


# Readings, corrections and restores come from the versions themselves; a
# claim is only who had the page open. Neither is listed from the trail.
_DESCRIBE = {
    "sheets.generated": _sheets_built,
    "joint.approved": _approved,
    "joint.auto_approved": _auto_approved,
    "joint.flagged_for_review": _flagged,
    "joint.synced_from_drive": _drive,
    "photo.replaced": _replaced,
    "photo.moved": _moved,
    "joint.renamed": _renamed_joint,
    "joint.rename_held": _rename_held,
    "joint.folder_gone": _folder_gone,
    "joint.folder_back": _folder_back,
    "photo.chosen": _photo_chosen,
    "joint.removed": _joint_removed,
    "merit.upload_started": _upload_started,
    "merit.inspection_created": _inspection_created,
    "merit.uploaded": _uploaded,
    "merit.upload_failed": _upload_failed,
    "merit.upload_abandoned": _upload_abandoned,
}


# ---------------------------------------------------------------------------
# Where the joint stands now


def _standing(record, audit, emails, zone) -> dict:
    replaced = set(record.replaced_types)
    photos = [
        {
            "type": ptype,
            "version": rec.version,
            "by": emails.get(rec.operator_id, "an operator")
            if rec.source == "operator"
            else "vision model",
            "when": _short(rec.created_at, zone),
            "replaced": ptype in replaced,
        }
        for ptype, rec in sorted(record.latest.items())
    ]
    sheets = list(record.sheets.values())
    # When the current sheets were built: the last build the trail records.
    builds = [e["occurred_at"] for e in audit if e["event"] == "sheets.generated"]
    approved = [s for s in sheets if s.approved_at]
    uploads = list(record.uploads)
    last = uploads[-1] if uploads else None
    built_from = sheets[0].built_from if sheets else []
    return {
        "photos": photos,
        "sheets_built": _short(max(builds), zone)
        if sheets and builds
        else ("yes" if sheets else None),
        "built_from": ", ".join(f"{b['photo_type']} v{b['version']}" for b in built_from or []),
        "stale": record.sheets_stale,
        "replaced": sorted(replaced),
        "approved": bool(sheets) and len(approved) == len(sheets) and not replaced,
        "approval_withdrawn": bool(sheets) and len(approved) == len(sheets) and bool(replaced),
        "approved_by": (
            emails.get(approved[0].approved_by, "an operator")
            if approved[0].approved_by
            else "the system"
        )
        if approved
        else None,
        "approved_at": _short(approved[0].approved_at, zone) if approved else None,
        "merit": {"status": last.status, "inspection_id": last.inspection_id, "error": last.error}
        if last
        else None,
    }


# ---------------------------------------------------------------------------
# Small helpers


def _entry(at, kind, who, what) -> dict:
    return {
        "at": at,
        "kind": kind,
        "group": GROUPS[kind],
        "who": who,
        "what": what,
        "tag": None,
        "note": "",
        "changes": [],
        "version": None,
    }


def _change(mark, field, old, new=None) -> dict:
    return {"mark": mark, "field": field, "from": old, "to": new}


def _count(n, word) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _zone(name):
    try:
        return ZoneInfo(name or "UTC")
    except Exception:
        return UTC


def _local(at, zone):
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return at.astimezone(zone)


def short_time(at, timezone_name) -> str:
    """``today 14:20``, ``yesterday 09:05`` or a date, in the project's zone."""
    return _short(at, _zone(timezone_name))


def _short(at, zone) -> str:
    if at is None:
        return ""
    local = _local(at, zone)
    today = datetime.now(zone).date()
    if local.date() == today:
        return f"today {local:%H:%M}"
    if local.date() == today - timedelta(days=1):
        return f"yesterday {local:%H:%M}"
    return f"{local:%Y-%m-%d %H:%M}"


def _by_day(entries, zone) -> list:
    days: list = []
    today = datetime.now(zone).date()
    for entry in entries:
        local = _local(entry["at"], zone)
        day = local.date()
        label = (
            "Today"
            if day == today
            else "Yesterday"
            if day == today - timedelta(days=1)
            else f"{day:%A %d %B %Y}"
        )
        if not days or days[-1]["label"] != label:
            days.append({"label": label, "entries": []})
        days[-1]["entries"].append({**entry, "time": f"{local:%H:%M}"})
    return days
