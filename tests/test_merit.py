"""Tests for approval and the upload to Merit.

Upload is the one step this system cannot take back (ADR-0009), so these
tests mostly check what does *not* happen: nothing sent for a joint that is
unapproved, incomplete, unmatched or edited by hand; no second inspection
created by a retry; no inspection in Merit that the record does not name.

Generation is driven through the real unattended pass, and payloads through
the real ``build_merit_payload``, so the Merit fake is the only stand-in.
"""

import json

import pytest
from fastapi.testclient import TestClient

from app.deps import get_authenticator, get_drive, get_extractor, get_merit, get_repository
from app.inspection.corrections import save_findings
from app.inspection.joint import JointRecord
from app.inspection.sheets import generate_sheets
from app.main import app
from app.merit import (
    ApprovalRefused,
    UploadFailed,
    UploadRefused,
    approve_joint,
    upload_joint,
)
from app.projects import set_serials
from app.repository import UploadInProgress
from app.worker.run import run_project
from lib.merit.client import MeritAPIError

from fakes import FakeAuthenticator, FakeDrive, FakeMerit, InMemoryRepository
from fakes.photos import SHORT, WIDTH, ByWidth, photograph, png, reading

DI = "op-di"
SITE = "site-1"
SERIAL = "112991355-0151111"
RISER = "riser-17"


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def repo():
    return InMemoryRepository()


@pytest.fixture
def merit():
    return FakeMerit(risers={SERIAL: RISER})


def _ready_project(repo, drive, autonomy="assisted", site=SITE, serial=SERIAL):
    """A project with one joint photographed, read and its sheets generated."""
    root = drive.add_folder("Rig A")
    project = repo.create_project(
        "Rig A", "HMF", autonomy=autonomy, drive_folder_id=root, merit_site_id=site
    )
    repo.add_member(project.id, DI, "admin")
    if serial:
        repo.set_joint_serial(repo.get_or_create_joint(project.id, SHORT).id, serial)
    photograph(drive, project)
    run_project(repo, drive, ByWidth(), project.id)
    return repo.get_project(project.id)


def _joint(repo, project):
    return repo.get_or_create_joint(project.id, SHORT)


def _reviewed(repo, project):
    """What an operator looking at the joint right now would be approving."""
    current = JointRecord(repo, _joint(repo, project)).sheets
    return {t: s.content_hash for t, s in current.items()}


def _approve(repo, project):
    return approve_joint(repo, project.id, SHORT, DI, _reviewed(repo, project))


def _events(repo, prefix):
    return [e["event"] for e in repo.audit if e["event"].startswith(prefix)]


# ---------------------------------------------------------------------------
# The ordinary upload
# ---------------------------------------------------------------------------


def test_an_approved_joint_is_uploaded_and_recorded(repo, drive, merit):
    project = _ready_project(repo, drive)
    _approve(repo, project)

    record = upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)

    assert record.status == "saved"
    assert merit.created == [record.inspection_id]
    assert len(merit.saved) == 1
    assert record.riser_id == RISER
    assert record.uploaded_by == DI
    assert _events(repo, "merit.") == [
        "merit.upload_started",
        "merit.inspection_created",
        "merit.uploaded",
    ]


def test_the_record_says_exactly_what_merit_received(repo, drive, merit):
    """ADR-0008's third question, answered without asking Merit."""
    project = _ready_project(repo, drive)
    _approve(repo, project)

    record = upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)

    assert record.payload == merit.saved[0]
    sent = {s["type"]: s["content_hash"] for s in record.sheets}
    assert sent == _reviewed(repo, project)


def test_what_is_sent_is_read_from_the_approved_files(repo, drive, merit):
    """The canned readings put every component at condition 3; that number
    has to survive the round trip through the xlsx and into Merit's fields."""
    project = _ready_project(repo, drive)
    _approve(repo, project)

    upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)

    inspection = merit.saved[0]["data"]["inspection"]
    kill = inspection["components"]["box"]["subComponents"]["killLine"]
    assert kill["condition"] == {"id": "3"}
    assert inspection["action"] == "create"
    assert "isNew" not in inspection


# ---------------------------------------------------------------------------
# Refusals — nothing reaches Merit
# ---------------------------------------------------------------------------


def _nothing_sent(repo, project, merit):
    assert merit.created == []
    assert merit.saved == []
    assert repo.merit_uploads_for(_joint(repo, project).id) == []


