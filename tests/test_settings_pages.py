"""Settings and New project on the pages. The rules are tested in
test_projects.py; these check the pages offer them to the right people and
that the dictionary import shows its changes before saving any."""

import pytest
from fastapi.testclient import TestClient

from app.deps import get_authenticator, get_drive, get_extractor, get_repository
from app.main import app
from app.web import session as sess
from app.web.pages import get_sessions

from fakes import FakeAuthenticator, FakeDrive, FakeSessions, InMemoryRepository
from fakes.config_file import config_file

BASE = "http://localhost:8000"
SAME_SITE = {"Origin": BASE}


@pytest.fixture
def repo():
    r = InMemoryRepository()
    r.operators.update({"op-admin@example.com": "op-admin", "op-ed@example.com": "op-ed"})
    r.add_system_admin("op-boss")
    return r


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def project(repo):
    p = repo.create_project("Rig A", "FTH", drive_folder_id="root-a")
    repo.add_member(p.id, "op-admin", "admin")
    repo.add_member(p.id, "op-ed", "editor")
    repo.get_or_create_joint(p.id, "PAR-33")
    return p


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


def _settings(project, rest=""):
    return f"/projects/{project.id}/settings{rest}"


def test_settings_are_for_project_admins(client, project):
    assert _as(client, "op-admin").get(_settings(project)).status_code == 200
    assert _as(client, "op-ed").get(_settings(project)).status_code == 403
    assert _as(client, "op-stranger").get(_settings(project)).status_code == 404
    dashboard = f"/projects/{project.id}"
    assert "/settings" in _as(client, "op-admin").get(dashboard).text
    assert "/settings" not in _as(client, "op-ed").get(dashboard).text


def test_saving_settings(client, repo, project):
    r = _as(client, "op-admin").post(
        _settings(project),
        data={"autonomy": "autonomous", "merit_site_id": " site-7 "},
        headers=SAME_SITE,
    )

    assert "Settings+saved" in r.headers["location"]
    saved = repo.get_project(project.id)
    assert (saved.autonomy, saved.merit_site_id) == ("autonomous", "site-7")


def _with_config_file(repo, drive, project, serials=None, site="site-from-file"):
    """Move the project onto a Drive folder holding its config file."""
    root = drive.add_folder("Rig A")
    drive.add_folder("PAR-33", root)
    drive.add_file(
        "rig_a_config.xlsx", root, content=config_file(serials or {"PAR-33": "2009-263"}, site=site)
    )
    repo.projects[project.id] = type(project)(**{**project.__dict__, "drive_folder_id": root})
    return root


def test_settings_read_the_config_file_as_they_open(client, repo, drive, project):
    _with_config_file(repo, drive, project)

    text = _as(client, "op-admin").get(_settings(project)).text

    assert "rig_a_config.xlsx" in text and "Just updated from the file" in text
    assert repo.find_joint(project.id, "PAR-33").serial_number == "2009-263"


def test_settings_say_when_there_is_no_config_file(client, drive, project, repo):
    root = drive.add_folder("Rig A")
    drive.add_folder("PAR-33", root)
    repo.projects[project.id] = type(project)(**{**project.__dict__, "drive_folder_id": root})

    assert "No config file found" in _as(client, "op-admin").get(_settings(project)).text


def test_reading_again_on_request(client, repo, drive, project):
    _with_config_file(repo, drive, project)

    r = _as(client, "op-admin").post(_settings(project, "/config"), headers=SAME_SITE)

    assert "rig_a_config.xlsx+read" in r.headers["location"]


def test_a_different_merit_site_waits_for_an_admin(client, repo, drive, project):
    _with_config_file(repo, drive, project)
    repo.set_project_merit_site(project.id, "site-in-use")

    text = _as(client, "op-admin").get(_settings(project)).text
    assert "Use the file&#39;s site" in text or "Use the file's site" in text
    assert repo.get_project(project.id).merit_site_id == "site-in-use"

    _as(client, "op-admin").post(_settings(project, "/config/site"), headers=SAME_SITE)
    assert repo.get_project(project.id).merit_site_id == "site-from-file"


