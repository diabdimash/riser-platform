"""Photo in, spreadsheets out: reading a photo and building a joint's sheets.

Everything is driven through the two seams: a fake vision extractor returning
canned model text, and an in-memory repository. No database, no network, no
API key. That the whole path can be exercised this way is the point of both
seams existing.
"""

import json

import pytest
from PIL import Image

from app.access import ProjectNotFound
from app.inspection.extraction import extract_photo
from app.inspection.serialization import extraction_from_dict, extraction_to_dict
from app.inspection.sheets import generate_sheets
from lib.domain import DamageClause, Extraction, Finding

from fakes import FakeVisionExtractor, InMemoryRepository

SHORT = "J17"


def _img():
    return Image.new("RGB", (8, 8))


def _canned(photo_type, component="K", condition=3):
    return json.dumps(
        {
            "joint_number": SHORT,
            "rfid_present": True,
            "photo_type": photo_type,
            "signature": "DA",
            "findings": [
                {
                    "component": component,
                    "raw_text": f"{component}-{condition}#",
                    "clauses": [
                        {
                            "damage": "Pit",
                            "location": "SG",
                            "iw_ow": "IW",
                            "zones": ["A"],
                            "condition": condition,
                        }
                    ],
                },
            ],
            "warnings": [],
        }
    )


@pytest.fixture
def repo():
    r = InMemoryRepository()
    r.create_project("Rig A", "HMF")
    return r


@pytest.fixture
def project(repo):
    return next(iter(repo.projects.values()))


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


def test_extracting_a_photo_records_findings_and_an_audit_entry(repo, project):
    fake = FakeVisionExtractor([_canned("BOX")])

    record = extract_photo(repo, fake, project.id, SHORT, _img(), filename="P001.JPG")

    assert record.version == 1
    assert record.source == "vision_model"
    assert record.photo_type == "BOX"
    assert record.findings["findings"][0]["component"] == "K"

    # The joint was created on the way through.
    assert len(repo.joints) == 1

    entry = repo.audit[-1]
    assert entry["event"] == "photo.extracted"
    assert entry["actor"] == "system"  # nobody asked for this
    assert entry["detail"]["photo_type"] == "BOX"


def test_photo_type_comes_from_the_extraction_not_the_filename(repo, project):
    """A filename saying BOX must not override what the photo actually shows."""
    fake = FakeVisionExtractor([_canned("PIN")])

    record = extract_photo(
        repo, fake, project.id, SHORT, _img(), filename="BOX_photo_definitely.jpg"
    )

    assert record.photo_type == "PIN"


def test_unknown_project_is_rejected(repo):
    with pytest.raises(ProjectNotFound):
        extract_photo(repo, FakeVisionExtractor([_canned("BOX")]), "no-such-project", SHORT, _img())


# ---------------------------------------------------------------------------
# Operator edits — append, never overwrite
# ---------------------------------------------------------------------------


def test_an_operator_edit_adds_a_version_and_leaves_the_original(repo, project):
    fake = FakeVisionExtractor([_canned("BOX", condition=3)])
    original = extract_photo(repo, fake, project.id, SHORT, _img())

    edited = dict(original.findings)
    edited["findings"][0]["clauses"][0]["condition"] = 5

    revised = repo.add_extraction(
        photo_id=original.photo_id,
        source="operator",
        findings=edited,
        photo_type="BOX",
        operator_id="op-1",
    )

    assert revised.version == 2
    assert revised.operator_id == "op-1"

    # The model's original is still exactly as it was — this is the audit
    # requirement, enforced by shape rather than by convention.
    kept = [e for e in repo.extractions if e.source == "vision_model"][0]
    assert kept.version == 1
    assert kept.findings["findings"][0]["clauses"][0]["condition"] == 3


def test_generation_uses_the_latest_version(repo, project):
    fake = FakeVisionExtractor([_canned("BOX", condition=3), _canned("PIN", condition=2)])
    box = extract_photo(repo, fake, project.id, SHORT, _img())
    extract_photo(repo, fake, project.id, SHORT, _img())

    edited = dict(box.findings)
    edited["findings"][0]["clauses"][0]["condition"] = 5
    repo.add_extraction(
        photo_id=box.photo_id,
        source="operator",
        findings=edited,
        photo_type="BOX",
        operator_id="op-1",
    )

    latest = repo.latest_extractions(next(iter(repo.joints)))
    assert latest["BOX"].version == 2
    assert latest["BOX"].findings["findings"][0]["clauses"][0]["condition"] == 5


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


def _box_side(repo, project):
    """Both of the box side's photos read: enough for its sheet."""
    fake = FakeVisionExtractor([_canned("BOX"), _canned("RH BOX", component="C", condition=2)])
    extract_photo(repo, fake, project.id, SHORT, _img(), filename="a.jpg")
    extract_photo(repo, fake, project.id, SHORT, _img(), filename="b.jpg")


def test_generating_sheets_from_stored_findings(repo, project):
    fake = FakeVisionExtractor(
        [
            _canned("BOX"),
            _canned("RH BOX", component="C", condition=2),
            _canned("PIN", component="C", condition=2),
            _canned("RH PIN", component="C", condition=2),
        ]
    )
    for name in ("a.jpg", "b.jpg", "c.jpg", "d.jpg"):
        extract_photo(repo, fake, project.id, SHORT, _img(), filename=name)

    result = generate_sheets(repo, project.id, SHORT)

    assert result.errors == []
    assert {s.sheet_type for s in result.written} == {"BOX", "PIN", "MAIN_TUBE"}
    for sheet in result.written:
        assert sheet.content[:2] == b"PK"  # a real xlsx is a zip
        assert len(sheet.content_hash) == 64  # sha256 hex
        assert sheet.cell_count > 0

    # Each sheet is recorded with what it was built from, so it can be traced
    # back to the findings that produced it.
    assert len(repo.sheets) == 3
    assert all(s.built_from for s in repo.sheets)
    assert all(s.generated_by == "system" for s in repo.sheets)


