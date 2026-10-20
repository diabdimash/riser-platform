"""Projects: creating them, settings, members, and the config file import."""

import io
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import openpyxl
import pytest

from app import projects
from app.access import NotAMember as NotMember
from app.access import NotPermitted

from fakes import FakeDrive, InMemoryRepository
from fakes.config_file import config_file

ADMIN = "op-admin"
FOLDER_LINK = "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOp?usp=sharing"


@pytest.fixture
def repo():
    r = InMemoryRepository()
    r.operators.update({"admin@x.com": ADMIN, "ed@x.com": "op-ed", "boss@x.com": "op-boss"})
    r.add_system_admin("op-boss")
    return r


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def project(repo):
    p = repo.create_project("Rig A", "FTH", drive_folder_id="root-a", merit_site_id=None)
    repo.add_member(p.id, ADMIN, "admin")
    for short in ("PAR-33", "PAR-117"):
        repo.get_or_create_joint(p.id, short)
    return p


def _events(repo, event):
    return [e for e in repo.audit if e["event"] == event]


# ---------------------------------------------------------------------------
# The config file
# ---------------------------------------------------------------------------


def test_a_config_file_is_read_as_the_desktop_app_wrote_it():
    config = projects.read_config_file(config_file({"PAR-33": "2009-263", "PAR-117": "2009-347"}))

    assert config.riser_model == "FTH" and config.merit_site_id == "site-from-file"
    assert config.serials == {"PAR-33": "2009-263", "PAR-117": "2009-347"}


@pytest.mark.parametrize("content", [b"not a spreadsheet", None])
def test_a_file_without_a_dictionary_is_refused(content):
    if content is None:
        wb = openpyxl.Workbook()
        wb.active.append(["Riser Model", "FTH"])
        buf = io.BytesIO()
        wb.save(buf)
        content = buf.getvalue()
    with pytest.raises(ValueError):
        projects.read_config_file(content)


@pytest.fixture
def rig(repo, drive):
    """A project as it sits in Drive: joint folders, and its config file beside them."""
    root = drive.add_folder("Corcovado")
    for short in ("PAR-33", "PAR-117"):
        drive.add_folder(short, root)
    p = repo.create_project("Corcovado", "FTH", drive_folder_id=root)
    repo.add_member(p.id, ADMIN, "admin")
    for short in ("PAR-33", "PAR-117"):
        repo.get_or_create_joint(p.id, short)
    drive.add_file(
        "33_Corcovado_config.xlsx",
        root,
        content=config_file({"PAR-33": "2009-263", "PAR 117": "2009-347", "PAR-200": "2009-380"}),
    )
    return repo.get_project(p.id)


def _config_id(drive, project):
    return next(f.id for f in drive.list_children(project.drive_folder_id) if not f.is_folder)


def _serial(repo, project, short):
    return repo.find_joint(project.id, short).serial_number


def test_the_config_file_in_drive_fills_in_serials_and_the_site(repo, drive, rig):
    result = projects.sync_config(repo, drive, rig)

    assert result.read and result.file_name == "33_Corcovado_config.xlsx"
    # "PAR 117" in the file is joint PAR-117: matched, not a second joint.
    assert _serial(repo, rig, "PAR-33") == "2009-263"
    assert _serial(repo, rig, "PAR-117") == "2009-347"
    assert repo.find_joint(rig.id, "PAR-200") is None  # not in Drive: not invented
    assert repo.get_project(rig.id).merit_site_id == "site-from-file"
    [entry] = _events(repo, "project.serials_synced")
    assert entry["actor"] == "system" and len(entry["detail"]["changes"]) == 2


def test_an_unchanged_file_is_not_fetched_again(repo, drive, rig):
    projects.sync_config(repo, drive, rig)
    fetched = []
    download = drive.download
    drive.download = lambda file_id: fetched.append(file_id) or download(file_id)

    result = projects.sync_config(repo, drive, rig, force=True)

    assert not result.read and fetched == [] and result.serials_changed == []
    assert len(_events(repo, "project.serials_synced")) == 1


