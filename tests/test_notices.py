"""Renamed joint folders, the frequent Drive check, and what changed since
each person last looked.

The changes are the audit trail's entries; what is stored per person is only
when they last looked. A change is new for them when it happened after the
latest of their joining the project, their opening the joint, and their
"Mark all seen".
"""

import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import notices
from app.deps import get_authenticator, get_drive, get_repository
from app.drive_sync import reconcile_project, sync_joint
from app.main import app
from app.web import session as sess
from app.web.pages import get_sessions
from app.worker.run import check_drives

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
    """A project with two joints, synced once, and a member who has looked
    at nothing since joining."""
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("PAR-123", root)
    j18 = drive.add_folder("J18", root)
    box = drive.add_file("box.jpg", j17)
    pin = drive.add_file("pin.jpg", j17)
    project = repo.create_project("Rig A", "HMF", drive_folder_id=root)
    repo.add_member(project.id, "op-ana", "editor")
    reconcile_project(repo, drive, project.id)
    return {"project": project, "root": root, "j17": j17, "j18": j18, "box": box, "pin": pin}


def _joint(repo, rig, short):
    return repo.find_joint(rig["project"].id, short)


# ---------------------------------------------------------------------------
# A renamed joint folder
# ---------------------------------------------------------------------------


def test_a_renamed_joint_folder_renames_the_joint(repo, drive, rig):
    """The folder keeps its id when renamed, so the joint follows it.

    Before this the pass saw a folder with a new name and made an empty
    joint for it, while the photos stayed on the joint under the old name.
    """
    p = rig["project"]
    before = _joint(repo, rig, "PAR-123")
    box = repo.get_photo_by_drive_id(rig["box"])

    drive.rename_file(rig["j17"], "PAR-1233")
    result = reconcile_project(repo, drive, p.id)

    assert result.joints_renamed == 1
    assert result.joints_discovered == 0
    assert _joint(repo, rig, "PAR-123") is None
    after = _joint(repo, rig, "PAR-1233")
    assert after.id == before.id
    assert repo.get_photo_by_drive_id(rig["box"]).joint_id == box.joint_id == after.id
    assert sorted(j.short_number for j in repo.list_joints(p.id)) == ["J18", "PAR-1233"]
    [entry] = [e for e in repo.audit if e["event"] == "joint.renamed"]
    assert (entry["detail"]["from"], entry["detail"]["to"]) == ("PAR-123", "PAR-1233")


def test_opening_the_old_joint_page_finds_the_rename(repo, drive, rig):
    """One request, by the folder's id: the page is told the new name."""
    drive.rename_file(rig["j17"], "PAR-1233")

    found = sync_joint(repo, drive, rig["project"], _joint(repo, rig, "PAR-123"))

    assert found.renamed_to == "PAR-1233"
    assert found.found_folder
    assert _joint(repo, rig, "PAR-1233") is not None


def test_a_rename_onto_a_number_another_joint_has_waits_for_a_person(repo, drive, rig):
    """Two joints, one number: merging them is not the pass's decision. The
    joint keeps its number and its photos; the folder's new name is kept,
    so the joint can say it is waiting."""
    p = rig["project"]
    other = repo.get_or_create_joint(p.id, "PAR-1233")
    before = _joint(repo, rig, "PAR-123")

    drive.rename_file(rig["j17"], "PAR-1233")
    reconcile_project(repo, drive, p.id)
    reconcile_project(repo, drive, p.id)  # said once, not every pass

    held = _joint(repo, rig, "PAR-123")
    assert held.id == before.id and held.drive_folder_name == "PAR-1233"
    assert repo.get_photo_by_drive_id(rig["box"]).joint_id == held.id
    assert repo.photos_for(other.id) == []
    [entry] = [e for e in repo.audit if e["event"] == "joint.rename_held"]
    assert entry["detail"] == {"from": "PAR-123", "to": "PAR-1233", "reason": "taken"}

    drive.rename_file(rig["j17"], "PAR-123")  # undone in Drive
    reconcile_project(repo, drive, p.id)
    assert _joint(repo, rig, "PAR-123").drive_folder_name == "PAR-123"