def test_an_unapproved_joint_is_not_uploaded(repo, drive, merit):
    project = _ready_project(repo, drive)

    with pytest.raises(UploadRefused, match="not approved"):
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)
    _nothing_sent(repo, project, merit)


def test_a_project_without_a_merit_site_uploads_nothing(repo, drive, merit):
    project = _ready_project(repo, drive, site=None)
    _approve(repo, project)

    with pytest.raises(UploadRefused, match="Merit site"):
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)
    _nothing_sent(repo, project, merit)


def test_a_joint_without_a_serial_is_not_uploaded(repo, drive, merit):
    project = _ready_project(repo, drive, serial=None)
    _approve(repo, project)

    with pytest.raises(UploadRefused, match="serial"):
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)
    _nothing_sent(repo, project, merit)


def test_a_serial_merit_does_not_know_is_not_uploaded(repo, drive):
    merit = FakeMerit(risers={"some-other-serial": "riser-x"})
    project = _ready_project(repo, drive)
    _approve(repo, project)

    with pytest.raises(UploadRefused, match="not a riser"):
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)
    _nothing_sent(repo, project, merit)


def test_a_sheet_edited_by_hand_in_drive_is_not_uploaded(repo, drive, merit):
    """If the file no longer matches its hash, uploading it would make the
    record's claim about what was sent untrue (ADR-0011)."""
    project = _ready_project(repo, drive)
    _approve(repo, project)
    box = JointRecord(repo, _joint(repo, project)).sheets["BOX"]
    drive.replace_file(box.drive_file_id, content=b"edited by hand")

    with pytest.raises(UploadRefused, match="edited in Drive"):
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)
    _nothing_sent(repo, project, merit)


def test_an_incomplete_joint_cannot_be_approved_or_uploaded(repo, drive, merit):
    root = drive.add_folder("Rig A")
    project = repo.create_project("Rig A", "HMF", drive_folder_id=root, merit_site_id=SITE)
    repo.add_member(project.id, DI, "admin")
    repo.set_joint_serial(repo.get_or_create_joint(project.id, SHORT).id, SERIAL)
    photograph(drive, project, types=("BOX", "PIN"))
    run_project(repo, drive, ByWidth(), project.id)
    generate_sheets(repo, project.id, SHORT, drive=drive)  # BOX + PIN only

    with pytest.raises(ApprovalRefused, match="MAIN_TUBE"):
        approve_joint(repo, project.id, SHORT, DI, _reviewed(repo, project))
    with pytest.raises(UploadRefused, match="MAIN_TUBE"):
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)
    assert merit.created == []


def test_a_second_photo_after_approval_stops_the_upload(repo, drive, merit):
    """Approved, then a second BOX photo lands in the folder: which counts is
    a person's choice, and nothing goes to Merit until it is made. One rule
    for approving and for uploading."""
    project = _ready_project(repo, drive)
    _approve(repo, project)
    folder = drive.find_folder(project.drive_folder_id, SHORT)
    drive.add_file("box_again.png", folder, content=png(WIDTH["BOX"]))
    run_project(repo, drive, ByWidth(), project.id)

    with pytest.raises(UploadRefused, match="Two photos"):
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)
    assert merit.created == []


# ---------------------------------------------------------------------------
# Approval is of what was reviewed
# ---------------------------------------------------------------------------


def test_approval_names_the_sheets_the_operator_reviewed(repo, drive, merit):
    """The worker can regenerate a joint while someone is looking at it.
    Approving "whatever is newest" would approve sheets nobody saw."""
    project = _ready_project(repo, drive)
    seen = _reviewed(repo, project)

    save_findings(
        repo,
        project.id,
        SHORT,
        "BOX",
        json.loads(reading("BOX", condition=5)),
        DI,
        _current_id(repo, project, "BOX"),
    )
    run_project(repo, drive, ByWidth(), project.id)  # regenerates

    # Every sheet is rebuilt, and xlsx bytes are not reproducible (ADR-0011),
    # so all three differ from what was reviewed — not only the edited BOX.
    with pytest.raises(ApprovalRefused, match="changed since"):
        approve_joint(repo, project.id, SHORT, DI, seen)
    current = JointRecord(repo, _joint(repo, project)).sheets
    assert all(s.approved_at is None for s in current.values())


