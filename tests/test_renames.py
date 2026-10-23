"""A joint folder renamed in Drive: what follows the number, and what waits.

A joint's number is its folder's name. A rename keeps everything that came
from the photos — they are the same photos — and moves everything that came
from the number to the new one: the serial, which the config file gives by
number, and the sheets, which print it. A joint already in Merit, or a number
another joint has, is left for a person.
"""

import pytest
from fastapi.testclient import TestClient

from app.deps import get_authenticator, get_drive, get_repository
from app.drive_sync import reconcile_project
from app.inspection.joint import JointRecord
from app.inspection.sheets import SHEETS_SUBFOLDER, generate_sheets
from app.main import app
from app.repository import ProjectConfig
from app.web import session as sess
from app.web.pages import get_sessions
from app.worker.run import run_project

from fakes import FakeAuthenticator, FakeDrive, FakeSessions, InMemoryRepository
from fakes.photos import SHORT, ByWidth, photograph

NEW = "J1700"


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def repo():
    return InMemoryRepository()


@pytest.fixture
def project(repo, drive):
    """J17 read, its sheets built and filed, its serial from the config file."""
    p = repo.create_project("Rig A", "HMF", drive_folder_id=drive.add_folder("Rig A"))
    repo.add_member(p.id, "op-ana", "reviewer")
    photograph(drive, p)
    repo.save_project_config(ProjectConfig(p.id, serials={SHORT: "SER-17", NEW: "SER-1700"}))
    repo.set_joint_serial(repo.get_or_create_joint(p.id, SHORT).id, "SER-17")
    run_project(repo, drive, ByWidth(), p.id)
    return repo.get_project(p.id)


def _folder(drive, project, name):
    return drive.find_folder(project.drive_folder_id, name)


def _rename(drive, repo, project, to=NEW, frm=SHORT):
    drive.rename_file(_folder(drive, project, frm), to)
    return reconcile_project(repo, drive, project.id)


def _sheet_files(drive, project):
    out = _folder(drive, project, SHEETS_SUBFOLDER)
    return sorted(f.name for f in drive.list_children(out))


def test_the_serial_follows_the_new_number(repo, drive, project):
    _rename(drive, repo, project)

    joint = repo.find_joint(project.id, NEW)
    assert joint.serial_number == "SER-1700"
    [entry] = [e for e in repo.audit if e["event"] == "joint.renamed"]
    assert (entry["detail"]["serial_from"], entry["detail"]["serial_to"]) == ("SER-17", "SER-1700")


def test_a_number_the_config_file_does_not_have_has_no_serial(repo, drive, project):
    """The old serial belongs to the old number; Merit matches joints on it."""
    _rename(drive, repo, project, to="J9999")

    assert repo.find_joint(project.id, "J9999").serial_number is None


def test_sheets_built_for_the_old_number_are_out_of_date(repo, drive, project):
    before = JointRecord.find(repo, project.id, SHORT)
    assert before.sheets and not before.sheets_stale and not before.needs_sheets()

    _rename(drive, repo, project)

    record = JointRecord.find(repo, project.id, NEW)
    assert record.sheets_stale and record.sheets_for_old_number
    assert record.needs_sheets()  # free: the findings are read already


def test_the_filed_sheets_are_renamed_in_place_and_rebuilt_into(repo, drive, project):
    """Option 1: the old files take the new names, so a rebuild writes into
    them. Nothing is left under the old number, and links keep working."""
    before = _sheet_files(drive, project)
    ids = {f.name: f.id for f in drive.list_children(_folder(drive, project, SHEETS_SUBFOLDER))}
    assert before and all(name.endswith(f"_{SHORT}.xlsx") for name in before)

    _rename(drive, repo, project)
    renamed = _sheet_files(drive, project)
    assert renamed == sorted(n.replace(SHORT, NEW) for n in before)

    generate_sheets(repo, project.id, NEW, drive=drive)

    after = {f.name: f.id for f in drive.list_children(_folder(drive, project, SHEETS_SUBFOLDER))}
    assert sorted(after) == renamed  # no second set of files
    assert set(after.values()) == set(ids.values())  # the same files
    record = JointRecord.find(repo, project.id, NEW)
    assert not record.sheets_stale
    # Approval was of sheets saying the old number; the new ones wait for it.
    assert all(s.approved_at is None for s in record.sheets.values())


def test_a_joint_in_merit_keeps_its_number_until_a_person_decides(repo, drive, project):
    joint = repo.find_joint(project.id, SHORT)
    upload = repo.start_merit_upload(joint.id, "riser-1", [], "op-ana")
    repo.finish_merit_upload(upload.id, "saved", payload={})
    files = _sheet_files(drive, project)

    _rename(drive, repo, project)
    reconcile_project(repo, drive, project.id)

    held = repo.find_joint(project.id, SHORT)
    assert held.id == joint.id and held.serial_number == "SER-17"
    assert held.drive_folder_name == NEW
    assert repo.find_joint(project.id, NEW) is None
    assert _sheet_files(drive, project) == files  # Merit's files are not touched
    [entry] = [e for e in repo.audit if e["event"] == "joint.rename_held"]
    assert entry["detail"]["reason"] == "in_merit"