def test_joints_from_before_are_linked_and_stranded_photos_recovered(repo, drive, rig):
    """Joints recorded before folders were linked have none. The first pass
    that sees each folder links it and looks inside once: a photo the old
    code had left removed on the joint it was moved from comes back on the
    joint whose folder holds it."""
    p = rig["project"]
    for joint in repo.list_joints(p.id):
        repo.set_joint_folder(joint.id, None)
    box = repo.get_photo_by_drive_id(rig["box"])
    repo.set_photo_drive_state(box.id, removed=True)  # what the old code left
    drive.move_file(rig["box"], rig["j18"])
    drive._changes.clear()  # the move's change was spent by the old code

    reconcile_project(repo, drive, p.id)

    moved = repo.get_photo_by_drive_id(rig["box"])
    assert moved.joint_id == _joint(repo, rig, "J18").id
    assert not moved.removed
    assert {j.short_number: j.drive_folder_id for j in repo.list_joints(p.id)} == {
        "PAR-123": rig["j17"],
        "J18": rig["j18"],
    }


# ---------------------------------------------------------------------------
# One Drive check per project at a time, often
# ---------------------------------------------------------------------------


def test_a_check_already_running_is_not_started_twice(repo, drive, rig):
    p = rig["project"]
    assert repo.claim_drive_check(p.id)

    result = reconcile_project(repo, drive, p.id)

    assert result.skipped and result.error is None
    repo.release_drive_check(p.id)
    assert not reconcile_project(repo, drive, p.id).skipped


def test_a_check_moments_after_another_is_skipped(repo, drive, rig):
    """A dashboard opened by five people costs one check, not five."""
    p = rig["project"]
    reconcile_project(repo, drive, p.id)

    assert reconcile_project(repo, drive, p.id, min_age_seconds=60).skipped
    assert not reconcile_project(repo, drive, p.id, min_age_seconds=0).skipped


def test_the_frequent_check_covers_every_active_project(repo, drive, rig):
    other = repo.create_project("Rig B", "HMF", drive_folder_id=drive.add_folder("Rig B"))
    done = repo.create_project("Rig C", "HMF", drive_folder_id=drive.add_folder("Rig C"))
    repo.set_project_completed(done.id, datetime.now(UTC))
    drive.add_file("new.jpg", rig["j18"])

    checked = {p.id: r for p, r in check_drives(repo, drive, min_age_seconds=0)}

    assert set(checked) == {rig["project"].id, other.id}
    assert checked[rig["project"].id].photos_discovered == 1


def test_each_joint_the_pass_changed_gets_its_own_entry(repo, drive, rig):
    """What a joint's trail says, and what people are told, come from these.
    A project's very first walk writes none: everything in it is new."""
    first = [e for e in repo.audit if e["event"] == "joint.synced_from_drive"]
    assert first == []

    drive.add_file("rh_box.jpg", rig["j17"])
    drive.remove_file(rig["pin"])
    reconcile_project(repo, drive, rig["project"].id)

    [entry] = [e for e in repo.audit if e["event"] == "joint.synced_from_drive"]
    assert entry["joint_id"] == _joint(repo, rig, "PAR-123").id
    assert entry["detail"]["photos_discovered"] == 1
    assert entry["detail"]["photos_removed"] == 1


# ---------------------------------------------------------------------------
# What is new for whom
# ---------------------------------------------------------------------------


def test_a_change_after_joining_is_new_until_the_joint_is_opened(repo, drive, rig):
    p = rig["project"]
    drive.move_file(rig["box"], rig["j18"])
    reconcile_project(repo, drive, p.id)

    bell = notices.bell(repo, "op-ana")
    sentences = sorted(n["sentence"] for n in bell["items"])
    # The same sentence on both joints; the labels say in and out.
    assert sentences == ["A photo moved from PAR-123 to J18"] * 2
    assert sorted(n["label"] for n in bell["items"]) == ["photo moved in", "photo moved out"]
    assert bell["count"] == 2

    notices.mark_seen(repo, p.id, "J18", "op-ana", datetime.now(UTC).isoformat())

    [left] = notices.bell(repo, "op-ana")["items"]
    assert left["short_number"] == "PAR-123"
    # Someone else's marks are their own.
    repo.add_member(p.id, "op-ben", "viewer")
    assert notices.bell(repo, "op-ben")["items"] == []  # joined after it