def test_a_regenerated_joint_needs_approving_again(repo, drive, merit):
    project = _ready_project(repo, drive)
    _approve(repo, project)

    save_findings(
        repo,
        project.id,
        SHORT,
        "BOX",
        json.loads(reading("BOX", condition=5)),
        DI,
        _current_id(repo, project, "BOX"),
    )
    run_project(repo, drive, ByWidth(), project.id)

    with pytest.raises(UploadRefused, match="not approved"):
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)


# ---------------------------------------------------------------------------
# No duplicates, no orphans nobody knows about
# ---------------------------------------------------------------------------


def test_a_second_upload_is_refused_unless_forced(repo, drive, merit):
    project = _ready_project(repo, drive)
    _approve(repo, project)
    upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)

    with pytest.raises(UploadRefused, match="Already uploaded"):
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)
    assert len(merit.created) == 1

    again = upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI, force=True)
    assert again.status == "saved"
    assert len(merit.created) == 2


def test_a_failed_save_records_the_inspection_it_left_behind(repo, drive, merit):
    project = _ready_project(repo, drive)
    _approve(repo, project)
    merit.fail_save = MeritAPIError("HTTP 500", status_code=500)

    with pytest.raises(UploadFailed) as failed:
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)

    [record] = repo.merit_uploads_for(_joint(repo, project).id)
    assert record.status == "failed"
    assert record.inspection_id == merit.created[0] == failed.value.inspection_id
    assert "HTTP 500" in record.error
    assert record.payload is not None  # what we tried to send
    assert "merit.upload_failed" in _events(repo, "merit.")


def test_a_failure_before_merit_created_anything_names_no_inspection(repo, drive, merit):
    project = _ready_project(repo, drive)
    _approve(repo, project)
    merit.fail_create = MeritAPIError("HTTP 500", status_code=500)

    with pytest.raises(UploadFailed) as failed:
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)

    assert failed.value.inspection_id is None
    [record] = repo.merit_uploads_for(_joint(repo, project).id)
    assert record.status == "failed" and record.inspection_id is None


def test_a_riser_merit_has_tagged_as_another_model_is_caught(repo, drive):
    """The payload builder's own check, reached through the real path. It
    can only run once Merit has handed over a template, so the blank
    inspection it leaves is recorded."""
    merit = FakeMerit(risers={SERIAL: RISER}, riser_type=2)  # FT-H
    project = _ready_project(repo, drive)  # HMF
    _approve(repo, project)

    with pytest.raises(UploadFailed, match="riserType"):
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)
    assert merit.saved == []
    [record] = repo.merit_uploads_for(_joint(repo, project).id)
    assert record.inspection_id == merit.created[0]


def test_an_operator_may_retry_a_failure(repo, drive, merit):
    """A failure is a known outcome, so it does not need forcing."""
    project = _ready_project(repo, drive)
    _approve(repo, project)
    merit.fail_save = MeritAPIError("HTTP 500", status_code=500)
    with pytest.raises(UploadFailed):
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)

    merit.fail_save = None
    record = upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)
    assert record.status == "saved"


def test_an_attempt_that_never_reported_back_blocks_until_forced(repo, drive, merit):
    """A crash mid-upload: Merit may or may not have the inspection. Guessing
    either way is wrong, so a person checks and then decides."""
    project = _ready_project(repo, drive)
    _approve(repo, project)
    joint = _joint(repo, project)
    crashed = repo.start_merit_upload(joint.id, RISER, [], DI)
    repo.set_merit_inspection(crashed.id, "insp-from-before-the-crash")

    with pytest.raises(UploadRefused, match="never reported back"):
        upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI)
    assert merit.created == []

    record = upload_joint(repo, drive, merit, project.id, SHORT, operator_id=DI, force=True)
    statuses = {u.id: u.status for u in repo.merit_uploads_for(joint.id)}
    assert statuses == {crashed.id: "abandoned", record.id: "saved"}
    assert "merit.upload_abandoned" in _events(repo, "merit.")


def test_only_one_attempt_can_be_in_flight(repo):
    """Mirrors the partial unique index two simultaneous clicks run into."""
    project = repo.create_project("Rig A", "HMF")
    joint = repo.get_or_create_joint(project.id, SHORT)
    repo.start_merit_upload(joint.id, RISER, [])

    with pytest.raises(UploadInProgress):
        repo.start_merit_upload(joint.id, RISER, [])


# ---------------------------------------------------------------------------
# The unattended pass
# ---------------------------------------------------------------------------