def test_photos_in_a_held_joints_folder_still_reach_it(repo, drive, project):
    """Held is the name only: the folder is still the joint's."""
    joint = repo.find_joint(project.id, SHORT)
    upload = repo.start_merit_upload(joint.id, "riser-1", [], "op-ana")
    repo.finish_merit_upload(upload.id, "saved", payload={})
    _rename(drive, repo, project)

    drive.add_file("extra.png", _folder(drive, project, NEW))
    reconcile_project(repo, drive, project.id)

    assert len(repo.photos_for(joint.id)) == 5


# ---------------------------------------------------------------------------
# Links to the old number
# ---------------------------------------------------------------------------


@pytest.fixture
def client(repo, drive, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_drive] = lambda: drive
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    app.dependency_overrides[get_sessions] = lambda: FakeSessions()
    client = TestClient(app, base_url="http://localhost:8000", follow_redirects=False)
    client.cookies.set(sess.ACCESS_COOKIE, "op-ana")
    yield client
    app.dependency_overrides.clear()


def test_a_link_to_the_old_number_opens_the_joint(client, repo, drive, project):
    _rename(drive, repo, project)

    r = client.get(f"/projects/{project.id}/joints/{SHORT}?tab=history")

    assert r.status_code == 303
    assert r.headers["location"] == f"/projects/{project.id}/joints/{NEW}?tab=history"


def test_a_number_that_never_was_is_still_not_found(client, project):
    assert client.get(f"/projects/{project.id}/joints/J404").status_code == 404


# ---------------------------------------------------------------------------
# What the pages say
# ---------------------------------------------------------------------------


def _in_merit(repo, project):
    joint = repo.find_joint(project.id, SHORT)
    upload = repo.start_merit_upload(joint.id, "riser-1", [], "op-ana")
    repo.finish_merit_upload(upload.id, "saved", payload={})


def test_after_a_rename_the_joint_page_says_what_followed(client, repo, drive, project):
    _rename(drive, repo, project)

    page = client.get(f"/projects/{project.id}/joints/{NEW}").text

    assert f"Renamed from {SHORT} in Drive." in page
    assert "Serial number SER-17 → SER-1700, from the config file." in page
    assert f"The sheets still show {SHORT}." in page and "Rebuild sheets" in page
    assert f"These sheets still show {SHORT}, the joint's number before" in page

    generate_sheets(repo, project.id, NEW, drive=drive)
    page = client.get(f"/projects/{project.id}/joints/{NEW}").text
    assert "Renamed from" not in page  # nothing is asked of anyone now


def test_a_serial_cleared_by_a_rename_is_said(client, repo, drive, project):
    _rename(drive, repo, project, to="J9999")

    page = client.get(f"/projects/{project.id}/joints/J9999").text

    assert "Serial number cleared: the config file has none for J9999." in page


def test_a_held_rename_says_why_and_what_to_do(client, repo, drive, project):
    _in_merit(repo, project)
    _rename(drive, repo, project)

    page = client.get(f"/projects/{project.id}/joints/{SHORT}").text

    assert f"folder is now called {NEW} in Drive, but the joint keeps {SHORT}" in page
    assert "it is already in Merit" in page and "(serial SER-17)" in page
    assert f"rename the folder back to {SHORT} in Drive" in page


def test_the_dashboard_puts_both_on_needs_attention(client, repo, drive, project):
    other = drive.create_folder(project.drive_folder_id, "J18")
    drive.add_file("box.png", other)
    _rename(drive, repo, project)  # J17 -> J1700: sheets show the old number
    reconcile_project(repo, drive, project.id)
    drive.rename_file(other, NEW)  # J18 -> J1700: the number is taken
    reconcile_project(repo, drive, project.id)

    table = client.get(f"/projects/{project.id}/joints-table?status=attention").text

    assert "sheets show old number" in table
    assert "rename waiting" in table and f"Folder renamed to {NEW} in Drive" in table


def test_history_and_the_bell_say_it(client, repo, drive, project):
    _in_merit(repo, project)
    _rename(drive, repo, project)

    history = client.get(f"/projects/{project.id}/joints/{SHORT}?tab=history").text
    assert f"renamed the folder to {NEW} · not applied: already in Merit" in history
    assert "waiting for a person" in history

    bell = client.get("/notifications").text
    assert f"folder renamed to {NEW}, waiting (already in Merit)" in bell
