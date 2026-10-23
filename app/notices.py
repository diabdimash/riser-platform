"""What changed since someone last looked: the bell, the dashboard's marks,
and what a joint page says is new for them.

Nothing here is stored apart from how far each person has looked. The
changes are audit entries already (ADR-0008); a change is new for a person
when it happened after they joined the project and is numbered after the
last entry a page showed them on the joint and after their last "Mark all
seen". So a notice cannot drift from the history it points at: it is that
history, filtered. Numbers rather than times: entries are numbered in the
order they are made, so no page's clock has to agree with the database's.

Who is told what: changes made in Drive, and Merit refusing or never
answering. Approvals, readings and corrections are people's own work in the
app and are left to History. A Drive check that fails is said apart: it is
the project's state rather than an event, so it stays until a check works.
"""

from __future__ import annotations

from .access import checked_access
from .drive_sync import DRIVE_EVENTS, drive_sentence, grouped
from .inspection.joint import JointNotFound
from .repository import Repository

NOTICE_EVENTS = (*DRIVE_EVENTS, "merit.upload_failed", "merit.upload_abandoned")

# Shown as warnings: Merit problems, renames waiting for a person, and a
# joint's folder gone from Drive.
WARNING_EVENTS = (
    "merit.upload_failed",
    "merit.upload_abandoned",
    "joint.rename_held",
    "joint.folder_gone",
)

BELL_LIMIT = 50


def describe(entry: dict) -> tuple[str, str]:
    """``(sentence, short label)`` for one change; the label from the side of
    the joint it is shown on, when the entry names it."""
    d = entry.get("detail") or {}
    event = entry["event"]
    if event == "merit.upload_failed":
        return "Merit refused the upload", "Merit refused"
    if event == "merit.upload_abandoned":
        return "the Merit upload never reported back", "Merit no answer"
    sentence = drive_sentence(event, d) or "photos changed in Drive"
    if event == "photo.moved":
        moved_in = d.get("to_joint") == entry.get("short_number")
        return sentence, "photo moved in" if moved_in else "photo moved out"
    labels = {
        "photo.replaced": "photo replaced",
        "joint.renamed": "renamed",
        "joint.rename_held": "rename waiting",
        "joint.folder_gone": "folder gone",
        "joint.folder_back": "folder back",
    }
    # Photos that arrived or went: the sentence is short enough to be its label.
    return sentence, labels.get(event, sentence)


def _item(entry: dict) -> dict:
    sentence, label = describe(entry)
    return {
        **entry,
        "sentence": sentence,
        "label": label,
        "warn": entry["event"] in WARNING_EVENTS,
    }


def _items(entries: list) -> list:
    return [_item(e) for e in grouped(entries)]


def bell(repo: Repository, operator_id: str) -> dict:
    """Everything new for the person across their projects, newest first,
    and the entry it runs up to: what "Mark all seen" marks."""
    upto = repo.latest_entry()  # first: what lands after it stays new
    items = _items(repo.unseen_changes(operator_id, NOTICE_EVENTS, limit=BELL_LIMIT + 1))
    errors = repo.sync_errors_for(operator_id)
    more = len(items) > BELL_LIMIT
    items = items[:BELL_LIMIT]
    return {
        "items": items,
        "errors": errors,
        "count": len(items) + len(errors),
        "more": more,
        "upto": upto,
    }


def by_joint(repo: Repository, operator_id: str, project_id: str) -> dict:
    """``{joint_id: {"label", "warn", "count", "sentences"}}`` for the dashboard."""
    marks: dict = {}
    for item in _items(
        repo.unseen_changes(operator_id, NOTICE_EVENTS, project_id=project_id, limit=1000)
    ):
        mark = marks.setdefault(
            item["joint_id"], {"labels": [], "sentences": [], "warn": False, "count": 0}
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
    """What is new on one joint for the person, and when they last opened it.

    ``upto`` is the newest entry in the project as the page is built: what
    the page, once shown, says the person has seen up to. ``after`` is where
    "new" starts, for the History link: opening History is another page
    view, after this one has marked the joint seen.
    """
    upto = repo.latest_entry(project_id)  # first: what lands after it stays new
    items = _items(
        repo.unseen_changes(
            operator_id, NOTICE_EVENTS, project_id=project_id, joint_id=joint_id, limit=100
        )
    )
    entries = entry_ids(items)
    return {
        "items": items,
        "seen_at": repo.joint_seen_at(operator_id, joint_id),
        "entries": entries,
        "after": min(entries) - 1 if entries else None,
        "upto": upto,
    }


def entry_ids(items: list) -> set:
    """The audit entries these items say, a run of photos counting each."""
    return {i for e in items for i in e.get("ids") or [e["id"]]}


def changes_after(repo: Repository, project_id: str, joint_id: str, after: int) -> list:
    """Changes to the joint numbered after ``after``, whoever has seen them:
    what an open page has not shown yet."""
    return _items(repo.audit_after(project_id, after, NOTICE_EVENTS, joint_id=joint_id))


def _upto(repo: Repository, said: str | None, project_id: str | None = None) -> int:
    """How far a page says it showed, from the page: checked, since it comes
    back from the browser. Unreadable, it counts as now; it can never claim
    more than there is."""
    latest = repo.latest_entry(project_id)
    try:
        return min(int(said or ""), latest)
    except ValueError:
        return latest


def mark_seen(
    repo: Repository, project_id: str, short_number: str, operator_id: str, upto: str | None
) -> None:
    """The person was shown the joint as it stood when its page was built:
    up to entry ``upto``, which the page carried."""
    checked_access(repo, project_id, operator_id, "viewer")
    joint = repo.find_joint(project_id, short_number)
    if joint is None:
        raise JointNotFound(short_number)
    repo.mark_joint_seen(operator_id, joint.id, _upto(repo, upto, project_id))


def mark_all_seen(repo: Repository, operator_id: str, upto: str | None) -> None:
    """Everything the bell showed, up to entry ``upto``, is seen."""
    repo.mark_all_seen(operator_id, _upto(repo, upto))