def test_opening_the_dashboard_checks_the_config_file(client, repo, drive, project):
    _with_config_file(repo, drive, project)

    r = _as(client, "op-ed").post(
        f"/projects/{project.id}/config-check", headers={**SAME_SITE, "X-Requested-With": "fetch"}
    )

    assert "Serial numbers updated from rig_a_config.xlsx" in r.text and "PAR-33" in r.text
    assert repo.find_joint(project.id, "PAR-33").serial_number == "2009-263"
    again = _as(client, "op-ed").post(f"/projects/{project.id}/config-check", headers=SAME_SITE)
    assert again.text.strip() == ""  # nothing new: nothing said


def test_members_are_added_changed_and_removed(client, repo, project):
    repo.operators["new@example.com"] = "op-new"
    admin = _as(client, "op-admin")

    admin.post(
        _settings(project, "/members"),
        data={"email": "new@example.com", "role": "viewer"},
        headers=SAME_SITE,
    )
    assert repo.member_role(project.id, "op-new") == "viewer"
    admin.post(
        _settings(project, "/members"),
        data={"email": "new@example.com", "role": "reviewer"},
        headers=SAME_SITE,
    )
    assert repo.member_role(project.id, "op-new") == "reviewer"
    admin.post(
        _settings(project, "/members/remove"), data={"member_id": "op-new"}, headers=SAME_SITE
    )
    assert repo.member_role(project.id, "op-new") is None


def test_the_last_admin_is_told_why_they_cannot_leave(client, repo, project):
    r = _as(client, "op-admin").post(
        _settings(project, "/members/remove"), data={"member_id": "op-admin"}, headers=SAME_SITE
    )
    assert "at+least+one+project+admin" in r.headers["location"]
    assert repo.member_role(project.id, "op-admin") == "admin"


def test_settings_changes_must_come_from_our_pages(client, repo, project):
    r = _as(client, "op-admin").post(
        _settings(project),
        data={"autonomy": "autonomous"},
        headers={"Origin": "https://elsewhere.example"},
    )
    assert r.status_code == 403 and repo.get_project(project.id).autonomy == "assisted"


# ---------------------------------------------------------------------------
# New project
# ---------------------------------------------------------------------------


def test_new_project_is_for_system_admins_and_not_read_as_a_project_id(client):
    assert _as(client, "op-boss").get("/projects/new").status_code == 200
    assert _as(client, "op-admin").get("/projects/new").status_code == 403
    assert ">New project<" in _as(client, "op-boss").get("/projects").text
    assert ">New project<" not in _as(client, "op-admin").get("/projects").text


def test_creating_a_project_goes_on_to_its_settings(client, repo, drive):
    root = drive.add_folder("Rig B")
    drive.add_folder("PAR-1", root)

    r = _as(client, "op-boss").post(
        "/projects/new",
        data={"name": "Rig B", "riser_model": "FTH", "folder": root, "autonomy": "assisted"},
        headers=SAME_SITE,
    )

    [project] = [p for p in repo.projects.values() if p.name == "Rig B"]
    assert r.headers["location"].startswith(f"/projects/{project.id}/settings")
    assert repo.member_role(project.id, "op-boss") == "admin"


def test_a_refused_project_keeps_what_was_typed(client, drive):
    empty = drive.add_folder("Not shared")
    r = _as(client, "op-boss").post(
        "/projects/new",
        data={"name": "Rig C", "riser_model": "FTH", "folder": empty},
        headers=SAME_SITE,
    )
    assert r.status_code == 422
    assert "Nothing is visible" in r.text and 'value="Rig C"' in r.text


def test_completed_projects_have_their_own_tab_and_process_nothing(client, repo, project):
    admin = _as(client, "op-admin")
    admin.post(_settings(project, "/complete"), headers=SAME_SITE)

    active = admin.get("/projects").text
    completed = admin.get("/projects?show=completed").text
    assert (
        "Rig A" not in active.split("<tbody>")[-1] if "<tbody>" in active else "Rig A" not in active
    )
    assert "Rig A" in completed and "completed" in completed

    dashboard = admin.get(f"/projects/{project.id}").text
    assert "This project was completed" in dashboard and ">Process now<" not in dashboard
    app.dependency_overrides[get_extractor] = lambda: object()  # never asked: refused first
    r = admin.post(f"/projects/{project.id}/process", headers=SAME_SITE)
    assert "is%20completed" in r.headers["location"]

    admin.post(_settings(project, "/reopen"), headers=SAME_SITE)
    assert repo.get_project(project.id).completed_at is None
