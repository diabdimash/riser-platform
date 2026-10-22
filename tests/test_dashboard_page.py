"""The dashboard: the piles of work that need a person, and the joints."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.deps import get_authenticator, get_drive, get_repository
from app.drive_sync import reconcile_project
from app.main import app
from app.web import session as sess
from app.web.pages import get_sessions
from app.worker.run import run_project

from fakes import FakeAuthenticator, FakeDrive, FakeSessions, InMemoryRepository
from fakes.photos import SHORT, ByWidth, photograph

BASE = "http://localhost:8000"


@pytest.fixture
def repo():
    return InMemoryRepository()


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def project(repo, drive):
    root = drive.add_folder("Rig A")
    p = repo.create_project("Rig A", "HMF", drive_folder_id=root)
    repo.add_member(p.id, "op-reviewer", "reviewer")
    photograph(drive, p)
    photograph(drive, p, short="J18", types=("BOX",))
    run_project(repo, drive, ByWidth(), p.id)
    return repo.get_project(p.id)


@pytest.fixture
def client(repo, drive, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_drive] = lambda: drive
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    app.dependency_overrides[get_sessions] = lambda: FakeSessions()
    client = TestClient(app, base_url=BASE, follow_redirects=False)
    client.cookies.set(sess.ACCESS_COOKIE, "op-reviewer")
    yield client
    app.dependency_overrides.clear()


def test_the_work_waiting_is_a_pile_with_its_action(client, project):
    text = client.get(f"/projects/{project.id}").text

    assert "Needs you" in text and "to review" in text
    assert "Start reviewing" in text and f"/joints/{SHORT}" in text
    # Only piles with something in them.
    assert "upload failed" not in text


def test_statuses_are_tabs_over_the_table(client, project):
    text = client.get(f"/projects/{project.id}").text

    assert 'class="status-tab is-active"' in text and "?status=sheets_ready" in text


def test_the_table_says_who_signed_and_when_it_changed(client, project):
    text = client.get(f"/projects/{project.id}/joints-table").text

    assert "Inspectors" in text and "Last change" in text
    assert "DA · DA" in text  # the fake inspector signs every photo
    assert "today " in text
    assert "Findings</th>" not in text


# ---------------------------------------------------------------------------
# A failed automatic pass
# ---------------------------------------------------------------------------


def test_a_healthy_project_says_when_drive_was_checked(client, project):
    text = client.get(f"/projects/{project.id}").text

    assert "Drive checked today " in text
    assert "could not check Drive" not in text


def test_a_failed_pass_is_said_at_the_top_of_the_dashboard(client, project, repo, drive):
    """The error was stored and shown nowhere: the page looked current while
    nothing new came in from Drive."""
    drive.remove_file(project.drive_folder_id)
    reconcile_project(repo, drive, project.id)

    text = client.get(f"/projects/{project.id}").text

    assert "Drive check failed today " in text
    assert "The automatic pass could not check Drive" in text
    assert "moved out of the shared drive" in text
    assert "Last successful check: today " in text
    # Re-pointing the project is for project admins; a reviewer cannot.
    assert "Point the project at a new folder" not in text


def test_a_project_admin_is_pointed_at_settings(client, project, repo, drive):
    repo.add_member(project.id, "op-admin", "admin")
    client.cookies.set(sess.ACCESS_COOKIE, "op-admin")
    drive.trash_file(project.drive_folder_id)
    reconcile_project(repo, drive, project.id)

    text = client.get(f"/projects/{project.id}").text

    assert "in the trash" in text
    assert f'href="/projects/{project.id}/settings#drive-folder"' in text


def test_any_other_failure_is_shown_as_it_came(client, project, repo):
    repo.add_member(project.id, "op-admin", "admin")
    client.cookies.set(sess.ACCESS_COOKIE, "op-admin")
    repo.set_project_sync(project.id, None, error="Drive answered 500: backend error")

    text = client.get(f"/projects/{project.id}").text

    assert "Drive answered 500: backend error" in text
    # Not a folder problem, so a new folder is not the answer.
    assert "Point the project at a new folder" not in text


def test_the_banner_goes_once_a_pass_works_again(client, project, repo, drive):
    drive.trash_file(project.drive_folder_id)
    reconcile_project(repo, drive, project.id)
    drive.trash_file(project.drive_folder_id, trashed=False)
    reconcile_project(repo, drive, project.id)

    text = client.get(f"/projects/{project.id}").text

    assert "could not check Drive" not in text
    assert "Drive checked today " in text


def test_a_completed_project_shows_no_old_error(client, project, repo):
    repo.set_project_sync(project.id, None, error="Drive answered 500: backend error")
    repo.set_project_completed(project.id, datetime.now(UTC))

    text = client.get(f"/projects/{project.id}").text

    assert "could not check Drive" not in text
