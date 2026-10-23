"""Pointing a project at another Drive folder.

For a project that now lives somewhere else: a folder only moved or
unshared keeps its id, and is fixed in Drive. Photos are matched by Drive
file id, so a photo moved into the new folder keeps its findings and a copy
is a new photo, read again. Checking shows that before anything changes.
"""

import pytest
from fastapi.testclient import TestClient

from app.access import NotPermitted
from app.deps import get_authenticator, get_drive, get_repository
from app.drive_sync import FOLDER_MISSING, reconcile_project
from app.inspection.sheets import SHEETS_SUBFOLDER
from app.main import app
from app.projects import preview_folder, switch_folder
from app.web import session as sess
from app.web.pages import get_sessions

from fakes import FakeAuthenticator, FakeDrive, FakeSessions, InMemoryRepository

BASE = "http://localhost:8000"
SAME_SITE = {"Origin": BASE}


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def repo():
    return InMemoryRepository()


@pytest.fixture
def rig(repo, drive):
    """A project read from its old folder, and a new folder holding it now.

    The new folder has J17 with its BOX photo moved in (the same file) and
    its PIN photo copied (a new file), a joint never seen before, and a
    copy of the spreadsheets folder.
    """
    old = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", old)
    box = drive.add_file("box.jpg", j17)
    pin = drive.add_file("pin.jpg", j17)
    project = repo.create_project("Rig A", "HMF", drive_folder_id=old)
    repo.add_member(project.id, "op-admin", "admin")
    repo.add_member(project.id, "op-ed", "editor")
    reconcile_project(repo, drive, project.id)
    for fid, ptype in ((box, "BOX"), (pin, "PIN")):
        photo = repo.get_photo_by_drive_id(fid)
        repo.add_extraction(photo.id, "vision_model", {"findings": []}, ptype, drive_version="1")

    new = drive.add_folder("Rig A 2026")
    new_j17 = drive.add_folder("J17", new)
    drive.move_file(box, new_j17)
    pin_copy = drive.add_file("pin.jpg", new_j17)
    drive.add_file("box.jpg", drive.add_folder("J19", new))
    sheets = drive.add_folder(SHEETS_SUBFOLDER, new)
    return {
        "project": project,
        "new": new,
        "box": box,
        "pin": pin,
        "pin_copy": pin_copy,
        "sheets": sheets,
    }


# ---------------------------------------------------------------------------
# Checking: what switching would do, changing nothing
# ---------------------------------------------------------------------------


def test_checking_a_folder_says_what_switching_would_do(repo, drive, rig):
    p = rig["project"]
    link = f"https://drive.google.com/drive/folders/{rig['new']}?usp=sharing"

    preview = preview_folder(repo, drive, p.id, link, "op-admin")

    assert preview.name == "Rig A 2026"
    assert preview.joints_matched == ["J17"]
    assert preview.joints_new == ["J19"]  # the spreadsheets folder is not a joint
    assert preview.photos_same == 1  # the BOX photo, moved in
    assert preview.photos_copied == 2  # the PIN copy, and J19's photo
    assert preview.has_sheets_folder
    assert preview.joints_gone == []
    # Nothing changed.
    assert repo.get_project(p.id).drive_folder_id != rig["new"]


def test_checking_a_folder_names_joints_it_has_no_folder_for(repo, drive, rig):
    """They are flagged "folder gone" by the first pass after the switch, so
    the person is told before switching. And without a spreadsheets folder
    of its own, one is made."""
    p = rig["project"]
    repo.get_or_create_joint(p.id, "J18")
    bare = drive.add_folder("Rig A bare")
    drive.add_folder("J17", bare)
    drive.listings = 0

    preview = preview_folder(repo, drive, p.id, bare, "op-admin")

    assert preview.joints_gone == ["J18"]
    assert not preview.has_sheets_folder
    assert drive.listings == 2  # the folder, then its joint folders together


@pytest.mark.parametrize(
    ("folder", "says"),
    [
        ("current", "the project uses now"),
        ("other", "already belongs to Rig B"),
        ("unseen", "can't see that folder"),
        ("trashed", "in the trash"),
        ("not a link", "Paste the Drive folder's link"),
    ],
)
def test_a_folder_the_project_cannot_move_to_is_refused(repo, drive, rig, folder, says):
    p = rig["project"]
    other = drive.add_folder("Rig B")
    repo.create_project("Rig B", "HMF", drive_folder_id=other)
    trashed = drive.add_folder("Old rig")
    drive.trash_file(trashed)
    folders = {
        "current": p.drive_folder_id,
        "other": other,
        "unseen": "folder-nobody-shared",
        "trashed": trashed,
        "not a link": "not a link",
    }

    with pytest.raises(ValueError, match=says):
        preview_folder(repo, drive, p.id, folders[folder], "op-admin")


def test_only_a_project_admin_may_move_the_project(repo, drive, rig):
    with pytest.raises(NotPermitted):
        preview_folder(repo, drive, rig["project"].id, rig["new"], "op-ed")
    with pytest.raises(NotPermitted):
        switch_folder(repo, drive, rig["project"].id, rig["new"], "op-ed")


# ---------------------------------------------------------------------------
# Switching, and the full pass that follows
# ---------------------------------------------------------------------------


