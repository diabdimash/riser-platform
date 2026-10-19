"""Projects: creating them, settings, members, and the config file import."""

import io

import openpyxl
import pytest

from app import projects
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


def test_an_import_shows_what_it_would_change_and_changes_nothing(repo, project):
    joint = repo.find_joint(project.id, "PAR-33")
    repo.set_joint_serial(joint.id, "OLD-1")
    config = projects.read_config_file(
        config_file({"PAR-33": "2009-263", "PAR 117": "2009-347", "PAR-200": "2009-380"})
    )

    plan = projects.plan_import(repo, project.id, ADMIN, config)

    # "PAR 117" is how a person writes PAR-117: matched, not a second joint.
    assert plan.serials == {"PAR-33": "2009-263", "PAR-117": "2009-347", "PAR-200": "2009-380"}
    assert plan.changed == [("PAR-33", "OLD-1", "2009-263"), ("PAR-117", None, "2009-347")]
    assert plan.new_joints == ["PAR-200"]
    assert plan.merit_site_id == "site-from-file" and plan.model_mismatch is None
    assert repo.find_joint(project.id, "PAR-33").serial_number == "OLD-1"


def test_a_file_for_another_riser_model_is_flagged(repo, project):
    config = projects.read_config_file(config_file({"PAR-33": "1"}, model="HMF"))
    assert projects.plan_import(repo, project.id, ADMIN, config).model_mismatch == "HMF"


def test_importing_saves_serials_and_the_site_together(repo, project):
    count = projects.import_config(
        repo, project.id, ADMIN, {"PAR-33": "2009-263", "PAR-200": "2009-380"}, "site-9"
    )

    assert count == 2
    assert repo.find_joint(project.id, "PAR-33").serial_number == "2009-263"
    assert repo.find_joint(project.id, "PAR-200").serial_number == "2009-380"
    assert repo.get_project(project.id).merit_site_id == "site-9"
    assert _events(repo, "project.serials_imported") and _events(repo, "project.merit_site_set")


def test_a_bad_import_saves_nothing_at_all(repo, project):
    with pytest.raises(ValueError):
        projects.import_config(repo, project.id, ADMIN, {"PAR-33": "1", "PAR-117": " "}, "site-9")
    assert repo.find_joint(project.id, "PAR-33").serial_number is None
    assert repo.get_project(project.id).merit_site_id is None


def test_only_a_project_admin_imports(repo, project):
    repo.add_member(project.id, "op-ed", "editor")
    with pytest.raises(NotPermitted):
        projects.import_config(repo, project.id, "op-ed", {"PAR-33": "1"})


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
    return root


def test_a_system_admin_creates_a_project_and_becomes_its_admin(repo, drive):
    root = _drive_with_joints(drive)

    project = projects.create_project(
        repo, drive, "op-boss", " Rig B ", "fth", f"https://drive.google.com/drive/folders/{root}"
    )

    assert (project.name, project.riser_model, project.drive_folder_id) == ("Rig B", "FTH", root)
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
