"""The Reports page: alerts, daily reports, and what has happened.

What a report says is ``app.reports``; this shows it, and turns the audit
trail into sentences a person reads at a glance.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ..access import Operator, role_allows
from ..deps import get_drive, get_repository
from ..inspection.sheets import XLSX_MIME
from ..reports import content, daily
from ..repository import Repository
from .pages import PageNotFound, page, require_page_role, same_origin, web_operator

router = APIRouter(include_in_schema=False)

# Bookkeeping the trail must keep and a person need not read.
QUIET_EVENTS = (
    "project.reconciled",
    "joint.claimed",
    "joint.released",
    "merit.upload_started",
    "merit.inspection_created",
)
ACTIVITY_SHOWN = 100


@router.get("/projects/{project_id}/reports", response_class=HTMLResponse)
def reports_page(
    request: Request,
    project_id: str,
    notice: str | None = None,
    error: str | None = None,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
):
    role = require_page_role(repo, project_id, operator, "viewer")
    project = repo.get_project(project_id)
    entries = repo.recent_audit(project_id, ACTIVITY_SHOWN, skip=QUIET_EVENTS)
    reports = repo.daily_reports(project_id)
    people = {e["operator_id"] for e in entries} | {r.generated_by for r in reports}
    emails = repo.emails_for([p for p in people if p])
    joints = {j.id: j.short_number for j in repo.list_joints(project_id)}
    return page(
        request,
        "reports.html",
        operator=operator,
        project=project,
        role=role,
        alerts=content.alerts(repo, project_id, operator.id),
        reports=reports,
        activity=[
            {
                "when": e["occurred_at"],
                "who": _who(e, emails),
                "joint": joints.get(e["joint_id"] or ""),
                "what": describe(e),
            }
            for e in entries
        ],
        emails=emails,
        can_generate=role_allows(role, "editor"),
        filing_hour=daily.FILING_HOUR,
        notice=notice,
        error=error,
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
    if event == "sheets.generated":
        return "Built sheets: " + (", ".join(d.get("written") or []) or "none")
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
