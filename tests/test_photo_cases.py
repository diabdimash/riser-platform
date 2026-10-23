"""What a joint folder can hold besides four photos, and folders that go.

One side done (the other inspected days later) is normal: that side's sheet
is built, nothing is flagged, approval waits for the whole joint. Two photos
read as one type are not: a person picks the one that counts. A joint folder
gone from Drive is flagged, and taken out of the project only by a person.
Photos outside every joint folder are named so someone moves them.
"""

import pytest
from fastapi.testclient import TestClient

from app import notices
from app.deps import get_authenticator, get_drive, get_repository
from app.drive_sync import reconcile_project
from app.inspection.choice import choose_photo
from app.inspection.joint import JointRecord, needs_attention
from app.inspection.review import review_queue
from app.main import app
from app.projects import remove_joint
from app.web import session as sess
from app.web.pages import get_sessions
from app.worker.run import run_project

from fakes import FakeAuthenticator, FakeDrive, FakeSessions, InMemoryRepository
from fakes.photos import SHORT, WIDTH, ByWidth, photograph, png


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def repo():
    return InMemoryRepository()


@pytest.fixture
def project(repo, drive):
    p = repo.create_project("Rig A", "HMF", drive_folder_id=drive.add_folder("Rig A"))
    repo.add_member(p.id, "op-admin", "admin")
    repo.add_member(p.id, "op-ed", "editor")
    return p


def _row(repo, project, short=SHORT):
    return next(r for r in review_queue(repo, project.id, "op-admin") if r["short_number"] == short)


def _folder(drive, project, short=SHORT):
    return drive.find_folder(project.drive_folder_id, short)


# ---------------------------------------------------------------------------
# One side done
# ---------------------------------------------------------------------------


def test_one_whole_side_gets_its_sheet_and_no_flag(repo, drive, project):
    photograph(drive, project, types=("BOX", "RH BOX"))

    run_project(repo, drive, ByWidth(), project.id)

    record = JointRecord.find(repo, project.id, SHORT)
    assert set(record.sheets) == {"BOX"}
    row = _row(repo, project)
    assert row["status"] == "side_done"
    assert not needs_attention(row)


def test_approval_waits_for_the_whole_joint_even_when_automatic(repo, drive, project):
    repo.set_project_autonomy(project.id, "autonomous")
    photograph(drive, project, types=("BOX", "RH BOX"))

    run = run_project(repo, drive, ByWidth(), project.id)

    assert run.approved == 0
    assert all(s.approved_at is None for s in repo.sheets)


def test_half_a_side_is_flagged(repo, drive, project):
    """BOX without its RH BOX: a photo misread or missing."""
    photograph(drive, project, types=("BOX", "RH BOX", "PIN"))

    run_project(repo, drive, ByWidth(), project.id)

    assert needs_attention(_row(repo, project))


# ---------------------------------------------------------------------------
# Two photos read as one type
# ---------------------------------------------------------------------------


@pytest.fixture
def two_boxes(repo, drive, project):
    files = photograph(drive, project)
    retake = drive.add_file("box_retake.png", _folder(drive, project), content=png(WIDTH["BOX"]))
    run_project(repo, drive, ByWidth(), project.id)
    return files["BOX"], retake


def test_two_photos_of_one_type_are_flagged_and_their_sheets_wait(repo, project, two_boxes):
    record = JointRecord.find(repo, project.id, SHORT)
    assert record.duplicate_types == ["BOX"]
    assert "BOX" not in record.buildable_sheets and "MAIN_TUBE" in record.buildable_sheets
    assert "BOX" not in record.sheets  # nothing chose for the person
    row = _row(repo, project)
    assert row["duplicate_types"] == ["BOX"] and needs_attention(row)


