"""Tests for the reconcile pass.

The cases that matter here are the ones the old filesystem-based system could
not tell apart: a renamed photo versus a replaced one, and a photo that has
been read already versus one that has not. Getting those wrong means either
re-reading everything forever or silently keeping stale findings.
"""

import pytest

from app.drive_sync import reconcile_project, sync_joint
from app.inspection.joint import JointRecord
from app.worker.run import run_project

from fakes import FakeDrive, InMemoryRepository
from fakes.photos import SHORT, ByWidth, photograph


@pytest.fixture
def drive():
    return FakeDrive()


def _project(repo, folder_id, riser_model="HMF"):
    return repo.create_project("Rig A", riser_model, drive_folder_id=folder_id)


# ---------------------------------------------------------------------------


def test_first_sync_discovers_everything_and_queues_it(drive):
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    drive.add_file("box.jpg", j17)
    drive.add_file("pin.jpg", j17)

    repo = InMemoryRepository()
    project = _project(repo, root)

    result = reconcile_project(repo, drive, project.id)

    assert result.full_sync is True
    assert result.joints_discovered == 1
    assert result.photos_discovered == 2
    assert len(result.surfaced) == 2
    assert repo.sync[project.id]["drive_change_token"] is not None


def test_folders_beginning_with_underscore_are_skipped(drive):
    root = drive.add_folder("Rig A")
    drive.add_folder("_output", root)
    drive.add_folder("J17", root)

    repo = InMemoryRepository()
    project = _project(repo, root)

    result = reconcile_project(repo, drive, project.id)

    assert result.joints_discovered == 1


def test_second_pass_with_nothing_changed_finds_no_work(drive):
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    pid = drive.add_file("box.jpg", j17)

    repo = InMemoryRepository()
    project = _project(repo, root)

    reconcile_project(repo, drive, project.id)
    # Pretend the photo was extracted, so "never read" doesn't requeue it.
    photo = repo.get_photo_by_drive_id(pid)
    repo.add_extraction(photo.id, "vision_model", {"findings": []}, "BOX")

    again = reconcile_project(repo, drive, project.id)

    assert again.full_sync is False
    assert again.surfaced == []
    assert again.photos_discovered == 0


def test_a_renamed_photo_is_not_treated_as_new(drive):
    """The identity decision, tested directly.

    Under path-based identity a rename looks exactly like a delete plus an
    add: the joint would appear to gain a photo, and the model would be paid
    to read the same image twice.
    """
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    fid = drive.add_file("DSC_0001.jpg", j17)

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    photo = repo.get_photo_by_drive_id(fid)
    repo.add_extraction(photo.id, "vision_model", {"findings": []}, "BOX")

    drive.rename_file(fid, "BOX_side.jpg")
    result = reconcile_project(repo, drive, project.id)

    assert result.photos_discovered == 0
    assert result.photos_replaced == 0
    assert result.surfaced == []
    assert len(repo.photos) == 1
    assert repo.photos[photo.id].filename == "BOX_side.jpg"


def test_a_replaced_photo_makes_its_findings_stale(drive):
    """Same file, new content — the findings on record no longer describe it."""
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    fid = drive.add_file("box.jpg", j17, version="1")

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    photo = repo.get_photo_by_drive_id(fid)
    repo.add_extraction(photo.id, "vision_model", {"findings": []}, "BOX")

    drive.replace_file(fid, version="2")
    result = reconcile_project(repo, drive, project.id)

    assert result.photos_replaced == 1
    assert result.surfaced == [photo.id]
    # Still one photo — replacing content does not create another.
    assert len(repo.photos) == 1


def test_a_photo_seen_but_never_read_stays_in_the_work_queue(drive):
    """A photo discovered but never extracted must not be lost.

    It produces no further change events, so a queue built from reconcile
    results would drop it permanently. The queue therefore asks the database
    what lacks findings instead.
    """
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    fid = drive.add_file("box.jpg", j17)

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)  # discovered, not extracted

    later = reconcile_project(repo, drive, project.id)
    photo = repo.get_photo_by_drive_id(fid)

    # Nothing changed in Drive, so the pass surfaces nothing...
    assert later.surfaced == []
    # ...but the work is still outstanding, and the queue still knows.
    assert repo.pending_extraction(project.id) == [photo.id]