def test_a_joint_with_no_findings_reports_rather_than_raises(repo, project):
    result = generate_sheets(repo, project.id, SHORT)

    assert result.written == []
    assert result.errors == ["No findings recorded for this joint."]


def test_generation_is_attributed_to_the_operator_when_one_asked(repo, project):
    _box_side(repo, project)

    generate_sheets(repo, project.id, SHORT, operator_id="op-7")

    assert repo.sheets[0].generated_by == "operator"
    entry = repo.audit[-1]
    assert entry["event"] == "sheets.generated"
    assert entry["actor"] == "operator"
    assert entry["operator_id"] == "op-7"


def test_unusable_riser_model_is_reported_not_raised(repo):
    project = repo.create_project("Rig B", "NOT-A-MODEL")
    fake = FakeVisionExtractor([_canned("BOX")])
    extract_photo(repo, fake, project.id, SHORT, _img())

    result = generate_sheets(repo, project.id, SHORT)

    assert result.written == []
    assert len(result.errors) == 1
    assert result.errors[0].startswith("Riser model: ")


# ---------------------------------------------------------------------------
# Serialization must round-trip exactly
# ---------------------------------------------------------------------------


def test_extraction_round_trips_through_storage():
    ex = Extraction(
        joint_number=SHORT,
        rfid_present=True,
        photo_type="BOX",
        signature="DA",
        findings=[
            Finding(
                component="K",
                condition=3,
                clauses=[
                    DamageClause(
                        damage="Pit",
                        location="SG",
                        iw_ow="IW",
                        zones=["A", "B"],
                        condition=3,
                        note="minor",
                    )
                ],
                raw_text="K-3# Pit SG IW A,B <minor>",
                warnings=["w"],
            )
        ],
        warnings=["top-level"],
    )

    back = extraction_from_dict(extraction_to_dict(ex))

    assert back.joint_number == ex.joint_number
    assert back.rfid_present is True
    assert back.photo_type == "BOX"
    assert back.signature == "DA"
    assert back.warnings == ["top-level"]
    f = back.findings[0]
    assert (f.component, f.condition, f.raw_text) == ("K", 3, ex.findings[0].raw_text)
    assert f.warnings == ["w"]
    c = f.clauses[0]
    assert (c.damage, c.location, c.iw_ow, c.zones, c.condition, c.note) == (
        "Pit",
        "SG",
        "IW",
        ["A", "B"],
        3,
        "minor",
    )


def test_riser_guard_flag_survives_storage():
    """RG is normalised to BM with a flag that changes the rendered notes.

    It is a dynamic attribute rather than a field, so it is exactly the kind of
    thing a round-trip drops silently — producing a sheet whose text differs
    from the one that was approved, with no condition changed to give it away.
    """
    f = Finding(component="BM", condition=2, clauses=[], raw_text="RG-2#")
    f._is_riser_guard = True
    ex = Extraction(photo_type="RH_BOX", findings=[f])

    back = extraction_from_dict(extraction_to_dict(ex))

    assert getattr(back.findings[0], "_is_riser_guard", False) is True


# ---------------------------------------------------------------------------
# Filing generated sheets into Drive
# ---------------------------------------------------------------------------


def test_generated_sheets_are_filed_into_the_project_folder(repo):
    """The bytes must land somewhere durable, since they cannot be rebuilt.

    Regenerating produces different bytes (ADR-0011), so a hash is only
    evidence while the file it describes still exists.
    """
    from app.inspection.sheets import SHEETS_SUBFOLDER

    from fakes import FakeDrive

    drive = FakeDrive()
    root = drive.add_folder("Rig A")
    project = repo.create_project("Rig A", "HMF", drive_folder_id=root)
    _box_side(repo, project)

    result = generate_sheets(repo, project.id, SHORT, drive=drive)

    sheet = result.written[0]
    assert sheet.drive_file_id is not None
    # The bytes in Drive are the bytes that were hashed.
    assert drive.download(sheet.drive_file_id) == sheet.content

    # Filed into a subfolder of the project's own folder, so access is
    # inherited rather than granted separately.
    output = repo.get_project(project.id).output_drive_folder_id
    assert output is not None
    assert drive.files[output].name == SHEETS_SUBFOLDER
    assert root in drive.files[output].parents


def test_regenerating_replaces_the_file_rather_than_adding_another(repo):
    """One spreadsheet per type per joint — not one per run."""
    from fakes import FakeDrive

    drive = FakeDrive()
    root = drive.add_folder("Rig A")
    project = repo.create_project("Rig A", "HMF", drive_folder_id=root)
    _box_side(repo, project)

    first = generate_sheets(repo, project.id, SHORT, drive=drive)
    second = generate_sheets(repo, project.id, SHORT, drive=drive)

    # Same Drive file, updated in place — so anything already pointing at it
    # keeps working.
    assert first.written[0].drive_file_id == second.written[0].drive_file_id

    output = repo.get_project(project.id).output_drive_folder_id
    assert len(drive.list_children(output)) == 1

    # The output folder is resolved once and remembered, not looked up by
    # name each time — a rename would otherwise split output across two.
    assert len([f for f in drive.files.values() if f.is_folder and f.name == "spreadsheets"]) == 1


def test_generation_without_drive_still_returns_the_bytes(repo, project):
    """Phase 1 behaviour survives: no Drive configured is not an error."""
    _box_side(repo, project)

    result = generate_sheets(repo, project.id, SHORT)

    assert result.written[0].drive_file_id is None
    assert result.written[0].content[:2] == b"PK"