def test_choosing_one_sets_the_other_aside_and_builds_the_sheets(repo, drive, project, two_boxes):
    original, retake = two_boxes
    chosen = repo.get_photo_by_drive_id(retake)

    choose_photo(repo, project.id, SHORT, chosen.id, "op-ed", drive=drive)

    record = JointRecord.find(repo, project.id, SHORT)
    assert record.duplicate_types == []
    assert record.latest["BOX"].photo_id == chosen.id
    aside = next(p for p in record.photos.values() if p.drive_file_id == original)
    assert aside.set_aside  # still on record, still in Drive
    assert set(record.sheets) == {"BOX", "PIN", "MAIN_TUBE"}
    [entry] = [e for e in repo.audit if e["event"] == "photo.chosen"]
    assert entry["operator_id"] == "op-ed" and entry["detail"]["set_aside"] == ["box.png"]
    assert not needs_attention(_row(repo, project))
    assert aside.id not in repo.pending_extraction(project.id)


def test_the_other_can_be_chosen_instead(repo, drive, project, two_boxes):
    original, retake = two_boxes
    first, second = (repo.get_photo_by_drive_id(f) for f in (original, retake))
    choose_photo(repo, project.id, SHORT, second.id, "op-ed")

    choose_photo(repo, project.id, SHORT, first.id, "op-ed")

    record = JointRecord.find(repo, project.id, SHORT)
    assert record.latest["BOX"].photo_id == first.id
    assert record.photos[second.id].set_aside and not record.photos[first.id].set_aside


def test_only_an_editor_may_choose(repo, project, two_boxes):
    from app.access import NotPermitted

    repo.add_member(project.id, "op-view", "viewer")
    chosen = repo.get_photo_by_drive_id(two_boxes[1])
    with pytest.raises(NotPermitted):
        choose_photo(repo, project.id, SHORT, chosen.id, "op-view")


# ---------------------------------------------------------------------------
# A joint folder gone from Drive
# ---------------------------------------------------------------------------


@pytest.fixture
def read_joint(repo, drive, project):
    photograph(drive, project)
    run_project(repo, drive, ByWidth(), project.id)
    return repo.find_joint(project.id, SHORT)


def test_a_trashed_joint_folder_flags_the_joint_once(repo, drive, project, read_joint):
    drive.trash_file(_folder(drive, project))
    reconcile_project(repo, drive, project.id)
    reconcile_project(repo, drive, project.id)

    joint = repo.find_joint(project.id, SHORT)
    assert joint.folder_missing
    assert [e["event"] for e in repo.audit].count("joint.folder_gone") == 1
    assert needs_attention(_row(repo, project))
    assert any(n["event"] == "joint.folder_gone" for n in notices.bell(repo, "op-ed")["items"])


def test_the_folder_coming_back_clears_it_and_brings_the_photos(repo, drive, project, read_joint):
    folder = _folder(drive, project)
    drive.trash_file(folder)
    for f in drive.list_children(folder):
        drive.trash_file(f.id)  # as Drive may report the folder's photos
    reconcile_project(repo, drive, project.id)

    drive.trash_file(folder, trashed=False)
    for f in list(drive.files.values()):
        if folder in f.parents:
            drive.trash_file(f.id, trashed=False)
    reconcile_project(repo, drive, project.id)

    joint = repo.find_joint(project.id, SHORT)
    assert not joint.folder_missing
    assert len(repo.photos_for(joint.id)) == 4


def test_a_joint_with_its_folder_is_not_removed(repo, project, read_joint):
    with pytest.raises(ValueError, match="still in Drive"):
        remove_joint(repo, project.id, SHORT, "op-admin")


def test_removing_a_joint_takes_it_out_and_keeps_its_history(repo, drive, project, read_joint):
    folder = _folder(drive, project)
    drive.trash_file(folder)
    reconcile_project(repo, drive, project.id)

    remove_joint(repo, project.id, SHORT, "op-admin")

    assert repo.find_joint(project.id, SHORT) is None
    assert [r["short_number"] for r in review_queue(repo, project.id, "op-admin")] == []
    assert repo.pending_extraction(project.id) == []
    assert any(e["event"] == "joint.removed" for e in repo.audit_for(read_joint.id))

    # The folder coming back brings the joint back, history and all.
    drive.trash_file(folder, trashed=False)
    reconcile_project(repo, drive, project.id)
    back = repo.find_joint(project.id, SHORT)
    assert back is not None and back.id == read_joint.id


