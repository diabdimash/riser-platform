"""Walking folders in batches, two folders with one number, and numbers
freed by joints taken out of the project.

A project's first walk lists its joint folders fifty to a request rather
than one by one: a project of a thousand joints is twenty-one requests, not
a thousand and one. A folder whose name another folder already has is not
a second joint: the joint keeps the folder it had, and says there is more
than one. A joint taken out of the project frees its number for a new
folder of that name.
"""

import pytest

from app.drive_sync import reconcile_project
from app.inspection.joint import joint_flags
from app.inspection.review import review_queue
from app.projects import remove_joint

from fakes import FakeDrive, InMemoryRepository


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
    return p


def _row(repo, project, short):
    return next(r for r in review_queue(repo, project.id, "op-admin") if r["short_number"] == short)


# ---------------------------------------------------------------------------
# Fifty folders to a request
# ---------------------------------------------------------------------------


def test_a_first_walk_lists_joint_folders_fifty_at_a_time(repo, drive, project):
    for n in range(120):
        drive.add_file("box.jpg", drive.add_folder(f"J{n}", project.drive_folder_id))
    drive.listings = 0

    result = reconcile_project(repo, drive, project.id)

    assert result.joints_discovered == 120 and result.photos_discovered == 120
    assert drive.listings == 1 + 3  # the project's folder, then 50 + 50 + 20


def test_folders_linked_in_a_later_pass_are_listed_together(repo, drive, project):
    """A folder moved in whole: the change stream says nothing about what is
    inside, so it is listed, and every such folder in one request."""
    reconcile_project(repo, drive, project.id)
    elsewhere = drive.add_folder("Elsewhere")
    for n in range(3):
        folder = drive.add_folder(f"J{n}", elsewhere)
        drive.add_file("box.jpg", folder)
        drive.move_file(folder, project.drive_folder_id)
    drive.listings = 0

    result = reconcile_project(repo, drive, project.id)

    assert result.photos_discovered == 3
    assert drive.listings == 1 + 1


# ---------------------------------------------------------------------------
# Two folders, one number
# ---------------------------------------------------------------------------


def test_a_second_folder_with_a_joints_number_is_flagged_not_merged(repo, drive, project):
    first = drive.add_folder("J17", project.drive_folder_id)
    drive.add_file("box.jpg", first)
    reconcile_project(repo, drive, project.id)
    joint = repo.find_joint(project.id, "J17")

    second = drive.add_folder("J17", project.drive_folder_id)
    drive.add_file("pin.jpg", second)
    reconcile_project(repo, drive, project.id)

    kept = repo.find_joint(project.id, "J17")
    assert kept.id == joint.id and kept.drive_folder_id == first
    assert [p.filename for p in repo.photos_for(joint.id)] == ["box.jpg"]
    assert kept.folder_twins == 1
    [flag] = [f for f in joint_flags(_row(repo, project, "J17")) if f.key == "two_folders"]
    assert flag.label == "2 folders named J17"

    # Sorted out in Drive: the flag goes.
    drive.rename_file(second, "J18")
    reconcile_project(repo, drive, project.id)
    assert repo.find_joint(project.id, "J17").folder_twins == 0


def test_two_folders_with_one_number_on_a_first_walk_make_one_joint(repo, drive, project):
    for name in ("box.jpg", "pin.jpg"):
        drive.add_file(name, drive.add_folder("J17", project.drive_folder_id))

    reconcile_project(repo, drive, project.id)

    [joint] = repo.list_joints(project.id)
    assert joint.folder_twins == 1
    assert len(repo.photos_for(joint.id)) == 1


# ---------------------------------------------------------------------------
# A joint taken out frees its number
# ---------------------------------------------------------------------------


def _removed(repo, drive, project):
    folder = drive.add_folder("J17", project.drive_folder_id)
    drive.add_file("box.jpg", folder)
    reconcile_project(repo, drive, project.id)
    old = repo.find_joint(project.id, "J17")
    drive.trash_file(folder)
    reconcile_project(repo, drive, project.id)
    remove_joint(repo, project.id, "J17", "op-admin")
    return old, folder


def test_a_new_folder_takes_the_number_of_a_joint_taken_out(repo, drive, project):
    old, _ = _removed(repo, drive, project)

    drive.add_file("pin.jpg", drive.add_folder("J17", project.drive_folder_id))
    reconcile_project(repo, drive, project.id)

    new = repo.find_joint(project.id, "J17")
    assert new is not None and new.id != old.id
    assert [p.filename for p in repo.photos_for(new.id)] == ["pin.jpg"]
    assert repo.get_joint(old.id).removed  # kept, with its history


def test_a_folder_coming_back_after_its_number_was_taken_stays_out(repo, drive, project):
    """Its number is another joint's now: bringing it back would be two
    joints with one number. It stays out, and the folder counts as another
    folder of that number."""
    old, folder = _removed(repo, drive, project)
    drive.add_file("pin.jpg", drive.add_folder("J17", project.drive_folder_id))
    reconcile_project(repo, drive, project.id)

    drive.trash_file(folder, trashed=False)
    reconcile_project(repo, drive, project.id)

    assert repo.get_joint(old.id).removed
    assert repo.find_joint(project.id, "J17").folder_twins == 1