def test_mark_all_seen_empties_the_list_and_history_keeps_it(repo, drive, rig):
    drive.add_file("new.jpg", rig["j18"])
    reconcile_project(repo, drive, rig["project"].id)
    assert notices.bell(repo, "op-ana")["count"] == 1

    notices.mark_all_seen(repo, "op-ana")

    assert notices.bell(repo, "op-ana")["count"] == 0
    assert any(e["event"] == "joint.synced_from_drive" for e in repo.audit)


def test_a_page_cannot_mark_what_happened_after_it_was_built(repo, drive, rig):
    """Seen as of when the page was built, so a change found by the page's
    own Drive check still shows as new when the latest is taken."""
    p = rig["project"]
    built = datetime.now(UTC)
    drive.add_file("new.jpg", rig["j18"])
    reconcile_project(repo, drive, p.id)

    notices.mark_seen(repo, p.id, "J18", "op-ana", built.isoformat())
    assert notices.bell(repo, "op-ana")["count"] == 1

    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    notices.mark_seen(repo, p.id, "J18", "op-ana", future)
    assert notices.bell(repo, "op-ana")["count"] == 0


def test_merit_problems_and_failed_checks_are_told_too(repo, drive, rig):
    p = rig["project"]
    joint = _joint(repo, rig, "J18")
    repo.add_audit(
        "merit.upload_failed", "system", project_id=p.id, joint_id=joint.id, detail={"error": "x"}
    )
    drive.remove_file(rig["root"])
    reconcile_project(repo, drive, p.id)

    bell = notices.bell(repo, "op-ana")

    [item] = bell["items"]
    assert item["warn"] and item["sentence"] == "Merit refused the upload"
    [(pid, name, error, _)] = bell["errors"]
    assert (pid, name) == (p.id, "Rig A") and "could not be found" in error
    assert bell["count"] == 2


def test_completed_projects_tell_nothing(repo, drive, rig):
    drive.add_file("new.jpg", rig["j18"])
    reconcile_project(repo, drive, rig["project"].id)
    repo.set_project_completed(rig["project"].id, datetime.now(UTC))

    assert notices.bell(repo, "op-ana")["count"] == 0


def test_the_dashboard_mark_names_the_change_or_counts_them(repo, drive, rig):
    p = rig["project"]
    drive.add_file("new.jpg", rig["j18"])
    drive.rename_file(rig["j17"], "PAR-1233")
    reconcile_project(repo, drive, p.id)
    drive.add_file("other.jpg", rig["j18"])
    reconcile_project(repo, drive, p.id)

    marks = notices.by_joint(repo, "op-ana", p.id)

    assert marks[_joint(repo, rig, "PAR-1233").id]["label"] == "renamed"
    assert marks[_joint(repo, rig, "J18").id]["label"] == "2 changes"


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
    client = TestClient(app, base_url=BASE, follow_redirects=False)
    client.cookies.set(sess.ACCESS_COOKIE, "op-ana")
    yield client
    app.dependency_overrides.clear()


def _shown_at(html):
    return re.search(r"drive-check\?shown_at=([^\"&]+)", html).group(1)


def test_the_dashboard_marks_changed_joints_and_filters_them(client, repo, drive, rig):
    p = rig["project"]
    drive.move_file(rig["box"], rig["j18"])
    reconcile_project(repo, drive, p.id)

    text = client.get(f"/projects/{p.id}").text
    assert "Changed for you" in text and "?status=changed" in text

    table = client.get(f"/projects/{p.id}/joints-table?status=changed").text
    assert "photo moved in" in table and "photo moved out" in table


def test_showing_the_dashboard_checks_drive(client, repo, drive, rig):
    p = rig["project"]
    drive.add_file("new.jpg", rig["j18"])
    repo.sync[p.id]["at"] -= timedelta(minutes=5)  # the last check was a while ago

    r = client.post(f"/projects/{p.id}/drive-pass", headers=SAME_SITE)

    assert r.status_code == 200
    assert len(repo.photos_for(_joint(repo, rig, "J18").id)) == 1
    # The page's header note, drawn again for the script to put in place.
    assert 'data-part="note"' in r.text and "Drive checked today " in r.text
    assert client.post(f"/projects/{p.id}/drive-pass").status_code == 403  # not our page


