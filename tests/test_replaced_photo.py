"""A photo replaced in Drive after it was read.

Its findings describe the photo that was there before, so: the joint says
so wherever it is shown, approval and upload wait, and there are two ways
out, reading the new photo or keeping the findings for it. The unattended
pass reads it again whoever corrected it, and the page then shows what the
new photo changed.
"""

import pytest
from fastapi.testclient import TestClient

from app.deps import get_authenticator, get_drive, get_repository
from app.drive_sync import reconcile_project
from app.inspection.corrections import correct_joint, keep_findings
from app.inspection.joint import JointRecord, joint_status
from app.main import app
from app.merit import ApprovalRefused, approve_joint
from app.web import images
from app.web import session as sess
from app.web.pages import get_sessions
from app.worker.run import run_project

from fakes import FakeAuthenticator, FakeDrive, FakeSessions, InMemoryRepository
from fakes.photos import SHORT, WIDTH, ByWidth, photograph, png, reading

BASE = "http://localhost:8000"
SAME_SITE = {"Origin": BASE}


@pytest.fixture(autouse=True)
def empty_cache():
    images.CACHE = images.ByteCache()


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def repo():
    return InMemoryRepository()


@pytest.fixture
def project(repo, drive):
    root = drive.add_folder("Rig A")
    p = repo.create_project("Rig A", "HMF", drive_folder_id=root)
    for role in ("viewer", "editor", "reviewer"):
        repo.add_member(p.id, f"op-{role}", role)
    photograph(drive, p)
    run_project(repo, drive, ByWidth(), p.id)
    return repo.get_project(p.id)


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
    client.cookies.set(sess.ACCESS_COOKIE, f"op-{who}")
    return client


def _url(project, rest=""):
    return f"/projects/{project.id}/joints/{SHORT}{rest}"


def _record(repo, project):
    return JointRecord.find(repo, project.id, SHORT)


def _photo(repo, project, photo_type):
    record = _record(repo, project)
    return record.photos[record.latest[photo_type].photo_id]


def _replace(repo, drive, project, photo_type="BOX"):
    """New content in the same Drive file, found by the periodic pass."""
    photo = _photo(repo, project, photo_type)
    drive.replace_file(
        photo.drive_file_id, content=png(WIDTH[photo_type]) + b"retaken", version="2"
    )
    reconcile_project(repo, drive, project.id)
    return photo


def _approve(repo, project):
    record = _record(repo, project)
    hashes = {t: s.content_hash for t, s in record.sheets.items()}
    return approve_joint(repo, project.id, SHORT, "op-reviewer", hashes)


def _status(repo, project):
    return joint_status(next(o for o in repo.joint_overview(project.id)))


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------


def test_a_replaced_photo_makes_its_findings_out_of_date(repo, drive, project):
    assert _record(repo, project).replaced_types == []

    photo = _replace(repo, drive, project)

    assert _record(repo, project).replaced_types == ["BOX"]
    assert repo.pending_extraction(project.id) == [photo.id]
    assert _status(repo, project) == "photo_replaced"
    # On the joint's own trail, whichever pass found it.
    events = [e for e in repo.audit_for(_record(repo, project).joint.id)]
    assert any(
        e["event"] == "photo.replaced" and e["detail"]["photo_type"] == "BOX" for e in events
    )


def test_approval_waits_and_an_earlier_one_no_longer_counts(repo, drive, project):
    _approve(repo, project)
    assert _record(repo, project).approved

    _replace(repo, drive, project)

    record = _record(repo, project)
    assert not record.approved
    with pytest.raises(ApprovalRefused, match="BOX photo was replaced"):
        _approve(repo, project)


def test_keeping_the_findings_counts_as_reading_the_new_photo(repo, drive, project):
    _replace(repo, drive, project)
    before = _record(repo, project)
    current = before.latest["BOX"]
    sheets_before = {s.id for s in before.sheets.values()}

    result = keep_findings(repo, project.id, SHORT, "BOX", current.id, "op-editor")

    after = _record(repo, project)
    assert result["record"].findings == current.findings
    assert after.replaced_types == [] and repo.pending_extraction(project.id) == []
    # Rebuilt from the kept version, waiting for approval.
    assert {s.id for s in after.sheets.values()} != sheets_before and not after.approved
    _approve(repo, project)


def test_a_correction_saved_against_the_new_photo_counts_too(repo, drive, project):
    _replace(repo, drive, project)
    current = _record(repo, project).latest["BOX"]
    lines = [f["raw_text"] for f in current.findings["findings"]]

    correct_joint(
        repo,
        project.id,
        SHORT,
        {"BOX": {"lines": [lines[0] + " IW", *lines[1:]], "expected": current.id}},
        "op-editor",
    )

    assert _record(repo, project).replaced_types == []
    assert repo.pending_extraction(project.id) == []


def test_a_correction_written_before_corrections_recorded_the_photo_still_counts(
    repo, drive, project
):
    record = _record(repo, project)
    current = record.latest["BOX"]
    # As every operator version was written until now: no Drive version.
    repo.add_extraction(
        current.photo_id, "operator", current.findings, photo_type="BOX", operator_id="op-editor"
    )
    assert _record(repo, project).replaced_types == []
    assert repo.pending_extraction(project.id) == []

    _replace(repo, drive, project)

    assert _record(repo, project).replaced_types == ["BOX"]


