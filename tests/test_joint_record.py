"""The rules that protect a joint's record, asked of JointRecord directly.

Every path that changes a joint — the pages, the API, the unattended pass —
asks these same questions, so they are stated once here.
"""

import pytest

from app.inspection.joint import JointNotFound, JointRecord, StaleEdit

from fakes import InMemoryRepository

TYPES = ("BOX", "PIN", "RH BOX", "RH PIN")


@pytest.fixture
def repo():
    return InMemoryRepository()


@pytest.fixture
def joint(repo):
    project = repo.create_project("Rig A", "HMF", drive_folder_id="root")
    return repo.get_or_create_joint(project.id, "J1")


def _read(repo, joint, *types):
    """One photo per type, each read once. Returns {type: extraction}."""
    out = {}
    for t in types:
        photo = repo.add_photo(joint.id, filename=f"{t}.png", drive_file_id=f"file-{t}")
        out[t] = repo.add_extraction(
            photo_id=photo.id,
            source="vision_model",
            findings={"photo_type": t, "findings": [], "warnings": []},
            photo_type=t,
        )
    return out


def _sheets(repo, joint, built_from, approve=False):
    ids = [
        repo.add_sheet(
            joint_id=joint.id,
            sheet_type=t,
            content_hash=f"hash-{t}",
            built_from=built_from,
            generated_by="system",
        ).id
        for t in ("BOX", "PIN", "MAIN_TUBE")
    ]
    if approve:
        repo.approve_sheets(ids, "op-di")


def _built_from(readings):
    return [{"photo_type": t, "extraction_id": r.id} for t, r in readings.items()]


def _upload(repo, joint, status):
    attempt = repo.start_merit_upload(joint.id, "riser-1", [], "op-di")
    repo.finish_merit_upload(attempt.id, status)


def test_a_joint_not_in_the_project_is_not_found(repo, joint):
    with pytest.raises(JointNotFound):
        JointRecord.find(repo, joint.project_id, "J404")


def test_half_a_side_makes_no_sheet(repo, joint):
    """A BOX photo without its RH BOX would fill the RH components as "not
    inspected", a finding rather than a blank: its sheet waits for the pair."""
    _read(repo, joint, "BOX", "PIN")
    record = JointRecord(repo, joint)

    assert record.buildable_sheets == []
    assert not record.needs_sheets()


def test_one_whole_side_makes_its_own_sheet(repo, joint):
    """The pin side is often inspected days later; the box side need not wait.
    MAIN_TUBE needs both RH photos, and approval needs every sheet."""
    _read(repo, joint, "BOX", "PIN", "RH BOX")
    record = JointRecord(repo, joint)

    assert not record.complete and record.missing_types == ["RH PIN"]
    assert record.buildable_sheets == ["BOX"]
    assert record.needs_sheets()


def test_the_other_side_arriving_does_not_stale_the_first_sides_sheet(repo, joint):
    box_side = _read(repo, joint, "BOX", "RH BOX")
    repo.add_sheet(joint.id, "BOX", "hash-BOX", _built_from(box_side))

    _read(repo, joint, "PIN", "RH PIN")
    record = JointRecord(repo, joint)

    assert not record.sheets_stale
    assert record.needs_sheets()  # PIN and MAIN_TUBE can be built now


def test_a_complete_joint_needs_sheets_until_some_are_built_from_its_findings(repo, joint):
    readings = _read(repo, joint, *TYPES)
    assert JointRecord(repo, joint).needs_sheets()

    _sheets(repo, joint, _built_from(readings))

    record = JointRecord(repo, joint)
    assert not record.needs_sheets() and not record.sheets_stale


def test_sheets_built_from_older_findings_are_stale(repo, joint):
    readings = _read(repo, joint, *TYPES)
    _sheets(repo, joint, _built_from(readings))
    repo.add_extraction(
        photo_id=readings["BOX"].photo_id,
        source="operator",
        findings={"photo_type": "BOX", "findings": [], "warnings": []},
        photo_type="BOX",
        operator_id="op-di",
    )

    record = JointRecord(repo, joint)
    assert record.sheets_stale and record.needs_sheets()


def test_an_edit_to_a_version_that_has_moved_on_is_refused(repo, joint):
    readings = _read(repo, joint, "BOX")
    record = JointRecord(repo, joint)

    assert record.extraction_to_correct("BOX", readings["BOX"].id) == readings["BOX"]
    assert record.extraction_to_correct("PIN", "anything") is None
    with pytest.raises(StaleEdit):
        record.extraction_to_correct("BOX", "an-older-id")


def test_approval_needs_all_three_sheets_approved_as_they_are_now(repo, joint):
    readings = _read(repo, joint, *TYPES)
    record = JointRecord(repo, joint)
    assert record.missing_sheets == ["BOX", "PIN", "MAIN_TUBE"] and not record.approved

    _sheets(repo, joint, _built_from(readings))
    record = JointRecord(repo, joint)
    assert record.unapproved_sheets == ["BOX", "PIN", "MAIN_TUBE"]
    reviewed = {t: f"hash-{t}" for t in ("BOX", "PIN", "MAIN_TUBE")}
    assert record.changed_since(reviewed) == []
    assert record.changed_since({**reviewed, "PIN": "what-they-saw"}) == ["PIN"]

    _sheets(repo, joint, _built_from(readings), approve=True)
    assert JointRecord(repo, joint).approved


def test_a_joint_stays_locked_once_any_upload_was_saved(repo, joint):
    """Even when a later, forced upload failed: what reached Merit is there."""
    assert not JointRecord(repo, joint).locked

    _upload(repo, joint, "saved")
    _upload(repo, joint, "failed")

    assert JointRecord(repo, joint).locked


def test_warnings_count_the_photo_and_each_finding(repo, joint):
    photo = repo.add_photo(joint.id, filename="b.png", drive_file_id="file-b")
    repo.add_extraction(
        photo_id=photo.id,
        source="vision_model",
        findings={
            "photo_type": "BOX",
            "warnings": ["unknown inspector"],
            "findings": [{"raw_text": "KL-3#", "warnings": ["ambiguous qualifier"]}],
        },
        photo_type="BOX",
    )

    assert JointRecord(repo, joint).warnings() == ["unknown inspector", "ambiguous qualifier"]