def test_the_work_queue_empties_once_the_current_content_is_read(drive):
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    fid = drive.add_file("box.jpg", j17, version="1")

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)

    photo = repo.get_photo_by_drive_id(fid)
    assert repo.pending_extraction(project.id) == [photo.id]

    repo.add_extraction(photo.id, "vision_model", {"findings": []}, "BOX", drive_version="1")
    assert repo.pending_extraction(project.id) == []


def test_a_replaced_photo_goes_back_into_the_queue(drive):
    """Same id, new content: the old reading no longer describes the photo.

    Before readings recorded which content they came from, the queue asked
    only "has this photo ever been read" — yes, forever — and a photo replaced
    on Drive kept its old findings for good.
    """
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    fid = drive.add_file("box.jpg", j17, version="1")

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    photo = repo.get_photo_by_drive_id(fid)
    repo.add_extraction(photo.id, "vision_model", {"findings": []}, "BOX", drive_version="1")

    drive.replace_file(fid, version="2")
    reconcile_project(repo, drive, project.id)

    assert repo.pending_extraction(project.id) == [photo.id]


def test_an_operator_edit_is_not_a_reading(drive):
    """A correction revises what the model read; it does not read the photo."""
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    fid = drive.add_file("box.jpg", j17, version="1")

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    photo = repo.get_photo_by_drive_id(fid)

    repo.add_extraction(photo.id, "operator", {"findings": []}, "BOX", operator_id="op-di")

    assert repo.pending_extraction(project.id) == [photo.id]


def test_the_spreadsheets_folder_is_not_a_joint(drive):
    """Matched by its stored id, so renaming it does not make it a joint."""
    root = drive.add_folder("Rig A")
    drive.add_folder("J17", root)
    out = drive.add_folder("Spreadsheets (renamed)", root)

    repo = InMemoryRepository()
    project = repo.create_project("Rig A", "HMF", drive_folder_id=root, output_drive_folder_id=out)
    reconcile_project(repo, drive, project.id)

    assert [j.short_number for j in repo.list_joints(project.id)] == ["J17"]


def test_a_removed_photo_is_marked_not_deleted(drive):
    """Rows survive so the audit trail keeps referring to something real."""
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    fid = drive.add_file("box.jpg", j17)

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    photo = repo.get_photo_by_drive_id(fid)

    drive.remove_file(fid)
    result = reconcile_project(repo, drive, project.id)

    assert result.photos_removed == 1
    assert photo.id in repo.removed_photos
    assert photo.id in repo.photos  # the row is still there


def test_a_new_joint_folder_is_picked_up_incrementally(drive):
    root = drive.add_folder("Rig A")
    drive.add_folder("J17", root)

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)

    j18 = drive.add_folder("J18", root)
    drive.add_file("box.jpg", j18)
    result = reconcile_project(repo, drive, project.id)

    assert result.joints_discovered == 1
    assert result.photos_discovered == 1
    assert len(repo.joints) == 2


def test_an_unreachable_project_reports_rather_than_raises(drive):
    """A folder never shared with the service account must be explained.

    Silently skipping it leaves the project visible to an operator with their
    own Drive access and invisible to automation, with nothing saying why.
    """

    class Exploding(FakeDrive):
        def list_children(self, folder_id):
            raise PermissionError("service account cannot see this folder")

    exploding = Exploding()
    repo = InMemoryRepository()
    project = _project(repo, exploding.add_folder("Rig A"))

    result = reconcile_project(repo, exploding, project.id)

    assert result.error is not None
    assert "cannot see" in result.error
    assert repo.sync[project.id]["error"] is not None


def test_an_unexpected_failure_is_named_by_its_kind(drive):
    """Some errors say nearly nothing alone: a missing key is just 'fileId'.
    The page shows what kind of error it was, and the log has the rest."""

    class Broken(FakeDrive):
        def list_changes(self, token):
            raise KeyError("fileId")

    broken = Broken()
    repo = InMemoryRepository()
    project = _project(repo, broken.add_folder("Rig A"))
    reconcile_project(repo, broken, project.id)  # the first walk needs no stream

    result = reconcile_project(repo, broken, project.id)

    assert result.error.startswith("Something went wrong while checking Drive (KeyError: 'fileId')")
    assert "log" in result.error