def test_an_autonomous_project_goes_all_the_way_to_merit(repo, drive, merit):
    root = drive.add_folder("Rig A")
    project = repo.create_project(
        "Rig A", "HMF", autonomy="autonomous", drive_folder_id=root, merit_site_id=SITE
    )
    repo.set_joint_serial(repo.get_or_create_joint(project.id, SHORT).id, SERIAL)
    photograph(drive, project)

    run = run_project(repo, drive, ByWidth(), project.id, merit=merit)

    assert run.approved == 1 and run.uploaded == 1
    [record] = repo.merit_uploads_for(_joint(repo, project).id)
    assert record.status == "saved"
    assert record.uploaded_by is None  # the system did it
    uploaded = [e for e in repo.audit if e["event"] == "merit.uploaded"]
    assert uploaded[0]["actor"] == "system"


def test_an_assisted_project_uploads_once_an_operator_approves(repo, drive, merit):
    project = _ready_project(repo, drive)

    first = run_project(repo, drive, ByWidth(), project.id, merit=merit)
    assert first.uploaded == 0 and merit.created == []

    _approve(repo, project)
    second = run_project(repo, drive, ByWidth(), project.id, merit=merit)
    assert second.uploaded == 1


def test_the_pass_does_not_retry_a_failed_upload(repo, drive, merit):
    """Each retry could leave another blank inspection in Merit."""
    project = _ready_project(repo, drive)
    _approve(repo, project)
    merit.fail_save = MeritAPIError("HTTP 500", status_code=500)

    first = run_project(repo, drive, ByWidth(), project.id, merit=merit)
    assert first.upload_failures == 1

    merit.fail_save = None
    second = run_project(repo, drive, ByWidth(), project.id, merit=merit)
    assert second.uploaded == 0
    assert len(merit.created) == 1


def test_the_site_is_looked_up_once_per_pass(repo, drive):
    merit = FakeMerit(risers={SERIAL: RISER, "SER-18": "riser-18"})
    project = _ready_project(repo, drive)
    repo.set_joint_serial(repo.get_or_create_joint(project.id, "J18").id, "SER-18")
    photograph(drive, project, short="J18")
    run_project(repo, drive, ByWidth(), project.id)
    _approve(repo, project)
    j18 = JointRecord(repo, repo.get_or_create_joint(project.id, "J18")).sheets
    approve_joint(repo, project.id, "J18", DI, {t: s.content_hash for t, s in j18.items()})

    run = run_project(repo, drive, ByWidth(), project.id, merit=merit)

    assert run.uploaded == 2
    assert merit.lookups == 1


def test_a_missing_serial_is_reported_and_picked_up_once_fixed(repo, drive, merit):
    project = _ready_project(repo, drive, serial=None)
    _approve(repo, project)

    first = run_project(repo, drive, ByWidth(), project.id, merit=merit)
    assert first.uploaded == 0
    assert any("serial" in e for e in first.errors)
    assert merit.created == []

    set_serials(repo, project.id, {SHORT: SERIAL}, DI)
    second = run_project(repo, drive, ByWidth(), project.id, merit=merit)
    assert second.uploaded == 1


def test_without_merit_configured_the_pass_still_runs(repo, drive):
    project = _ready_project(repo, drive)
    _approve(repo, project)

    run = run_project(repo, drive, ByWidth(), project.id, merit=None)

    assert run.errors == [] and run.uploaded == 0


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_importing_serials_is_recorded(repo, drive):
    project = _ready_project(repo, drive, serial=None)

    set_serials(repo, project.id, {SHORT: SERIAL, "J99": "SER-99"}, DI)

    assert _joint(repo, project).serial_number == SERIAL
    [entry] = [e for e in repo.audit if e["event"] == "project.serials_imported"]
    assert entry["operator_id"] == DI and entry["detail"]["count"] == 2


def test_a_blank_serial_is_rejected_whole(repo, drive):
    project = _ready_project(repo, drive, serial=None)

    with pytest.raises(ValueError):
        set_serials(repo, project.id, {SHORT: SERIAL, "J99": " "}, DI)
    assert _joint(repo, project).serial_number is None


# ---------------------------------------------------------------------------
# Over HTTP
# ---------------------------------------------------------------------------