def test_switching_points_the_project_at_the_folder_and_says_so(repo, drive, rig):
    p = rig["project"]
    old = p.drive_folder_id
    repo.set_project_sync(p.id, repo.get_project_sync(p.id), error=FOLDER_MISSING)

    switch_folder(repo, drive, p.id, rig["new"], "op-admin")

    moved = repo.get_project(p.id)
    assert moved.drive_folder_id == rig["new"]
    # The new folder's own spreadsheets folder, so it is not read as a joint.
    assert moved.output_drive_folder_id == rig["sheets"]
    # The old folder's stream position and error are the old folder's.
    assert repo.get_project_sync(p.id) is None
    assert repo.project_sync_status(p.id).error is None
    [entry] = [e for e in repo.audit if e["event"] == "project.drive_folder_changed"]
    assert entry["detail"]["previous"] == old
    assert entry["detail"]["drive_folder_id"] == rig["new"]
    assert entry["operator_id"] == "op-admin"


def test_without_a_spreadsheets_folder_one_is_made_on_first_use(repo, drive, rig):
    drive.remove_file(rig["sheets"])

    switch_folder(repo, drive, rig["project"].id, rig["new"], "op-admin")

    assert repo.get_project(rig["project"].id).output_drive_folder_id is None


def test_the_pass_after_a_switch_reads_the_new_folder_in_full(repo, drive, rig):
    p = rig["project"]
    switch_folder(repo, drive, p.id, rig["new"], "op-admin")

    result = reconcile_project(repo, drive, p.id)

    assert result.full_sync is True
    assert sorted(j.short_number for j in repo.list_joints(p.id)) == ["J17", "J19"]
    j17 = repo.find_joint(p.id, "J17")
    # The same file keeps its findings; the copy replaces the old photo.
    box = repo.get_photo_by_drive_id(rig["box"])
    assert box.joint_id == j17.id and not box.removed
    assert repo.get_photo_by_drive_id(rig["pin"]).removed
    assert set(repo.latest_extractions(j17.id)) == {"BOX"}
    # Copies are new photos, owed a reading.
    pin_copy = repo.get_photo_by_drive_id(rig["pin_copy"])
    assert pin_copy.id in repo.pending_extraction(p.id)
    assert box.id not in repo.pending_extraction(p.id)


# ---------------------------------------------------------------------------
# On the Settings page
# ---------------------------------------------------------------------------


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


def test_settings_show_the_folder_in_use(client, rig):
    text = _as(client, "op-admin").get(f"/projects/{rig['project'].id}/settings").text

    assert 'id="drive-folder"' in text
    assert "<strong>Rig A</strong>" in text
    assert "Check folder" in text


def test_checking_on_the_page_shows_the_preview_and_changes_nothing(client, repo, rig):
    p = rig["project"]
    r = _as(client, "op-admin").post(
        f"/projects/{p.id}/settings/drive-folder/check",
        data={"folder": rig["new"]},
        headers=SAME_SITE,
    )

    assert r.status_code == 200
    assert "Rig A 2026" in r.text
    assert "2 joint folders: 1 matches joints you already have, 1 is new (J19)" in r.text
    assert "1 photo is the same file as now" in r.text
    assert "2 photos are copies" in r.text and "2 vision-model requests" in r.text
    assert "Corrections made on the old photos stay in History" in r.text
    assert "Switch to this folder" in r.text
    assert repo.get_project(p.id).drive_folder_id != rig["new"]


def test_a_refused_folder_keeps_what_was_pasted(client, rig):
    r = _as(client, "op-admin").post(
        f"/projects/{rig['project'].id}/settings/drive-folder/check",
        data={"folder": "folder-nobody-shared"},
        headers=SAME_SITE,
    )

    assert r.status_code == 200
    assert "can&#39;t see that folder" in r.text
    assert 'value="folder-nobody-shared"' in r.text
    assert "Switch to this folder" not in r.text


def test_switching_on_the_page(client, repo, rig):
    p = rig["project"]
    r = _as(client, "op-admin").post(
        f"/projects/{p.id}/settings/drive-folder",
        data={"folder": rig["new"]},
        headers=SAME_SITE,
    )

    assert r.status_code == 303
    assert r.headers["location"].endswith("#drive-folder")
    assert "Rig+A+2026" in r.headers["location"]
    assert repo.get_project(p.id).drive_folder_id == rig["new"]


def test_an_editor_cannot_check_or_switch(client, repo, rig):
    p = rig["project"]
    editor = _as(client, "op-ed")
    for rest in ("/drive-folder/check", "/drive-folder"):
        r = editor.post(
            f"/projects/{p.id}/settings{rest}", data={"folder": rig["new"]}, headers=SAME_SITE
        )
        assert r.status_code == 403
    assert repo.get_project(p.id).drive_folder_id != rig["new"]


def test_switching_must_come_from_our_pages(client, repo, rig):
    p = rig["project"]
    r = _as(client, "op-admin").post(
        f"/projects/{p.id}/settings/drive-folder",
        data={"folder": rig["new"]},
        headers={"Origin": "https://evil.example"},
    )

    assert r.status_code == 403
    assert repo.get_project(p.id).drive_folder_id != rig["new"]