def test_the_automatic_pass_reads_it_again_even_when_it_was_corrected(repo, drive, project):
    current = _record(repo, project).latest["BOX"]
    lines = [f["raw_text"] for f in current.findings["findings"]]
    correct_joint(
        repo,
        project.id,
        SHORT,
        {"BOX": {"lines": [lines[0] + " IW", *lines[1:]], "expected": current.id}},
        "op-editor",
    )
    _replace(repo, drive, project)

    run_project(repo, drive, ByWidth({"BOX": reading("BOX", condition=4)}), project.id)

    record = _record(repo, project)
    assert record.replaced_types == []
    assert record.latest["BOX"].source == "vision_model" and record.latest["BOX"].version == 3


# ---------------------------------------------------------------------------
# The review page
# ---------------------------------------------------------------------------


def test_the_page_marks_the_photo_and_holds_approval(client, repo, drive, project):
    _approve(repo, project)
    _replace(repo, drive, project)

    text = _as(client, "reviewer").get(_url(project, "?type=BOX")).text

    assert "↻ replaced" in text and "Photo replaced" in text
    assert "These findings are from the earlier BOX photo" in text
    assert "from the earlier photo" in text and "Built from the earlier BOX photo" in text
    assert "That approval no longer counts" in text
    assert '<button class="button button-primary" type="button" disabled' in text
    # The model is the vision model, never named.
    assert "test-vision-model" not in text


def test_an_editor_gets_both_ways_out(client, repo, drive, project):
    _replace(repo, drive, project)

    text = _as(client, "editor").get(_url(project, "?type=BOX")).text

    assert "Read the new photo" in text and "Keep these findings" in text
    assert "/findings/BOX/keep" in text


def test_keep_from_the_page(client, repo, drive, project):
    _replace(repo, drive, project)
    current = _record(repo, project).latest["BOX"]

    r = _as(client, "editor").post(
        _url(project, "/findings/BOX/keep"), data={"expected": current.id}, headers=SAME_SITE
    )

    assert r.status_code == 303 and "Kept+the+BOX+findings" in r.headers["location"]
    assert _record(repo, project).replaced_types == []
    text = _as(client, "editor").get(_url(project, "?type=BOX")).text
    assert "kept for the new photo by" in text and "These findings are from" not in text


def test_after_reading_again_the_page_shows_what_changed(client, repo, drive, project):
    current = _record(repo, project).latest["BOX"]
    lines = [f["raw_text"] for f in current.findings["findings"]]
    correct_joint(
        repo,
        project.id,
        SHORT,
        {"BOX": {"lines": [lines[0] + " IW", *lines[1:]], "expected": current.id}},
        "op-editor",
    )
    _replace(repo, drive, project)
    run_project(repo, drive, ByWidth({"BOX": reading("BOX", condition=4)}), project.id)

    text = _as(client, "editor").get(_url(project, "?type=BOX")).text

    assert "Read again from the new photo" in text and "differences from the findings" in text
    assert "had a person&#39;s corrections" in text or "had a person's corrections" in text
    assert "Restore version 2" in text


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------


def test_history_tells_the_replacement_and_the_new_reading(client, repo, drive, project):
    _replace(repo, drive, project)

    text = _as(client, "viewer").get(_url(project, "?tab=history")).text
    assert "BOX photo replaced in Drive" in text and "findings out of date" in text
    assert "from the earlier photo" in text

    run_project(repo, drive, ByWidth({"BOX": reading("BOX", condition=4)}), project.id)

    text = _as(client, "viewer").get(_url(project, "?tab=history")).text
    assert "read the new BOX photo" in text
    assert "Compared with version 1, from the earlier photo." in text


def test_a_joint_in_merit_is_not_read_again_by_the_automatic_pass(repo, drive, project):
    joint = _record(repo, project).joint
    upload = repo.start_merit_upload(joint.id, "riser-1", [])
    repo.finish_merit_upload(upload.id, "saved")
    before = len(repo.extraction_history(joint.id))
    sheets = len(repo.sheets_for(joint.id))
    _replace(repo, drive, project)

    run_project(repo, drive, ByWidth({"BOX": reading("BOX", condition=4)}), project.id)

    # Its record is locked: the replacement is shown, nothing is rewritten.
    assert len(repo.extraction_history(joint.id)) == before
    assert len(repo.sheets_for(joint.id)) == sheets
    assert _record(repo, project).replaced_types == ["BOX"]


def test_a_locked_joints_photos_do_not_use_up_a_pass(repo, drive, project):
    joint = _record(repo, project).joint
    upload = repo.start_merit_upload(joint.id, "riser-1", [])
    repo.finish_merit_upload(upload.id, "saved")
    _replace(repo, drive, project)
    other = photograph(drive, project, short="J18", types=("BOX",))

    run = run_project(repo, drive, ByWidth(), project.id, max_extractions=1)

    assert run.extracted == 1 and other
    j18 = repo.find_joint(project.id, "J18")
    assert repo.extraction_history(j18.id)