@pytest.fixture
def client(repo, drive, merit):
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_drive] = lambda: drive
    app.dependency_overrides[get_extractor] = lambda: ByWidth()
    app.dependency_overrides[get_merit] = lambda: merit
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    yield TestClient(app, headers={"Authorization": f"Bearer {DI}"})
    app.dependency_overrides.clear()


def test_approve_then_upload_over_http(client, repo, drive, merit):
    project = _ready_project(repo, drive)
    base = f"/api/projects/{project.id}/joints/{SHORT}"

    assert client.post(f"{base}/merit-upload").status_code == 409  # unapproved
    assert client.post(f"{base}/approve", json=_reviewed(repo, project)).json() == {"approved": 3}

    r = client.post(f"{base}/merit-upload")
    assert r.status_code == 200
    assert r.json()["status"] == "saved"
    assert client.post(f"{base}/merit-upload").status_code == 409  # again
    assert client.post(f"{base}/merit-upload?force=true").status_code == 200

    history = client.get(f"{base}/history").json()
    assert [u["status"] for u in history["merit_uploads"]] == ["saved", "saved"]
    assert all(u["has_payload"] for u in history["merit_uploads"])
    assert all(s["approved_by"] == DI for s in history["sheets"])


def test_a_stale_approval_is_a_conflict(client, repo, drive):
    project = _ready_project(repo, drive)
    stale = {t: "0" * 64 for t in _reviewed(repo, project)}

    r = client.post(f"/api/projects/{project.id}/joints/{SHORT}/approve", json=stale)
    assert r.status_code == 409


def test_a_failed_upload_names_what_it_left_behind(client, repo, drive, merit):
    project = _ready_project(repo, drive)
    _approve(repo, project)
    merit.fail_save = MeritAPIError("HTTP 500", status_code=500)

    r = client.post(f"/api/projects/{project.id}/joints/{SHORT}/merit-upload")

    assert r.status_code == 502
    assert r.json()["detail"]["inspection_id"] == merit.created[0]


def test_a_stranger_cannot_upload_and_merit_is_never_asked(client, repo, drive, merit):
    project = _ready_project(repo, drive)
    _approve(repo, project)

    r = client.post(
        f"/api/projects/{project.id}/joints/{SHORT}/merit-upload",
        headers={"Authorization": "Bearer op-stranger"},
    )

    assert r.status_code == 404
    assert merit.lookups == 0 and merit.created == []


def test_site_and_serials_over_http(client, repo, drive):
    project = _ready_project(repo, drive, site=None, serial=None)

    assert (
        client.put(f"/api/projects/{project.id}/merit-site", json={"site_id": "site-9"}).status_code
        == 200
    )
    assert client.put(f"/api/projects/{project.id}/serials", json={SHORT: SERIAL}).json() == {
        "imported": 1
    }
    assert repo.get_project(project.id).merit_site_id == "site-9"

    [row] = client.get(f"/api/projects/{project.id}/queue").json()["joints"]
    assert row["serial_number"] == SERIAL
    assert row["approved"] is False and row["merit_status"] is None


def _current_id(repo, project, photo_type):
    """The version a correction is made against: the current one."""
    from app.inspection.joint import normalise_photo_type

    joint = repo.find_joint(project.id, SHORT)
    return repo.latest_extractions(joint.id)[normalise_photo_type(photo_type)].id


def test_without_merit_configured_the_api_says_so_after_checking_access(client, repo, drive):
    project = _ready_project(repo, drive)
    _approve(repo, project)
    app.dependency_overrides[get_merit] = lambda: None
    url = f"/api/projects/{project.id}/joints/{SHORT}/merit-upload"

    assert client.post(url).status_code == 503
    # A stranger learns nothing, not even how this server is set up.
    assert client.post(url, headers={"Authorization": "Bearer op-stranger"}).status_code == 404


def test_an_upload_takes_the_serial_from_the_config_file_as_it_is_now(repo, drive, merit):
    """No serial on record yet; the config file in Drive has it. The upload
    reads the file first, so it goes to the right riser."""
    from fakes.config_file import config_file

    project = _ready_project(repo, drive, serial=None)
    _approve(repo, project)
    drive.add_file(
        "rig_a_config.xlsx",
        project.drive_folder_id,
        content=config_file({SHORT: SERIAL}, model="HMF", site=SITE),
    )

    upload = upload_joint(repo, drive, merit, project.id, SHORT, DI)

    assert upload.status == "saved" and upload.riser_id == RISER
    assert _joint(repo, project).serial_number == SERIAL