# ---------------------------------------------------------------------------
# A photo moved between folders, or into the trash
# ---------------------------------------------------------------------------


def _read(repo, fid, photo_type="BOX"):
    """Record a reading of the photo at its current content."""
    photo = repo.get_photo_by_drive_id(fid)
    repo.add_extraction(photo.id, "vision_model", {"findings": []}, photo_type, drive_version="1")
    return photo


def test_a_photo_moved_to_another_joint_goes_with_its_findings(drive):
    """Same id, same content, another joint folder: the photo is that joint's now.

    Before this the pass saw the same id and content, took it for a rename,
    and left the photo, and its findings, on the joint it had left.
    """
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    j18 = drive.add_folder("J18", root)
    fid = drive.add_file("box.jpg", j17)

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    photo = _read(repo, fid)

    drive.move_file(fid, j18)
    result = reconcile_project(repo, drive, project.id)

    joint17 = repo.find_joint(project.id, "J17")
    joint18 = repo.find_joint(project.id, "J18")
    assert result.photos_moved == 1
    assert result.photos_discovered == 0
    assert repo.photos[photo.id].joint_id == joint18.id
    assert "BOX" in repo.latest_extractions(joint18.id)
    assert repo.latest_extractions(joint17.id) == {}
    # Read already, at this content: moving it is no reason to pay again.
    assert repo.pending_extraction(project.id) == []
    # On both joints' trails, since both joints' findings changed.
    moved = [e for e in repo.audit if e["event"] == "photo.moved"]
    assert {e["joint_id"] for e in moved} == {joint17.id, joint18.id}
    assert moved[0]["detail"]["from_joint"] == "J17"
    assert moved[0]["detail"]["to_joint"] == "J18"


def test_moving_a_read_photo_leaves_the_old_joints_sheets_stale(drive):
    repo = InMemoryRepository()
    project = _project(repo, drive.add_folder("Rig A"))
    files = photograph(drive, project)
    run_project(repo, drive, ByWidth(), project.id)
    assert JointRecord.find(repo, project.id, SHORT).sheets
    assert not JointRecord.find(repo, project.id, SHORT).sheets_stale

    j18 = drive.create_folder(project.drive_folder_id, "J18")
    drive.move_file(files["BOX"], j18)
    reconcile_project(repo, drive, project.id)

    assert JointRecord.find(repo, project.id, SHORT).sheets_stale
    assert "BOX" in JointRecord.find(repo, project.id, "J18").latest


def test_a_photo_moved_into_a_new_joint_folder_finds_it(drive):
    """The folder and the move arrive in one pass, in whichever order."""
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    fid = drive.add_file("box.jpg", j17)

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    photo = _read(repo, fid)

    j18 = drive.add_folder("J18", root)
    drive.move_file(fid, j18)
    # The stream lists the photo before its new folder.
    drive._changes.sort(key=lambda c: c[1].file_id != fid)
    result = reconcile_project(repo, drive, project.id)

    assert result.joints_discovered == 1
    assert result.photos_moved == 1
    assert result.photos_removed == 0
    assert repo.photos[photo.id].joint_id == repo.find_joint(project.id, "J18").id


def test_opening_a_joint_moves_a_photo_found_in_its_folder(drive):
    """The joint page's own look at Drive applies the same rule."""
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    j18 = drive.add_folder("J18", root)
    fid = drive.add_file("box.jpg", j17)

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    photo = _read(repo, fid)

    drive.move_file(fid, j18)
    joint18 = repo.find_joint(project.id, "J18")
    found = sync_joint(repo, drive, project, joint18)

    # New to this joint's folder, so the page offers to show it.
    assert found.photos_discovered == 1
    assert found.changed
    assert repo.photos[photo.id].joint_id == joint18.id
    assert [e["event"] for e in repo.audit_for(joint18.id)] == ["photo.moved"]


