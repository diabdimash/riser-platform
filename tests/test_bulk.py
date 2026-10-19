"""The dashboard's bulk actions: read, rebuild, approve and upload the ticked joints.

Each acts only on the joints ticked, asks the role its single-joint version
asks, and says what it skipped and why rather than failing the whole batch.
"""

from urllib.parse import unquote_plus

import pytest
from fastapi.testclient import TestClient

from app import merit as gate
from app.access import NotPermitted
from app.deps import get_authenticator, get_drive, get_extractor, get_merit, get_repository
from app.inspection.joint import JointRecord
from app.main import app
from app.web import session as sess
from app.web.pages import get_sessions
from app.worker import processing
from app.worker.run import run_joints, run_project

from fakes import FakeAuthenticator, FakeDrive, FakeMerit, FakeSessions, InMemoryRepository
from fakes.photos import SHORT, ByWidth, photograph

BASE = "http://localhost:8000"
SAME_SITE = {"Origin": BASE}
SERIAL = "112991355-0151111"
OTHER = "J18"


@pytest.fixture
def repo():
    return InMemoryRepository()


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def merit():
    return FakeMerit(risers={SERIAL: "riser-17"})


@pytest.fixture
def project(repo, drive):
    root = drive.add_folder("Rig A")
    p = repo.create_project("Rig A", "HMF", drive_folder_id=root, merit_site_id="site-1")
    for role in ("viewer", "editor", "reviewer"):
        repo.add_member(p.id, f"op-{role}", role)
    repo.set_joint_serial(repo.get_or_create_joint(p.id, SHORT).id, SERIAL)
    photograph(drive, p)
    run_project(repo, drive, ByWidth(), p.id)
    return repo.get_project(p.id)


def _record(repo, project, short=SHORT):
    return JointRecord(repo, repo.find_joint(project.id, short))


def _client(repo, drive, merit_client):
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_drive] = lambda: drive
    app.dependency_overrides[get_merit] = lambda: merit_client
    app.dependency_overrides[get_extractor] = lambda: ByWidth()
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    app.dependency_overrides[get_sessions] = lambda: FakeSessions()
    return TestClient(app, base_url=BASE, follow_redirects=False)


