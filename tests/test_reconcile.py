"""Tests for the reconcile pass.

The cases that matter here are the ones the old filesystem-based system could
not tell apart: a renamed photo versus a replaced one, and a photo that has
been read already versus one that has not. Getting those wrong means either
re-reading everything forever or silently keeping stale findings.
"""

import pytest

from app.drive import FakeDrive
from app.reconcile import reconcile_project
from app.repository import InMemoryRepository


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
    reconcile_project(repo, drive, project.id)      # discovered, not extracted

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

    repo.add_extraction(photo.id, "vision_model", {"findings": []}, "BOX",
                        drive_version="1")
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
    repo.add_extraction(photo.id, "vision_model", {"findings": []}, "BOX",
                        drive_version="1")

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

    repo.add_extraction(photo.id, "operator", {"findings": []}, "BOX",
                        operator_id="op-di")

    assert repo.pending_extraction(project.id) == [photo.id]


def test_the_spreadsheets_folder_is_not_a_joint(drive):
    """Matched by its stored id, so renaming it does not make it a joint."""
    root = drive.add_folder("Rig A")
    drive.add_folder("J17", root)
    out = drive.add_folder("Spreadsheets (renamed)", root)

    repo = InMemoryRepository()
    project = repo.create_project("Rig A", "HMF", drive_folder_id=root,
                                  output_drive_folder_id=out)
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
    assert photo.id in repo.photos          # the row is still there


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
    repo = InMemoryRepository()
    project = _project(repo, "no-such-folder")

    class Exploding(FakeDrive):
        def list_children(self, folder_id):
            raise PermissionError("service account cannot see this folder")

    result = reconcile_project(repo, Exploding(), project.id)

    assert result.error is not None
    assert "cannot see" in result.error
    assert repo.sync[project.id]["error"] is not None
