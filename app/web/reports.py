"""The Reports page: the record of the day, and how the work is going.

The day's figures and alerts as the daily report has them, what happened
today, the last fortnight, and the reports filed in Drive. What a report says
is ``app.reports``; this shows it, and turns the audit trail into sentences a
person reads at a glance. The joints themselves are the dashboard's.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ..access import Operator, role_allows
from ..deps import get_drive, get_repository
from ..inspection.joint import natural_key
from ..inspection.sheets import XLSX_MIME
from ..reports import content, daily, day
from ..repository import Repository
from .pages import PROGRESS, PageNotFound, page, require_page_role, same_origin, web_operator

router = APIRouter(include_in_schema=False)

# Bookkeeping the trail must keep and a person need not read.
QUIET_EVENTS = (
    "project.reconciled",
    "joint.claimed",
    "joint.released",
    "merit.upload_started",
    "merit.inspection_created",
    "report.generated",
)
FILED_SHOWN = 5


@router.get("/projects/{project_id}/reports", response_class=HTMLResponse)
def reports_page(
    request: Request,
    project_id: str,
    all_reports: bool = False,
    notice: str | None = None,
    error: str | None = None,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
):
    role = require_page_role(repo, project_id, operator, "viewer")
    project = repo.get_project(project_id)
    if project is None:
        raise PageNotFound()
    now = datetime.now(UTC)
    config = repo.get_project_config(project_id)
    alerts = content.alerts(repo, project_id, operator.id)
    rows = content.joint_rows(repo, project)
    today = day.today_entries(repo, project, now, skip=QUIET_EVENTS)
    reports = repo.daily_reports(project_id, limit=1000)
    filed = reports if all_reports else reports[:FILED_SHOWN]
    people = {e["operator_id"] for e in today} | {r.generated_by for r in filed}
    emails = repo.emails_for([p for p in people if p])
    joints = {j.id: j for j in repo.list_joints(project_id)}
    statuses = [r["status"] for r in rows]
    return page(
        request,
        "reports.html",
        operator=operator,
        project=project,
        role=role,
        local=now.astimezone(day.project_zone(project.report_timezone)),
        header=config.header if config else {},
        tiles=day.figures(rows, alerts, len(config.serials) if config else None, today),
        progress=[
            (key, label, sum(1 for s in statuses if s in group)) for key, group, label in PROGRESS
        ],
        joint_count=len(rows),
        alert_groups=_by_joint(alerts, joints),
        alert_count=len(alerts),
        today_counts=day.today_counts(today),
        today=_today_lines(today, emails, joints),
        trend=day.trend(repo, project, now, rows),
        reports=filed,
        report_count=len(reports),
        report_alerts=_report_alerts(repo, project_id, filed),
        emails=emails,
        can_generate=role_allows(role, "editor"),
        filing_hour=daily.FILING_HOUR,
        notice=notice,
        error=error,
    )


def _by_joint(alerts: list, joints: dict) -> list:
    """The alerts grouped by joint, the joint with the worst first."""
    serials = {j.short_number: j.serial_number for j in joints.values()}
    groups: dict = {}
    for a in alerts:
        groups.setdefault(a["joint"], []).append(a)
    out = [
        {
            "joint": short,
            "serial": serials.get(short),
            "photo_id": found[0]["photo_id"],
            "photo_type": found[0]["photo_type"],
            "alerts": found,
        }
        for short, found in groups.items()
    ]
    out.sort(key=lambda g: (-max(a["condition"] for a in g["alerts"]), natural_key(g["joint"])))
    return out


def _today_lines(entries: list, emails: dict, joints: dict) -> list:
    """Today, newest first: one line per joint and kind of thing done."""
    groups: dict = {}
    for e in entries:
        groups.setdefault((e["joint_id"], e["event"]), []).append(e)
    lines = []
    for (joint_id, event), found in groups.items():
        last = found[-1]
        what = describe(last)
        if event == "photo.extracted" and len(found) > 1:
            what = f"Read {len(found)} photos"
        elif len(found) > 1:
            what += " (twice)" if len(found) == 2 else f" ({len(found)} times)"
        who = _who(last, emails)
        joint = joints.get(joint_id or "")
        lines.append(
            {
                "when": last["occurred_at"],
                "joint": joint.short_number if joint else None,
                "what": what,
                "who": None if who == "System" else who,
            }
        )
    lines.sort(key=lambda line: line["when"], reverse=True)
    return lines


def _report_alerts(repo, project_id: str, filed: list) -> dict:
    """``{report_id: alerts}`` for the reports shown, as each was filed."""
    stamped = [r.generated_at for r in filed if r.generated_at]
    if not stamped:
        return {}
    since = min(stamped) - timedelta(minutes=5)
    return {
        (e.get("detail") or {}).get("report_id"): (e.get("detail") or {}).get("alerts")
        for e in repo.audit_since(project_id, since, events=("report.generated",))
    }


@router.get("/projects/{project_id}/reports/today.xlsx")
def download_today(
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
):
    """Today's report as it is now, without filing it."""
    require_page_role(repo, project_id, operator, "viewer")
    name, data = daily.report_now(repo, project_id, operator.id)
    return Response(
        data,
        media_type=XLSX_MIME,
        headers={"Content-Disposition": f'attachment; filename="{quote(name)}"'},
    )


