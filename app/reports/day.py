"""The day at a glance: the figures, today's work, and the last fortnight.

What the Reports page shows beside the filed reports. The figures are the
daily report's own (``content``), with what today added to them; the rest is
counted from the audit trail, in the project's own day.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ..repository import Repository

APPROVED = ("joint.approved", "joint.auto_approved")
UPLOADED = ("merit.uploaded",)

# What today's line counts, and from which events. Approvals and uploads
# count joints; the rest count what happened.
TODAY = (
    ("photos read", ("photo.extracted",), False),
    ("corrected", ("findings.edited", "findings.kept", "findings.restored"), False),
    ("approved", APPROVED, True),
    ("to Merit", UPLOADED, True),
    ("photo replaced", ("photo.replaced",), False),
)
TREND_DAYS = 14

# Past "approved": a joint in Merit, or on its way there, was approved.
PAST_APPROVAL = ("approved", "upload_pending", "upload_failed", "uploaded")


def project_zone(name: str | None):
    try:
        return ZoneInfo(name or "UTC")
    except Exception:
        return UTC


def start_of_day(now_local: datetime) -> datetime:
    return datetime.combine(now_local.date(), time(), tzinfo=now_local.tzinfo)


def today_entries(repo: Repository, project, now: datetime, skip: tuple = ()) -> list:
    """Everything the trail recorded since midnight, project time, oldest first."""
    since = start_of_day(now.astimezone(project_zone(project.report_timezone)))
    return [
        e for e in repo.audit_since(project.id, since.astimezone(UTC)) if e["event"] not in skip
    ]


def today_counts(entries: list) -> list:
    """``[(label, number)]`` for today's line, leaving out what is nought."""
    out = []
    for label, events, joints in TODAY:
        hits = [e for e in entries if e["event"] in events]
        n = len({e["joint_id"] for e in hits}) if joints else len(hits)
        if n:
            out.append((label, n))
    return out


def figures(rows: list, alerts: list, dictionary_size: int | None, today: list) -> list:
    """The day's figures as tiles: ``{label, value, sub, tone}``."""
    joints = len(rows)
    with_sheets = sum(1 for r in rows if r["sheets"])
    approved_today = len({e["joint_id"] for e in today if e["event"] in APPROVED})
    uploaded_today = len({e["joint_id"] for e in today if e["event"] in UPLOADED})
    return [
        {
            "label": "In the dictionary",
            "value": dictionary_size if dictionary_size is not None else "—",
            "sub": "joints in the config file"
            if dictionary_size is not None
            else "no config file read",
        },
        {
            "label": "With sheets",
            "value": with_sheets,
            "sub": f"{round(100 * with_sheets / joints)}% of the joints"
            if joints
            else "no joints yet",
        },
        {
            "label": "Approved",
            "value": sum(1 for r in rows if r["status"] in PAST_APPROVAL),
            "sub": f"{approved_today} today",
        },
        {
            "label": "In Merit",
            "value": sum(1 for r in rows if r["uploaded"]),
            "sub": f"{uploaded_today} today",
        },
        {
            "label": "Condition 4",
            "value": sum(1 for a in alerts if a["condition"] == 4),
            "sub": "re-inspect",
            "tone": "c4",
        },
        {
            "label": "Condition 5",
            "value": sum(1 for a in alerts if a["condition"] >= 5),
            "sub": "replace",
            "tone": "c5",
        },
    ]


def trend(repo: Repository, project, now: datetime, rows: list) -> dict:
    """Joints approved and sent to Merit on each of the last fortnight's days."""
    zone = project_zone(project.report_timezone)
    first = start_of_day(now.astimezone(zone)) - timedelta(days=TREND_DAYS - 1)
    days: dict[date, tuple[set, set]] = {
        (first + timedelta(days=i)).date(): (set(), set()) for i in range(TREND_DAYS)
    }
    for e in repo.audit_since(project.id, first.astimezone(UTC), APPROVED + UPLOADED):
        day = e["occurred_at"].astimezone(zone).date()
        if day in days and e["joint_id"]:
            days[day][0 if e["event"] in APPROVED else 1].add(e["joint_id"])
    shown = [{"date": day, "approved": len(a), "uploaded": len(u)} for day, (a, u) in days.items()]
    uploaded = sum(len(u) for _, u in days.values())
    per_day = round(uploaded / TREND_DAYS, 1)
    return {
        "days": shown,
        "most": max([1, *(max(len(a), len(u)) for a, u in days.values())]),
        "per_day": int(per_day) if per_day.is_integer() else per_day,
        "not_in_merit": sum(1 for r in rows if not r["uploaded"]),
    }