@pytest.fixture
def client(repo, drive, merit, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    processing.reset()
    # Run in the request, so the test sees the result.
    original = processing.start
    monkeypatch.setattr(
        processing, "start", lambda *a, **kw: original(*a, **{**kw, "background": False})
    )
    yield _client(repo, drive, merit)
    app.dependency_overrides.clear()
    processing.reset()


def _as(client, who):
    client.cookies.set(sess.ACCESS_COOKIE, f"op-{who}")
    return client


def _bulk(client, project, action, joints, who="reviewer"):
    r = _as(client, who).post(
        f"/projects/{project.id}/bulk/{action}", data={"joints": joints}, headers=SAME_SITE
    )
    return r, unquote_plus(r.headers.get("location", ""))


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------


def test_approving_many_approves_the_ready_and_names_the_rest(repo, drive, project):
    photograph(drive, project, short=OTHER, types=("BOX", "PIN"))
    run_project(repo, drive, ByWidth(), project.id)

    result = gate.approve_joints(repo, project.id, [SHORT, OTHER, "J99"], "op-reviewer")

    assert result["approved"] == [SHORT]
    skipped = dict(result["skipped"])
    assert set(skipped) == {OTHER, "J99"}
    assert _record(repo, project).approved and not _record(repo, project, OTHER).approved


def test_an_editor_cannot_approve_many(repo, project):
    with pytest.raises(NotPermitted):
        gate.approve_joints(repo, project.id, [SHORT], "op-editor")


def test_uploading_many_sends_only_the_approved(repo, drive, merit, project):
    photograph(drive, project, short=OTHER)
    run_project(repo, drive, ByWidth(), project.id)
    gate.approve_joints(repo, project.id, [SHORT], "op-reviewer")

    result = gate.upload_joints(repo, drive, merit, project.id, [SHORT, OTHER], "op-reviewer")

    assert [s for s, _ in result["uploaded"]] == [SHORT]
    assert [s for s, _ in result["skipped"]] == [OTHER]
    assert not result["failed"]


def test_reading_many_reads_only_the_ticked(repo, drive, project):
    photograph(drive, project, short=OTHER)
    photograph(drive, project, short="J19")

    run = run_joints(repo, drive, ByWidth(), project.id, [OTHER], "op-editor")

    assert run.extracted == 4 and run.generated == 1
    assert _record(repo, project, OTHER).sheets
    assert repo.find_joint(project.id, "J19") is None or not _record(repo, project, "J19").sheets


def test_rebuilding_reads_nothing_and_builds_the_sheets_again(repo, drive, project):
    photograph(drive, project, short=OTHER)
    before = _record(repo, project).sheets

    run = run_joints(repo, drive, None, project.id, [SHORT, OTHER], "op-editor", read=False)

    assert run.extracted == 0 and run.generated == 1
    assert _record(repo, project).sheets.keys() == before.keys()


# ---------------------------------------------------------------------------
# Over the dashboard
# ---------------------------------------------------------------------------


def test_the_dashboard_offers_ticks_to_editors_and_not_to_viewers(client, project):
    editor = _as(client, "editor").get(f"/projects/{project.id}").text
    assert "data-bulk-item" in editor and "/bulk/rebuild" in editor
    assert "/bulk/approve" not in editor
    viewer = _as(client, "viewer").get(f"/projects/{project.id}").text
    assert "data-bulk-item" not in viewer and "data-bulk-bar" not in viewer


def test_a_reviewer_sees_upload_only_where_merit_is_set_up(client, repo, drive, project):
    assert "/bulk/upload" in _as(client, "reviewer").get(f"/projects/{project.id}").text
    app.dependency_overrides[get_merit] = lambda: None
    assert "/bulk/upload" not in _as(client, "reviewer").get(f"/projects/{project.id}").text


def test_bulk_approve_over_the_page(client, repo, project):
    r, where = _bulk(client, project, "approve", [SHORT, "J99"])

    assert r.status_code == 303 and "Approved 1 joint(s)" in where and "J99" in where
    assert _record(repo, project).approved


def test_bulk_upload_over_the_page(client, repo, merit, project):
    _bulk(client, project, "approve", [SHORT])
    r, where = _bulk(client, project, "upload", [SHORT])

    assert "Uploaded 1 joint(s) to Merit" in where
    assert _record(repo, project).uploads


def test_bulk_read_and_rebuild_run_as_the_dashboard_shows(client, repo, drive, project):
    photograph(drive, project, short=OTHER)

    r, where = _bulk(client, project, "read", [OTHER], who="editor")

    assert "Reading new photos of 1 joint: started" in where
    run = processing.status(project.id)
    assert run["label"] == "Reading new photos of 1 joint" and run["summary"]["extracted"] == 4
    asked = [e for e in repo.audit if e["event"] == "project.processing_requested"]
    assert asked[-1]["detail"]["joints"] == [OTHER]

    r, where = _bulk(client, project, "rebuild", [SHORT, OTHER], who="editor")
    assert "Rebuilding the sheets of 2 joints: started" in where


def test_each_action_asks_its_own_role(client, project):
    assert _bulk(client, project, "approve", [SHORT], who="editor")[0].status_code == 403
    assert _bulk(client, project, "upload", [SHORT], who="editor")[0].status_code == 403
    assert _bulk(client, project, "rebuild", [SHORT], who="viewer")[0].status_code == 403
    assert _bulk(client, project, "read", [SHORT], who="viewer")[0].status_code == 403


def test_nothing_ticked_does_nothing(client, repo, project):
    r, where = _bulk(client, project, "approve", [])
    assert "Tick the joints" in where and not _record(repo, project).approved


def test_a_completed_project_reads_nothing(client, repo, drive, project):
    repo.set_project_completed(project.id, repo_now())
    photograph(drive, project, short=OTHER)

    r, where = _bulk(client, project, "read", [OTHER], who="editor")

    assert "is completed" in where and processing.status(project.id) is None


def test_a_bulk_action_from_another_site_is_refused(client, project):
    r = _as(client, "reviewer").post(
        f"/projects/{project.id}/bulk/approve",
        data={"joints": [SHORT]},
        headers={"Origin": "https://evil.example"},
    )
    assert r.status_code == 403


def repo_now():
    from datetime import UTC, datetime

    return datetime.now(UTC)
