"""What changed since someone last looked: the bell, the dashboard's marks,
and what a joint page says is new for them.

Nothing here is stored apart from when each person last looked. The changes
are audit entries already (ADR-0008); a change is new for a person when it
happened after the latest of their joining the project, their last opening
the joint, and their last "Mark all seen". So a notice cannot drift from the
history it points at: it is that history, filtered.

Who is told what: changes made in Drive, and Merit refusing or never
answering. Approvals, readings and corrections are people's own work in the
app and are left to History. A Drive check that fails is said apart: it is
the project's state rather than an event, so it stays until a check works.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .access import checked_access
from .inspection.joint import JointNotFound
from .repository import Repository

NOTICE_EVENTS = (
    "joint.synced_from_drive",
    "photo.replaced",
    "photo.moved",
    "joint.renamed",
    "joint.rename_held",
    "joint.folder_gone",
    "joint.folder_back",
    "merit.upload_failed",
    "merit.upload_abandoned",
)

# Shown as warnings: Merit problems, renames waiting for a person, and a
# joint's folder gone from Drive.
WARNING_EVENTS = (
    "merit.upload_failed",
    "merit.upload_abandoned",
    "joint.rename_held",
    "joint.folder_gone",
)

_HELD_BECAUSE = {"in_merit": "already in Merit", "taken": "the number is another joint's"}

BELL_LIMIT = 50


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def describe(entry: dict) -> tuple[str, str]:
    """``(sentence, short label)`` for one change, from the joint's side."""
    d = entry.get("detail") or {}
    event = entry["event"]
    ptype = d.get("photo_type") or "A"
    if event == "photo.moved":
        if d.get("to_joint") == entry.get("short_number"):
            return f"{ptype} photo moved in from {d.get('from_joint') or '?'}", "photo moved in"
        return f"{ptype} photo moved to {d.get('to_joint') or '?'}", "photo moved out"
    if event == "photo.replaced":
        return f"{ptype} photo replaced in Drive", "photo replaced"
    if event == "joint.renamed":
        cleared = "serial_to" in d and d["serial_to"] is None and d.get("serial_from")
        return (
            f"folder renamed from {d.get('from')}" + ("; serial cleared" if cleared else ""),
            "renamed",
        )
    if event == "joint.folder_gone":
        return "folder gone from Drive", "folder gone"
    if event == "joint.folder_back":
        return "folder back in Drive", "folder back"
    if event == "joint.rename_held":
        why = _HELD_BECAUSE.get(d.get("reason") or "", "a person decides")
        return f"folder renamed to {d.get('to')}, waiting ({why})", "rename waiting"
    if event == "merit.upload_failed":
        return "Merit refused the upload", "Merit refused"
    if event == "merit.upload_abandoned":
        return "the Merit upload never reported back", "Merit no answer"
    arrived, removed = d.get("photos_discovered") or 0, d.get("photos_removed") or 0
    parts = [
        _plural(arrived, "new photo") if arrived else "",
        f"{_plural(removed, 'photo')} removed" if removed else "",
    ]
    said = " and ".join(p for p in parts if p) or "photos changed in Drive"
    label = _plural(arrived, "new photo") if arrived and not removed else said
    return said, label


def _item(entry: dict) -> dict:
    sentence, label = describe(entry)
    return {
        **entry,
        "sentence": sentence,
        "label": label,
        "warn": entry["event"] in WARNING_EVENTS,
    }


def bell(repo: Repository, operator_id: str) -> dict:
    """Everything new for the person across their projects, newest first."""
    items = [
        _item(e) for e in repo.unseen_changes(operator_id, NOTICE_EVENTS, limit=BELL_LIMIT + 1)
    ]
    errors = repo.sync_errors_for(operator_id)
    more = len(items) > BELL_LIMIT
    items = items[:BELL_LIMIT]
    return {
        "items": items,
        "errors": errors,
        "count": len(items) + len(errors),
        "more": more,
    }


def by_joint(repo: Repository, operator_id: str, project_id: str) -> dict:
    """``{joint_id: {"label", "warn", "count", "sentences"}}`` for the dashboard."""
    marks: dict = {}
    for e in repo.unseen_changes(operator_id, NOTICE_EVENTS, project_id=project_id, limit=1000):
        item = _item(e)
        mark = marks.setdefault(
            e["joint_id"], {"labels": [], "sentences": [], "warn": False, "count": 0}
        )
        mark["labels"].append(item["label"])
        mark["sentences"].append(item["sentence"])
        mark["warn"] = mark["warn"] or item["warn"]
        mark["count"] += 1
    for mark in marks.values():
        # The newest change names the mark; several are counted.
        mark["label"] = mark["labels"][0] if mark["count"] == 1 else f"{mark['count']} changes"
    return marks


def for_joint(repo: Repository, operator_id: str, project_id: str, joint_id: str) -> dict:
    """What is new on one joint for the person, and when they last opened it."""
    items = [
        _item(e)
        for e in repo.unseen_changes(
            operator_id, NOTICE_EVENTS, project_id=project_id, joint_id=joint_id, limit=100
        )
    ]
    moments = {e["occurred_at"] for e in items}
    return {
        "items": items,
        "seen_at": repo.joint_seen_at(operator_id, joint_id),
        "moments": moments,
        # Opening History is another page view, after this one has marked
        # the joint seen: the link carries where "new" starts.
        "since": (min(moments) - timedelta(microseconds=1)).isoformat() if moments else None,
    }


def changed_since(
    repo: Repository, operator_id: str, project_id: str, joint_id: str, since: datetime
) -> list:
    """Changes to the joint after ``since``, whoever has seen them: what an
    open page has not shown yet."""
    return [
        _item(e)
        for e in repo.audit_since(project_id, since, events=NOTICE_EVENTS)
        if e.get("joint_id") == joint_id and e["occurred_at"] > since
    ]


def mark_seen(
    repo: Repository, project_id: str, short_number: str, operator_id: str, shown_at: str | None
) -> None:
    """The person was shown the joint as it stood when its page was built.

    ``shown_at`` comes back from the page, so it is checked: unreadable or
    in the future, it counts as now, and a page cannot claim to have shown
    something that happened after it was built.
    """
    checked_access(repo, project_id, operator_id, "viewer")
    joint = repo.find_joint(project_id, short_number)
    if joint is None:
        raise JointNotFound(short_number)
    now = datetime.now(UTC)
    try:
        at = datetime.fromisoformat(shown_at or "")
    except ValueError:
        at = now
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    repo.mark_joint_seen(operator_id, joint.id, min(at, now))


def mark_all_seen(repo: Repository, operator_id: str) -> None:
    repo.mark_all_seen(operator_id, datetime.now(UTC))