def test_only_a_project_admin_removes(repo, drive, project, read_joint):
    from app.access import NotPermitted

    drive.trash_file(_folder(drive, project))
    reconcile_project(repo, drive, project.id)
    with pytest.raises(NotPermitted):
        remove_joint(repo, project.id, SHORT, "op-ed")


# ---------------------------------------------------------------------------
# Photos outside every joint folder
# ---------------------------------------------------------------------------


def test_photos_in_the_project_folder_are_named_until_moved(repo, drive, project, read_joint):
    loose = drive.add_file("IMG_3001.jpg", project.drive_folder_id)
    reconcile_project(repo, drive, project.id)
    assert repo.project_sync_status(project.id).loose_photos == ("IMG_3001.jpg",)

    drive.move_file(loose, _folder(drive, project))
    reconcile_project(repo, drive, project.id)
    assert repo.project_sync_status(project.id).loose_photos == ()


# ---------------------------------------------------------------------------
# On the pages
# ---------------------------------------------------------------------------


@pytest.fixture
def client(repo, drive, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_drive] = lambda: drive
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    app.dependency_overrides[get_sessions] = lambda: FakeSessions()
    yield TestClient(app, base_url="http://localhost:8000", follow_redirects=False)
    app.dependency_overrides.clear()


SAME_SITE = {"Origin": "http://localhost:8000"}


def _as(client, who):
    client.cookies.set(sess.ACCESS_COOKIE, who)
    return client


def test_choosing_on_the_page(client, repo, project, two_boxes):
    chosen = repo.get_photo_by_drive_id(two_boxes[1])
    url = f"/projects/{project.id}/joints/{SHORT}/photos/{chosen.id}/choose"

    assert _as(client, "op-ed").post(url).status_code == 403  # not our page
    r = _as(client, "op-ed").post(url, headers=SAME_SITE)

    assert r.status_code == 303 and "set+aside" in r.headers["location"]
    assert JointRecord.find(repo, project.id, SHORT).latest["BOX"].photo_id == chosen.id


def test_the_joint_page_says_it_all_in_one_panel(client, repo, drive, project, two_boxes):
    folder = _folder(drive, project)
    drive.trash_file(folder)
    reconcile_project(repo, drive, project.id)

    page = _as(client, "op-admin").get(f"/projects/{project.id}/joints/{SHORT}").text

    panel = page[page.index('aria-label="Needs attention"') :]
    gone, two = panel.index("Folder gone from Drive."), panel.index("Two photos read as BOX.")
    assert gone < two  # most urgent first
    assert "att att-crit" in panel and "Remove from project…" in panel
    assert "Choose…" in panel and page.count("Use this one") == 2


def test_only_an_admin_is_offered_removal(client, repo, drive, project, read_joint):
    drive.trash_file(_folder(drive, project))
    reconcile_project(repo, drive, project.id)

    page = _as(client, "op-ed").get(f"/projects/{project.id}/joints/{SHORT}").text

    assert "Folder gone from Drive." in page and "Remove from project…" not in page


def test_the_dashboard_has_one_project_panel_and_one_flags_column(
    client, repo, drive, project, two_boxes
):
    drive.add_file("IMG_3001.jpg", project.drive_folder_id)
    reconcile_project(repo, drive, project.id)

    page = _as(client, "op-admin").get(f"/projects/{project.id}").text
    assert 'aria-label="Project"' in page
    assert "1 photo outside any joint folder" in page and "IMG_3001.jpg" in page

    table = _as(client, "op-admin").get(f"/projects/{project.id}/joints-table").text
    assert "<th>Flags</th>" in table
    assert 'class="flag flag-warn"' in table and "two BOX photos" in table


def test_removing_on_the_page_is_for_admins(client, repo, drive, project, read_joint):
    drive.trash_file(_folder(drive, project))
    reconcile_project(repo, drive, project.id)
    url = f"/projects/{project.id}/joints/{SHORT}/remove"

    assert _as(client, "op-ed").post(url, headers=SAME_SITE).status_code == 403
    r = _as(client, "op-admin").post(url, headers=SAME_SITE)

    assert r.status_code == 303 and r.headers["location"].startswith(f"/projects/{project.id}?")
    assert repo.find_joint(project.id, SHORT) is None