def test_a_new_version_of_the_file_is_read_and_applied(repo, drive, rig):
    projects.sync_config(repo, drive, rig)
    drive.replace_file(
        _config_id(drive, rig), content=config_file({"PAR-33": "2009-999"}), version="2"
    )

    result = projects.sync_config(repo, drive, rig, force=True)

    assert result.read and result.serials_changed == [("PAR-33", "2009-263", "2009-999")]
    assert _serial(repo, rig, "PAR-33") == "2009-999"


def test_a_joint_that_appears_later_gets_its_serial_without_a_fetch(repo, drive, rig):
    projects.sync_config(repo, drive, rig)
    repo.get_or_create_joint(rig.id, "PAR-200")  # its folder arrived since

    result = projects.sync_config(repo, drive, rig, force=True)

    assert not result.read and _serial(repo, rig, "PAR-200") == "2009-380"


def test_a_file_for_another_riser_model_is_not_used(repo, drive, rig):
    projects.sync_config(repo, drive, rig)
    drive.replace_file(
        _config_id(drive, rig), content=config_file({"PAR-33": "X"}, model="HMF"), version="2"
    )

    result = projects.sync_config(repo, drive, rig, force=True)

    assert "for a HMF project" in result.error
    assert _serial(repo, rig, "PAR-33") == "2009-263"  # the last good file stays in force


def test_two_config_files_are_refused(repo, drive, rig):
    drive.add_file("old_config.xlsx", rig.drive_folder_id, content=config_file({"PAR-33": "X"}))

    result = projects.sync_config(repo, drive, rig)

    assert "several config files" in result.error and _serial(repo, rig, "PAR-33") is None


def test_the_lock_file_excel_leaves_is_not_a_second_file(repo, drive, rig):
    drive.add_file("~$33_Corcovado_config.xlsx", rig.drive_folder_id, content=b"lock")
    assert projects.sync_config(repo, drive, rig).error is None


def test_a_removed_file_is_reported_and_its_serials_kept(repo, drive, rig):
    projects.sync_config(repo, drive, rig)
    drive.remove_file(_config_id(drive, rig))

    result = projects.sync_config(repo, drive, rig, force=True)

    assert "no longer in the project's Drive folder" in result.error
    assert _serial(repo, rig, "PAR-33") == "2009-263"


def test_pages_opening_within_a_minute_ask_drive_once(repo, drive, rig):
    projects.sync_config(repo, drive, rig)
    asked = []
    list_children = drive.list_children
    drive.list_children = lambda folder: asked.append(folder) or list_children(folder)

    projects.sync_config(repo, drive, rig)  # another page, moments later
    assert asked == []

    projects.sync_config(repo, drive, rig, force=True)  # an upload always asks
    assert len(asked) == 1

    stale = replace(
        repo.get_project_config(rig.id), checked_at=datetime.now(UTC) - timedelta(minutes=2)
    )
    repo.save_project_config(stale)
    projects.sync_config(repo, drive, rig)  # a minute on: asked again
    assert len(asked) == 2


def test_a_problem_clears_once_it_is_fixed(repo, drive, rig):
    extra = drive.add_file("old_config.xlsx", rig.drive_folder_id, content=b"x")
    assert "several config files" in projects.sync_config(repo, drive, rig).error

    drive.remove_file(extra)  # the same file as before, its version unchanged
    result = projects.sync_config(repo, drive, rig, force=True)

    assert result.error is None and _serial(repo, rig, "PAR-33") == "2009-263"


