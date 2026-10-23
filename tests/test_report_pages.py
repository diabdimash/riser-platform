"""The Reports page: who sees what, filing and downloads, today, the fortnight."""

import pytest
from fastapi.testclient import TestClient

from app.deps import get_authenticator, get_drive, get_repository
from app.main import app
from app.web import session as sess
from app.web.pages import get_sessions
from app.web.reports import _today_lines, describe
from app.worker.run import run_project

from fakes import FakeAuthenticator, FakeDrive, FakeSessions, InMemoryRepository
from fakes.photos import ByWidth, photograph, reading

BASE = "http://localhost:8000"
SAME_SITE = {"Origin": BASE}


@pytest.fixture
def repo():
    r = InMemoryRepository()
    r.operators.update({"ed@example.com": "op-editor"})
    return r


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def project(repo, drive):
    root = drive.add_folder("Rig A")
    p = repo.create_project("Rig A", "HMF", drive_folder_id=root)
    for who, role in (("op-viewer", "viewer"), ("op-editor", "editor"), ("op-admin", "admin")):
        repo.add_member(p.id, who, role)
    photograph(drive, p)
    run_project(repo, drive, ByWidth({"BOX": reading("BOX", condition=5)}), p.id)
    return repo.get_project(p.id)


@pytest.fixture
def client(repo, drive, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_drive] = lambda: drive
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    app.dependency_overrides[get_sessions] = lambda: FakeSessions()
    yield TestClient(app, base_url=BASE, follow_redirects=False)
    app.dependency_overrides.clear()


def _as(client, who):
    client.cookies.set(sess.ACCESS_COOKIE, who)
    return client


def _reports(project, rest=""):
    return f"/projects/{project.id}/reports{rest}"


def test_a_viewer_sees_alerts_and_activity_but_cannot_generate(client, project):
    text = _as(client, "op-viewer").get(_reports(project)).text

    assert "Condition 4 and 5" in text and 'class="cond cond-5"' in text
    # Today, one line per joint and kind of thing: four photos read is one line.
    assert "Read 4 photos" in text and "Built sheets" in text
    assert "File in Drive now" not in text
    assert (
        _as(client, "op-viewer").post(_reports(project, "/generate"), headers=SAME_SITE).status_code
        == 403
    )


def test_generate_now_files_a_report_that_can_be_downloaded(client, repo, project):
    r = _as(client, "op-editor").post(_reports(project, "/generate"), headers=SAME_SITE)
    assert "filed+in+the+project" in r.headers["location"]

    [report] = repo.daily_reports(project.id)
    page = _as(client, "op-viewer").get(_reports(project)).text
    shown = f"{report.report_date:%a} {report.report_date.day} {report.report_date:%b}"
    assert shown in page and "ed@example.com" in page and "7 alerts" in page

    download = _as(client, "op-viewer").get(_reports(project, f"/{report.id}/download"))
    assert download.status_code == 200 and download.content[:2] == b"PK"  # an xlsx


def test_a_report_of_another_project_is_not_found(client, project):
    assert _as(client, "op-viewer").get(_reports(project, "/report-x/download")).status_code == 404
    assert _as(client, "op-stranger").get(_reports(project)).status_code == 404


def test_the_time_zone_is_a_project_setting(client, repo, project):
    r = _as(client, "op-admin").post(
        f"/projects/{project.id}/settings",
        data={"autonomy": "assisted", "report_timezone": "America/Chicago"},
        headers=SAME_SITE,
    )
    assert "Settings+saved" in r.headers["location"]
    assert repo.get_project(project.id).report_timezone == "America/Chicago"


def test_every_kind_of_event_reads_as_a_sentence():
    assert describe({"event": "merit.uploaded", "detail": {"inspection_id": "I-9"}}) == (
        "Uploaded to Merit as inspection I-9"
    )
    assert describe(
        {"event": "findings.edited", "detail": {"moved_from": "PIN", "photo_type": "BOX"}}
    ) == ("Changed a photo from PIN to BOX")
    assert describe({"event": "something.new", "detail": {}}) == "something.new"


def test_todays_report_downloads_without_being_filed(client, repo, project):
    r = _as(client, "op-viewer").get(_reports(project, "/today.xlsx"))

    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert "daily_" in r.headers["content-disposition"]
    assert repo.daily_reports(project.id) == []


def test_the_page_has_the_days_figures_and_the_fortnight_not_the_joints(client, project):
    text = _as(client, "op-viewer").get(_reports(project)).text

    assert "In the dictionary" in text and "Condition 5" in text
    assert "where each one has got to" in text
    assert "The last 14 days" in text and "joints to Merit a day" in text
    # The joints table is the dashboard's.
    assert 'class="joints"' not in text


def test_photos_that_arrive_one_entry_each_are_counted_in_one_line():
    """Each photo has its own entry; the day says how many."""
    entries = [
        {
            "id": n,
            "joint_id": "j1",
            "event": "photo.arrived",
            "actor": "system",
            "detail": {},
            "occurred_at": n,
        }
        for n in range(4)
    ]

    [line] = _today_lines(entries, {}, {})

    assert line["what"] == "Drive: 4 new photos"