def test_a_check_that_works_takes_the_failed_banner_away(client, repo, drive, rig):
    """The page said the last check failed. Its own check, once it works,
    answers with no banner, so the page stops saying so without a reload."""
    p = rig["project"]
    drive.trash_file(rig["root"])
    reconcile_project(repo, drive, p.id)
    assert "could not check Drive" in client.get(f"/projects/{p.id}").text

    drive.trash_file(rig["root"], trashed=False)
    repo.sync[p.id]["at"] -= timedelta(minutes=5)
    answer = client.post(f"/projects/{p.id}/drive-pass", headers=SAME_SITE).text

    assert "could not check Drive" not in answer
    assert "<li data-sync-banner hidden></li>" in answer  # the line, empty and hidden
    assert "Drive checked today " in answer and "Drive check failed" not in answer


def test_a_joint_page_says_what_changed_since_the_last_visit(client, repo, drive, rig):
    p = rig["project"]
    drive.move_file(rig["box"], rig["j18"])
    reconcile_project(repo, drive, p.id)

    page = client.get(f"/projects/{p.id}/joints/J18").text
    assert "Since you joined the project:" in page
    assert "A photo moved from PAR-123 to J18" in page
    # Building the page marks nothing: it may be a prerender nobody sees.
    assert notices.bell(repo, "op-ana")["count"] == 2

    shown = _shown_at(page)
    client.post(f"/projects/{p.id}/joints/J18/drive-check?shown_at={shown}", headers=SAME_SITE)

    assert notices.bell(repo, "op-ana")["count"] == 1
    again = client.get(f"/projects/{p.id}/joints/J18").text
    assert "Since you" not in again


def test_history_highlights_what_is_new(client, repo, drive, rig):
    p = rig["project"]
    drive.move_file(rig["box"], rig["j18"])
    reconcile_project(repo, drive, p.id)
    page = client.get(f"/projects/{p.id}/joints/J18").text
    link = re.search(r'href="([^"]*tab=history[^"]*new_since=[^"]*)"', page).group(1)
    client.post(
        f"/projects/{p.id}/joints/J18/drive-check?shown_at={_shown_at(page)}", headers=SAME_SITE
    )

    history = client.get(link.replace("&amp;", "&")).text

    assert "new for you" in history
    assert "A photo moved from PAR-123 to J18" in history


def test_an_open_page_hears_of_changes_from_the_database(client, repo, drive, rig):
    p = rig["project"]
    page = client.get(f"/projects/{p.id}/joints/J18").text
    since = _shown_at(page)
    url = f"/projects/{p.id}/joints/J18/drive-changes?since={since}"
    assert client.get(url).text == ""

    drive.add_file("new.jpg", rig["j18"])
    reconcile_project(repo, drive, p.id)

    answer = client.get(url).text
    assert "Drive has changed since this page opened" in answer
    assert "1 new photo" in answer and "Show the latest" in answer


def test_the_old_joint_page_points_to_the_renamed_joint(client, repo, drive, rig):
    p = rig["project"]
    drive.rename_file(rig["j17"], "PAR-1233")

    r = client.post(f"/projects/{p.id}/joints/PAR-123/drive-check", headers=SAME_SITE)

    assert "renamed to PAR-1233" in r.text
    assert f'href="/projects/{p.id}/joints/PAR-1233"' in r.text


def test_the_bell_lists_and_mark_all_seen_clears(client, repo, drive, rig):
    drive.add_file("new.jpg", rig["j18"])
    reconcile_project(repo, drive, rig["project"].id)

    listed = client.get("/notifications").text
    assert 'data-count="1"' in listed
    assert "Rig A · <strong>J18</strong>: 1 new photo" in listed
    assert 'data-count="1"' in client.get("/notifications").text  # reading marks nothing

    cleared = client.post("/notifications/seen", headers=SAME_SITE).text
    assert 'data-count="0"' in cleared and "Nothing new since you last looked" in cleared
    assert client.post("/notifications/seen").status_code == 403  # not our page