def test_two_pages_opening_together_record_the_change_once(repo, drive, rig):
    list_children = drive.list_children

    def slow(folder):
        time.sleep(0.05)
        return list_children(folder)

    drive.list_children = slow
    threads = [
        threading.Thread(target=projects.sync_config, args=(repo, drive, rig)) for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(_events(repo, "project.serials_synced")) == 1


def test_a_different_merit_site_is_shown_not_switched_to(repo, drive, rig):
    projects.set_merit_site(repo, rig.id, "site-in-use", ADMIN)

    projects.sync_config(repo, drive, rig)

    assert repo.get_project(rig.id).merit_site_id == "site-in-use"
    assert projects.config_status(repo, rig.id, ADMIN)["site_differs"]
    projects.use_config_site(repo, rig.id, ADMIN)
    assert repo.get_project(rig.id).merit_site_id == "site-from-file"


def test_the_status_says_which_entries_wait_for_their_folder(repo, drive, rig):
    projects.sync_config(repo, drive, rig)
    status = projects.config_status(repo, rig.id, ADMIN)
    assert (status["entries"], status["matched"], status["waiting"]) == (3, 2, ["PAR-200"])


def test_anyone_in_the_project_may_cause_a_check_but_not_a_stranger(repo, drive, rig):
    repo.add_member(rig.id, "op-ed", "viewer")
    assert projects.check_config(repo, drive, rig.id, "op-ed").read
    with pytest.raises(NotMember):
        projects.check_config(repo, drive, rig.id, "op-stranger")


# ---------------------------------------------------------------------------
# Settings and members
# ---------------------------------------------------------------------------


def test_autonomy_changes_are_recorded(repo, project):
    projects.set_autonomy(repo, project.id, "autonomous", ADMIN)
    projects.set_autonomy(repo, project.id, "autonomous", ADMIN)  # no change: nothing recorded

    assert repo.get_project(project.id).autonomy == "autonomous"
    [entry] = _events(repo, "project.autonomy_set")
    assert entry["detail"] == {"autonomy": "autonomous", "previous": "assisted"}
    with pytest.raises(ValueError):
        projects.set_autonomy(repo, project.id, "reckless", ADMIN)


def test_members_are_added_by_email_and_their_role_changed(repo, project):
    projects.assign_role(repo, project.id, ADMIN, "ED@x.com ", "editor")
    projects.assign_role(repo, project.id, ADMIN, "ed@x.com", "reviewer")

    assert repo.member_role(project.id, "op-ed") == "reviewer"
    roles = {m["email"]: m["role"] for m in projects.members(repo, project.id, ADMIN)}
    assert roles == {"admin@x.com": "admin", "ed@x.com": "reviewer"}


def test_someone_who_never_signed_in_cannot_be_added_yet(repo, project):
    with pytest.raises(ValueError, match="sign in once"):
        projects.assign_role(repo, project.id, ADMIN, "new@x.com", "viewer")


def test_the_last_admin_can_be_neither_demoted_nor_removed(repo, project):
    with pytest.raises(ValueError, match="at least one project admin"):
        projects.assign_role(repo, project.id, ADMIN, "admin@x.com", "viewer")
    with pytest.raises(ValueError, match="at least one project admin"):
        projects.remove_member(repo, project.id, ADMIN, ADMIN)

    projects.assign_role(repo, project.id, ADMIN, "ed@x.com", "admin")
    projects.remove_member(repo, project.id, "op-ed", ADMIN)  # another admin now exists
    assert repo.member_role(project.id, ADMIN) is None
    assert _events(repo, "project.member_removed")


# ---------------------------------------------------------------------------
# New project
# ---------------------------------------------------------------------------


def _drive_with_joints(drive):
    root = drive.add_folder("Rig B")
    drive.add_folder("PAR-1", root)
    drive.add_file("rig_b_config.xlsx", root, content=config_file({"PAR-1": "S-1"}))
    return root


def test_a_system_admin_creates_a_project_and_becomes_its_admin(repo, drive):
    root = _drive_with_joints(drive)

    project = projects.create_project(
        repo, drive, "op-boss", " Rig B ", "fth", f"https://drive.google.com/drive/folders/{root}"
    )

    assert (project.name, project.riser_model, project.drive_folder_id) == ("Rig B", "FTH", root)
    # Its config file is read at once; each joint takes its serial as the
    # first pass discovers it.
    assert repo.get_project_config(project.id).serials == {"PAR-1": "S-1"}
    repo.get_or_create_joint(project.id, "PAR-1")
    projects.sync_config(repo, drive, project, force=True)  # as the pass does
    assert repo.find_joint(project.id, "PAR-1").serial_number == "S-1"
    assert repo.member_role(project.id, "op-boss") == "admin"
    assert _events(repo, "project.created")[0]["operator_id"] == "op-boss"


def test_only_a_system_admin_creates_projects(repo, drive):
    root = _drive_with_joints(drive)
    with pytest.raises(NotPermitted):
        projects.create_project(repo, drive, ADMIN, "Rig B", "FTH", root)


def test_a_folder_nobody_can_see_is_refused(repo, drive):
    empty = drive.add_folder("Not shared")
    with pytest.raises(ValueError, match="Nothing is visible"):
        projects.create_project(repo, drive, "op-boss", "Rig B", "FTH", empty)
    assert not repo.projects


def test_a_folder_already_in_a_project_is_refused(repo, drive, project):
    with pytest.raises(ValueError, match="already belongs"):
        projects.create_project(repo, drive, "op-boss", "Again", "FTH", project.drive_folder_id)


@pytest.mark.parametrize(
    "pasted, expected",
    [
        (FOLDER_LINK, "1AbCdEfGhIjKlMnOp"),
        ("https://drive.google.com/drive/u/0/folders/1AbCdEfGhIjKlMnOp", "1AbCdEfGhIjKlMnOp"),
        ("  1AbCdEfGhIjKlMnOp ", "1AbCdEfGhIjKlMnOp"),
    ],
)
def test_a_folder_is_taken_from_its_link_or_its_id(pasted, expected):
    assert projects.folder_id_from(pasted) == expected


def test_something_that_is_not_a_folder_is_refused():
    with pytest.raises(ValueError):
        projects.folder_id_from("G:\\Shared drives\\Test")


# ---------------------------------------------------------------------------
# Completing a project
# ---------------------------------------------------------------------------


def test_a_completed_project_stays_readable_and_out_of_the_pass(repo, project):
    projects.complete_project(repo, project.id, ADMIN)

    assert repo.get_project(project.id).completed_at is not None  # still there to read
    assert project.id not in [p.id for p in repo.list_active_projects()]
    assert _events(repo, "project.completed")

    projects.reopen_project(repo, project.id, ADMIN)
    assert repo.get_project(project.id).completed_at is None
    assert project.id in [p.id for p in repo.list_active_projects()]
    assert _events(repo, "project.reopened")


def test_only_a_project_admin_completes_a_project(repo, project):
    repo.add_member(project.id, "op-ed", "editor")
    with pytest.raises(NotPermitted):
        projects.complete_project(repo, project.id, "op-ed")


def test_the_projects_summary_counts_each_projects_joints(repo, project):
    [summary] = projects.project_summaries(repo, ADMIN)
    assert summary["joints"] == 2 and summary["counts"]["no_photos"] == 2
    assert summary["role"] == "admin" and summary["attention"] == 0


def test_each_side_has_the_stage_its_joint_is_at():
    from app.inspection.joint import side_stages

    row = {"status": "approved", "sheet_types": ["BOX"], "photo_types": ["BOX", "PIN"], "photos": 4}
    assert side_stages(row) == {"box": "approved", "pin": "read"}
    row = {**row, "status": "sheets_ready"}
    assert side_stages(row)["box"] == "sheets"
    assert side_stages({**row, "status": "uploaded"}) == {"box": "uploaded", "pin": "uploaded"}
    nothing = {"status": "found", "sheet_types": [], "photo_types": [], "photos": 2}
    assert side_stages(nothing) == {"box": "photos", "pin": "photos"}
