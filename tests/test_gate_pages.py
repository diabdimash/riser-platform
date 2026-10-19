"""The gate on the pages: Approve, Upload now, Force upload, the uploads screen.

The rules are app.merit's and are tested in test_merit.py; these check that
the pages offer the right action to the right role, send what was shown,
and say plainly what happened — including that nothing can be uploaded
where Merit is not set up.
"""

import pytest
from fastapi.testclient import TestClient

from app.deps import get_authenticator, get_drive, get_merit, get_repository
from app.inspection.joint import JointRecord
from app.inspection.sheets import generate_sheets
from app.main import app
from app.web import session as sess
from app.web.pages import get_sessions
from app.worker.run import run_project
from lib.merit.client import MeritAPIError

from fakes import FakeAuthenticator, FakeDrive, FakeMerit, FakeSessions, InMemoryRepository
from fakes.photos import SHORT, ByWidth, photograph

BASE = "http://localhost:8000"
SAME_SITE = {"Origin": BASE}
SERIAL = "112991355-0151111"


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


def _client(repo, drive, merit_client):
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_drive] = lambda: drive
    app.dependency_overrides[get_merit] = lambda: merit_client
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    app.dependency_overrides[get_sessions] = lambda: FakeSessions()
    return TestClient(app, base_url=BASE, follow_redirects=False)


