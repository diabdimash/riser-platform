"""Filing the daily report: at 18:00 project time, or when someone asks.

The report is written into the project's Drive folder (``_reports``, which
the Drive sync skips as it does every folder starting with "_") and listed
in the database. The hourly pass files the day's report at its first run at
or after 18:00 in the project's time zone, so a missed hour costs an hour,
not a day. A report someone asked for during the day does not stand in for
the evening's: they answer different questions.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from zoneinfo import ZoneInfo

from ..access import checked_access
from ..inspection.sheets import XLSX_MIME
from ..repository import DailyReport, Repository
from . import content, workbook

REPORTS_FOLDER = "_reports"
FILING_HOUR = 18


def generate_now(repo: Repository, drive, project_id: str, operator_id: str) -> DailyReport:
    """A report of the project as it is now, filed like the evening's."""
    project, _ = checked_access(repo, project_id, operator_id, "editor")
    return file_report(
        repo, drive, project, datetime.now(ZoneInfo(project.report_timezone)), operator_id
    )


def file_if_due(repo: Repository, drive, project, now: datetime) -> DailyReport | None:
    """The evening report, if it is that time and today's is not filed yet."""
    local = now.astimezone(ZoneInfo(project.report_timezone))
    if local.hour < FILING_HOUR:
        return None
    filed = repo.daily_reports(project.id, limit=10)
    if any(r.generated_by is None and r.report_date == local.date() for r in filed):
        return None
    if not repo.list_joints(project.id):
        return None  # nothing found yet, nothing to report
    return file_report(repo, drive, project, local, None)


def build_report(repo: Repository, project, local: datetime) -> tuple:
    """``(file name, bytes, alerts)``: the report as of ``local``, project time.

    The same file whether it is filed in Drive or downloaded from the page.
    """
    config = repo.get_project_config(project.id)
    alerts = content.project_alerts(repo, project)
    rows = content.joint_rows(repo, project)
    figures = content.figures(rows, alerts, len(config.serials) if config else None)
    data = workbook.build(project, config.header if config else {}, local, figures, alerts, rows)
    return f"daily_{local:%Y-%m-%d_%H%M}.xlsx", data, alerts


def report_now(repo: Repository, project_id: str, operator_id: str) -> tuple:
    """``(file name, bytes)``: the report as it would be filed now, not filed."""
    project, _ = checked_access(repo, project_id, operator_id, "viewer")
    name, data, _ = build_report(repo, project, datetime.now(ZoneInfo(project.report_timezone)))
    return name, data


def file_report(
    repo: Repository, drive, project, local: datetime, operator_id: str | None
) -> DailyReport:
    """Build the report as of ``local`` (project time), file it, and list it."""
    name, data, alerts = build_report(repo, project, local)
    folder = drive.create_folder(project.drive_folder_id, REPORTS_FOLDER)
    file_id = drive.upload(folder, name, data, XLSX_MIME)
    digest = hashlib.sha256(data).hexdigest()
    with repo.transaction():
        report = repo.add_daily_report(
            project.id, local.date(), file_id, name, digest, generated_by=operator_id
        )
        repo.add_audit(
            event="report.generated",
            actor="operator" if operator_id else "system",
            project_id=project.id,
            operator_id=operator_id,
            detail={"report_id": report.id, "file": name, "alerts": len(alerts)},
        )
    return report
