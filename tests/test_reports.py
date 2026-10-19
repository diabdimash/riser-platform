"""Reports: alerts, the daily workbook, and when it is filed."""

import io
from datetime import UTC, datetime

import openpyxl
import pytest

from app import projects
from app.access import NotAMember, NotPermitted
from app.reports import content, daily
from app.worker.run import run_project

from fakes import FakeDrive, InMemoryRepository
from fakes.config_file import config_file
from fakes.photos import SHORT, ByWidth, photograph, reading


@pytest.fixture
def repo():
    return InMemoryRepository()


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def project(repo, drive):
    """One joint read, its BOX photo marked condition 5; the config file beside it."""
    root = drive.add_folder("Rig A")
    p = repo.create_project("Rig A", "HMF", drive_folder_id=root)
    for who, role in (("op-viewer", "viewer"), ("op-editor", "editor")):
        repo.add_member(p.id, who, role)
    drive.add_file("rig_a_config.xlsx", root, content=config_file({SHORT: "SER-17"}, model="HMF"))
    photograph(drive, p)
    run_project(repo, drive, ByWidth({"BOX": reading("BOX", condition=5)}), p.id)
    return repo.get_project(p.id)


def _at(hour_utc, day=19):
    return datetime(2026, 10, day, hour_utc, 30, tzinfo=UTC)


# ---------------------------------------------------------------------------
# What a report says
# ---------------------------------------------------------------------------


def test_alerts_are_condition_4_and_5_worst_first_with_their_photo(repo, project):
    alerts = content.alerts(repo, project.id, "op-viewer")

    assert alerts and {a["condition"] for a in alerts} == {5}
    assert all(a["joint"] == SHORT and a["photo_type"] == "BOX" for a in alerts)
    assert alerts[0]["photo"] == "box.png" and alerts[0]["component"]


def test_a_stranger_sees_no_alerts(repo, project):
    with pytest.raises(NotAMember):
        content.alerts(repo, project.id, "op-stranger")


def test_the_config_file_header_heads_the_report():
    config = projects.read_config_file(config_file({"J1": "S1"}))
    assert config.header == {
        "project_code": "033-26-COR",
        "client": "Transocean",
        "rig": "Corcovado",
        "inspectors": "D. Abdimash, J. Smith",
    }


def test_the_workbook_has_the_desktop_apps_two_sheets(repo, drive, project):
    report = daily.file_report(repo, drive, project, _at(23), None)
    wb = openpyxl.load_workbook(io.BytesIO(drive.download(report.drive_file_id)))

    assert wb.sheetnames == ["Summary", "Joints"]
    summary = [
        [c for c in row if c is not None] for row in wb["Summary"].iter_rows(values_only=True)
    ]
    flat = [v for row in summary for v in row]
    assert "Daily Inspection Report" in flat and "Transocean" in flat and "Corcovado" in flat
    assert ["Condition 5 (replace)", len(content.alerts(repo, project.id, "op-viewer"))] in summary
    joints = list(wb["Joints"].iter_rows(min_row=5, values_only=True))
    row = joints[0]
    assert row[0] == SHORT and row[1] == "SER-17" and row[3].startswith("Complete")
    assert row[6] == 5  # worst condition


# ---------------------------------------------------------------------------
# When it is filed
# ---------------------------------------------------------------------------


def test_the_evening_report_is_filed_once_at_18_project_time(repo, drive, project):
    # Etc/GMT+5 is UTC-5: 22:30 UTC is 17:30 there, 23:30 UTC is 18:30.
    assert daily.file_if_due(repo, drive, project, _at(22)) is None

    report = daily.file_if_due(repo, drive, project, _at(23))

    assert report is not None and report.generated_by is None
    assert str(report.report_date) == "2026-10-19" and report.file_name.startswith(
        "daily_2026-10-19"
    )
    folder = drive.find_folder(project.drive_folder_id, daily.REPORTS_FOLDER)
    assert [f.name for f in drive.list_children(folder)] == [report.file_name]
    assert daily.file_if_due(repo, drive, project, _at(23)) is None  # once a day
    assert daily.file_if_due(repo, drive, project, _at(23, day=20)) is not None  # and the next


def test_the_project_time_zone_decides_the_day(repo, drive, project):
    repo.set_project_timezone(project.id, "UTC")
    utc_project = repo.get_project(project.id)

    assert daily.file_if_due(repo, drive, utc_project, _at(18)) is not None


def test_a_report_asked_for_during_the_day_does_not_replace_the_evenings(repo, drive, project):
    daily.file_report(repo, drive, project, _at(15).astimezone(UTC), "op-editor")
    assert daily.file_if_due(repo, drive, project, _at(23)) is not None


def test_generating_now_needs_an_editor(repo, drive, project):
    report = daily.generate_now(repo, drive, project.id, "op-editor")
    assert report.generated_by == "op-editor"
    assert [e for e in repo.audit if e["event"] == "report.generated"]
    with pytest.raises(NotPermitted):
        daily.generate_now(repo, drive, project.id, "op-viewer")


def test_a_bad_time_zone_is_refused(repo, project):
    repo.add_member(project.id, "op-admin", "admin")
    with pytest.raises(ValueError, match="not a time zone"):
        projects.set_timezone(repo, project.id, "Mars/Olympus", "op-admin")
    projects.set_timezone(repo, project.id, "America/Chicago", "op-admin")
    assert repo.get_project(project.id).report_timezone == "America/Chicago"