def test_a_photo_moved_out_of_every_joint_folder_is_removed_until_it_returns(drive):
    """Into a folder the pass skips: no joint holds it, so no joint shows it."""
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    hold = drive.add_folder("_hold", root)
    fid = drive.add_file("box.jpg", j17)

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    photo = _read(repo, fid)

    drive.move_file(fid, hold)
    away = reconcile_project(repo, drive, project.id)
    assert away.photos_removed == 1
    assert photo.id in repo.removed_photos

    drive.move_file(fid, j17)
    back = reconcile_project(repo, drive, project.id)
    assert back.photos_restored == 1
    assert back.photos_discovered == 0
    assert photo.id not in repo.removed_photos
    assert repo.pending_extraction(project.id) == []


def test_a_trashed_photo_is_removed(drive):
    """Drive reports trashing as a change to the file, not as a removal.

    The pass skipped such changes, so a photo put in the trash stayed on its
    joint, findings and all, while nobody looking at the folder could see it.
    """
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    fid = drive.add_file("box.jpg", j17)

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    photo = _read(repo, fid)

    drive.trash_file(fid)
    result = reconcile_project(repo, drive, project.id)

    assert result.photos_removed == 1
    assert photo.id in repo.removed_photos
    assert repo.latest_extractions(repo.find_joint(project.id, "J17").id) == {}


def test_a_photo_taken_back_out_of_the_trash_returns(drive):
    root = drive.add_folder("Rig A")
    j17 = drive.add_folder("J17", root)
    fid = drive.add_file("box.jpg", j17)

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    photo = _read(repo, fid)
    drive.trash_file(fid)
    reconcile_project(repo, drive, project.id)

    drive.trash_file(fid, trashed=False)
    result = reconcile_project(repo, drive, project.id)

    assert result.photos_restored == 1
    assert photo.id not in repo.removed_photos
    assert "BOX" in repo.latest_extractions(repo.find_joint(project.id, "J17").id)


def test_another_projects_removed_photo_is_left_to_that_project(drive):
    """The stream is drive-wide; each project records only its own photos."""
    root_a = drive.add_folder("Rig A")
    drive.add_folder("J17", root_a)
    root_b = drive.add_folder("Rig B")
    fid = drive.add_file("box.jpg", drive.add_folder("J17", root_b))

    repo = InMemoryRepository()
    a = _project(repo, root_a)
    b = repo.create_project("Rig B", "HMF", drive_folder_id=root_b)
    reconcile_project(repo, drive, a.id)
    reconcile_project(repo, drive, b.id)
    photo = repo.get_photo_by_drive_id(fid)

    drive.trash_file(fid)

    assert reconcile_project(repo, drive, a.id).photos_removed == 0
    assert reconcile_project(repo, drive, b.id).photos_removed == 1
    assert photo.id in repo.removed_photos


# ---------------------------------------------------------------------------
# A project folder that is no longer where the pass looks
# ---------------------------------------------------------------------------


def test_a_project_folder_moved_out_of_the_shared_drive_is_an_error(drive):
    """Listings are scoped to the shared drive, so the folder lists as empty.

    Empty looks like "nothing changed": the pass would succeed every hour
    while the project's photos stopped arriving, and nothing would say why.
    """
    root = drive.add_folder("Rig A")
    drive.add_file("box.jpg", drive.add_folder("J17", root))

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    token = repo.get_project_sync(project.id)

    # From where the pass looks, a folder moved elsewhere is simply gone.
    drive.remove_file(root)
    result = reconcile_project(repo, drive, project.id)

    assert result.error is not None
    assert "shared drive" in result.error
    assert repo.sync[project.id]["error"] == result.error
    # The stream's position is kept, so nothing is lost when it comes back.
    assert repo.get_project_sync(project.id) == token


def test_a_trashed_project_folder_is_an_error(drive):
    root = drive.add_folder("Rig A")
    drive.add_folder("J17", root)

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)

    drive.trash_file(root)
    result = reconcile_project(repo, drive, project.id)

    assert "trash" in (result.error or "")


def test_the_error_clears_once_the_folder_is_back(drive):
    root = drive.add_folder("Rig A")
    drive.add_folder("J17", root)

    repo = InMemoryRepository()
    project = _project(repo, root)
    reconcile_project(repo, drive, project.id)
    drive.trash_file(root)
    reconcile_project(repo, drive, project.id)

    drive.trash_file(root, trashed=False)
    result = reconcile_project(repo, drive, project.id)

    assert result.error is None
    assert repo.sync[project.id]["error"] is None