@router.post("/projects/{project_id}/reports/generate")
def generate(
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    try:
        report = daily.generate_now(repo, drive, project_id, operator.id)
    except Exception as e:
        query = urlencode({"error": f"The report could not be filed in Drive: {e}"})
        return RedirectResponse(f"/projects/{project_id}/reports?{query}", status_code=303)
    query = urlencode(
        {
            "notice": f"{report.file_name} filed in the project's Drive folder ({daily.REPORTS_FOLDER})."
        }
    )
    return RedirectResponse(f"/projects/{project_id}/reports?{query}", status_code=303)


@router.get("/projects/{project_id}/reports/{report_id}/download")
def download(
    project_id: str,
    report_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
):
    require_page_role(repo, project_id, operator, "viewer")
    report = next(
        (r for r in repo.daily_reports(project_id, limit=1000) if r.id == report_id), None
    )
    if report is None:
        raise PageNotFound()
    return Response(
        drive.download(report.drive_file_id),
        media_type=XLSX_MIME,
        headers={"Content-Disposition": f'attachment; filename="{report.file_name}"'},
    )


# ---------------------------------------------------------------------------
# The trail, in sentences
# ---------------------------------------------------------------------------


def _who(entry: dict, emails: dict) -> str:
    if entry["actor"] == "system":
        return "System"
    return emails.get(entry["operator_id"] or "", "An operator")


def describe(entry: dict) -> str:
    """One audit entry as a sentence. Unknown events by their name."""
    d = entry.get("detail") or {}
    event = entry["event"]
    simple = {
        "joint.approved": "Approved the sheets",
        "joint.auto_approved": "Approved automatically: no warnings",
        "project.created": "Created the project",
        "project.processing_requested": "Started Process now",
        "project.merit_site_set": f"Set the Merit site to {d.get('site_id')}",
        "project.autonomy_set": f"Set approval to {d.get('autonomy')}",
        "project.timezone_set": f"Set the report time zone to {d.get('timezone')}",
        "merit.uploaded": f"Uploaded to Merit as inspection {d.get('inspection_id')}",
        "merit.upload_failed": f"Merit upload failed: {d.get('error')}",
        "merit.upload_abandoned": "Set aside an upload that never reported back",
        "report.generated": f"Filed the daily report {d.get('file')}",
        "findings.restored": f"Restored version {d.get('restored_version')} of a photo",
        "project.member_removed": "Removed someone from the project",
        "project.drive_folder_changed": f"Pointed the project at the Drive folder {d.get('folder_name')}",
        "joint.renamed": f"Joint folder renamed in Drive from {d.get('from')} to {d.get('to')}",
        "joint.folder_gone": "Joint folder gone from Drive; the joint is kept and flagged",
        "joint.folder_back": "Joint folder back in Drive",
        "joint.removed": f"Took {d.get('short_number')} out of the project; its history is kept",
        "photo.chosen": (
            f"Chose {d.get('filename')} as the {d.get('photo_type')} photo; "
            f"set aside {', '.join(d.get('set_aside') or []) or 'none'}"
        ),
        "joint.rename_held": (
            f"Joint folder renamed in Drive to {d.get('to')}; not applied, waiting for a person"
        ),
    }
    if event in simple:
        return simple[event]
    return _describe_counted(event, d) or event


def _describe_counted(event: str, d: dict) -> str | None:
    if event == "photo.extracted":
        return f"Read {d.get('filename') or 'a photo'} as {d.get('photo_type') or 'unknown type'}"
    if event == "findings.edited":
        if d.get("moved_from"):
            return f"Changed a photo from {d['moved_from']} to {d.get('photo_type')}"
        return f"Corrected the {d.get('photo_type')} findings"
    if event == "photo.replaced":
        return f"{d.get('photo_type') or 'A'} photo replaced in Drive: findings out of date"
    if event == "photo.moved":
        return (
            f"{d.get('photo_type') or 'A'} photo moved in Drive "
            f"from {d.get('from_joint') or '?'} to {d.get('to_joint') or '?'}"
        )
    if event == "findings.kept":
        return f"Kept the {d.get('photo_type')} findings for the new photo"
    if event == "sheets.generated":
        names = [
            t.replace("_", " ").capitalize() if "_" in t else t for t in d.get("written") or []
        ]
        return "Built sheets: " + (", ".join(names) or "none")
    if event == "joint.flagged_for_review":
        return f"Sent to a reviewer: {len(d.get('warnings') or [])} warning(s)"
    if event == "joint.synced_from_drive":
        return (
            f"Drive changed: {d.get('photos_discovered', 0)} new, "
            f"{d.get('photos_replaced', 0)} replaced, {d.get('photos_removed', 0)} removed"
        )
    if event in ("project.serials_synced", "project.serials_imported"):
        count = len(d.get("changes") or []) or d.get("count", 0)
        source = f" from {d['file']}" if d.get("file") else ""
        return f"Updated {count} serial number(s){source}"
    if event == "project.member_added":
        return f"Gave {d.get('email') or 'someone'} the {d.get('role')} role"
    return None