@pytest.fixture
def client(repo, drive, merit, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    yield _client(repo, drive, merit)
    app.dependency_overrides.clear()


@pytest.fixture
def without_merit(repo, drive, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    yield _client(repo, drive, None)
    app.dependency_overrides.clear()


def _as(client, who):
    client.cookies.set(sess.ACCESS_COOKIE, f"op-{who}")
    return client


def _url(project, rest=""):
    return f"/projects/{project.id}/joints/{SHORT}{rest}"


def _shown_hashes(repo, project):
    """The hidden fields the page sends: the sheets as the reviewer saw them."""
    sheets = JointRecord(repo, repo.find_joint(project.id, SHORT)).sheets
    return {f"hash_{t}": s.content_hash for t, s in sheets.items()}


def _approve(client, repo, project):
    return _as(client, "reviewer").post(
        _url(project, "/approve"), data=_shown_hashes(repo, project), headers=SAME_SITE
    )


# ---------------------------------------------------------------------------
# Approve
# ---------------------------------------------------------------------------


def test_a_reviewer_is_offered_approval_and_an_editor_is_not(client, project):
    assert ">Approve sheets<" in _as(client, "reviewer").get(_url(project)).text
    text = _as(client, "editor").get(_url(project)).text
    assert ">Approve sheets<" not in text and "A reviewer approves" in text


def test_approving_records_the_sheets_the_page_showed(client, repo, project):
    r = _approve(client, repo, project)

    assert "Approved" in r.headers["location"]
    assert JointRecord(repo, repo.find_joint(project.id, SHORT)).approved
    assert "Upload now" in _as(client, "reviewer").get(_url(project)).text


def test_sheets_rebuilt_since_the_page_was_opened_are_not_approved(client, repo, drive, project):
    shown = _shown_hashes(repo, project)
    generate_sheets(repo, project.id, SHORT, drive=drive)  # new sheets, new hashes

    r = _as(client, "reviewer").post(_url(project, "/approve"), data=shown, headers=SAME_SITE)

    assert "changed+since+it+was+reviewed" in r.headers["location"]
    assert not JointRecord(repo, repo.find_joint(project.id, SHORT)).approved


def test_sheets_built_from_earlier_findings_cannot_be_approved(client, repo, drive, project):
    joint = repo.find_joint(project.id, SHORT)
    current = JointRecord(repo, joint).latest["BOX"]
    # Saved through the API's path with no drive, so the sheets are not rebuilt.
    repo.add_extraction(
        photo_id=current.photo_id,
        source="operator",
        findings={**current.findings, "findings": []},
        photo_type="BOX",
        operator_id="op-editor",
    )

    page = _as(client, "reviewer").get(_url(project)).text
    assert ">Approve sheets<" not in page and "then approve" in page
    r = _approve(client, repo, project)
    assert "Rebuild+them" in r.headers["location"]


def test_approving_with_warnings_asks_first_and_is_allowed(client, repo, drive, project):
    box = JointRecord(repo, repo.find_joint(project.id, SHORT)).latest["BOX"]
    repo.add_extraction(
        photo_id=box.photo_id,
        source="operator",
        findings={**box.findings, "warnings": ["unknown inspector"]},
        photo_type="BOX",
        operator_id="op-editor",
    )
    generate_sheets(repo, project.id, SHORT, drive=drive)

    page = _as(client, "reviewer").get(_url(project)).text
    assert "Approve with 1 warning" in page and "still has 1 warning" in page
    assert "Approved" in _approve(client, repo, project).headers["location"]


def test_approval_needs_a_page_of_ours(client, repo, project):
    r = _as(client, "reviewer").post(
        _url(project, "/approve"),
        data=_shown_hashes(repo, project),
        headers={"Origin": "https://elsewhere.example"},
    )
    assert r.status_code == 403
    assert not JointRecord(repo, repo.find_joint(project.id, SHORT)).approved


def test_an_editor_cannot_approve(client, repo, project):
    r = _as(client, "editor").post(
        _url(project, "/approve"), data=_shown_hashes(repo, project), headers=SAME_SITE
    )
    assert r.status_code == 403


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------


def test_upload_now_sends_the_joint_and_says_where_it_went(client, repo, project, merit):
    _approve(client, repo, project)

    r = _as(client, "reviewer").post(_url(project, "/upload"), headers=SAME_SITE)

    assert "uploaded+to+Merit+as+inspection+insp-1" in r.headers["location"]
    assert len(merit.saved) == 1
    page = _as(client, "viewer").get(_url(project)).text
    assert "In Merit" in page and "insp-1" in page


def test_a_failed_upload_names_what_it_left_and_offers_force(client, repo, project, merit):
    _approve(client, repo, project)
    merit.fail_save = MeritAPIError("HTTP 500", status_code=500)

    r = _as(client, "reviewer").post(_url(project, "/upload"), headers=SAME_SITE)

    assert "insp-1+was+created" in r.headers["location"]
    page = _as(client, "reviewer").get(_url(project)).text
    assert "The last upload failed" in page and ">Force upload<" in page

    merit.fail_save = None
    r = _as(client, "reviewer").post(
        _url(project, "/upload"), data={"force": "true"}, headers=SAME_SITE
    )
    assert "inspection+insp-2" in r.headers["location"]


def test_without_merit_set_up_nothing_is_offered_or_sent(without_merit, repo, project):
    _approve(without_merit, repo, project)

    page = _as(without_merit, "reviewer").get(_url(project)).text
    assert "Upload now" not in page and "not set up on this server" in page

    r = _as(without_merit, "reviewer").post(_url(project, "/upload"), headers=SAME_SITE)
    assert "not+set+up+on+this+server" in r.headers["location"]


def test_a_joint_without_a_serial_says_why_it_cannot_go(client, repo, project):
    joint = repo.find_joint(project.id, SHORT)
    repo.joints[joint.id] = type(joint)(**{**joint.__dict__, "serial_number": None})
    _approve(client, repo, project)

    page = _as(client, "reviewer").get(_url(project)).text
    assert "Cannot upload yet" in page and "no serial number" in page
    assert "Upload now" not in page


def test_an_editor_cannot_upload(client, repo, project, merit):
    _approve(client, repo, project)
    r = _as(client, "editor").post(_url(project, "/upload"), headers=SAME_SITE)
    assert r.status_code == 403 and merit.created == []


# ---------------------------------------------------------------------------
# The uploads screen
# ---------------------------------------------------------------------------


def test_the_uploads_screen_groups_joints_by_what_they_need(client, repo, project, merit):
    screen = f"/projects/{project.id}/uploads"
    assert "No approved joints are waiting" in _as(client, "viewer").get(screen).text

    _approve(client, repo, project)
    text = _as(client, "reviewer").get(screen).text
    assert 'Approved, waiting <span class="count">1' in text and "Upload now" in text

    merit.fail_save = MeritAPIError("HTTP 500", status_code=500)
    r = _as(client, "reviewer").post(
        _url(project, "/upload"), data={"to": "uploads"}, headers=SAME_SITE
    )
    assert r.headers["location"].startswith(screen)
    text = _as(client, "reviewer").get(screen).text
    assert 'Needs a decision <span class="count">1' in text and "insp-1" in text

    merit.fail_save = None
    _as(client, "reviewer").post(
        _url(project, "/upload"), data={"to": "uploads", "force": "true"}, headers=SAME_SITE
    )
    text = _as(client, "viewer").get(screen).text
    assert 'In Merit <span class="count">1' in text and "insp-2" in text
    assert "Upload now" not in text  # a viewer is never offered it


def test_a_stranger_cannot_see_the_uploads_screen(client, project):
    assert _as(client, "stranger").get(f"/projects/{project.id}/uploads").status_code == 404
