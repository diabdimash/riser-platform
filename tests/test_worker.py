"""Tests for the unattended pass.

The worker runs when nobody is watching, so the properties that matter are the
ones nobody would notice going wrong: that a second run does nothing, that one
bad photograph or one unshared folder does not stop the rest, that the autonomy
setting moves only the approval gate, and that a person's correction is picked
up without anyone having to say so.

The fake extractor decides what "the model said" from the image's width, so a
test can lay out a Drive folder and know which reading each photo will get
regardless of the order the queue hands them out in.
"""

import io
import json

import pytest
from PIL import Image

from app import service
from app.drive import FakeDrive
from app.repository import InMemoryRepository
from app.worker import AUDIT_FOLDER, run_all, run_project
from lib.riser_model import get_riser_model

SHORT = "J17"

# Width of the test image -> what the model reads off it.
WIDTH = {"BOX": 8, "PIN": 9, "RH BOX": 10, "RH PIN": 11}
UNREADABLE = 99


def _png(width):
    buf = io.BytesIO()
    Image.new("RGB", (width, 8)).save(buf, format="PNG")
    return buf.getvalue()


def _reading(photo_type, condition=3, warnings=(), spelled=None):
    """A clean reading: every component the model expects on this angle.

    Anything less is not clean. The extraction layer warns about an expected
    component that is missing, and an Autonomous project rightly refuses to
    approve a joint with a warning on it.
    """
    expected = sorted(get_riser_model("HMF").spec.expected_components[photo_type])
    return json.dumps(
        {
            "joint_number": SHORT,
            "rfid_present": True,
            "photo_type": spelled or photo_type,
            "signature": "INSP-DA",
            "findings": [
                {
                    "component": c,
                    "raw_text": f"{c}-{condition}#",
                    "clauses": [{"damage": "Pit", "zones": ["A"], "condition": condition}],
                }
                for c in expected
            ],
            "warnings": list(warnings),
        }
    )


class ByWidth:
    """A vision model whose reading depends only on which photo it is shown."""

    model_id = "test-vision-model"

    def __init__(self, readings=None):
        by_type = {t: _reading(t) for t in WIDTH}
        by_type.update(readings or {})
        self._by_width = {WIDTH[t]: r for t, r in by_type.items()}
        self.calls = 0

    def extract(self, img, prompt):
        self.calls += 1
        if img.width == UNREADABLE:
            raise RuntimeError("model could not read this photo")
        return self._by_width[img.width]


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def repo():
    return InMemoryRepository()


def _project(repo, drive, name="Rig A", autonomy="assisted"):
    root = drive.add_folder(name)
    project = repo.create_project(name, "HMF", drive_folder_id=root)
    if autonomy != "assisted":
        repo.projects[project.id] = type(project)(**{**project.__dict__, "autonomy": autonomy})
    return repo.get_project(project.id)


def _photograph(drive, project, short=SHORT, types=tuple(WIDTH)):
    """Drop a joint's photos into its Drive folder. Returns {type: file id}."""
    folder = drive.create_folder(project.drive_folder_id, short)
    return {
        t: drive.add_file(f"{t.lower().replace(' ', '_')}.png", folder, content=_png(WIDTH[t]))
        for t in types
    }


def _approved(repo):
    """Every approved sheet, read the way production reads it."""
    return [
        s for j in repo.joints.values() for s in repo.sheets_for(j.id) if s.approved_at is not None
    ]


def _events(repo, event):
    return [e for e in repo.audit if e["event"] == event]


# ---------------------------------------------------------------------------
# The ordinary pass
# ---------------------------------------------------------------------------


def test_an_assisted_pass_reads_every_photo_and_builds_sheets(repo, drive):
    project = _project(repo, drive)
    _photograph(drive, project)

    run = run_project(repo, drive, ByWidth(), project.id)

    assert run.errors == []
    assert run.reconciled
    assert run.extracted == 4
    assert run.generated == 1
    joint = repo.list_joints(project.id)[0]
    assert {s.type for s in repo.sheets_for(joint.id)} == {"BOX", "PIN", "MAIN_TUBE"}


def test_assisted_projects_leave_approval_to_a_person(repo, drive):
    """ADR-0009: the setting moves only the gate. Everything before it ran."""
    project = _project(repo, drive)
    _photograph(drive, project)

    run = run_project(repo, drive, ByWidth(), project.id)

    assert run.generated == 1
    assert run.approved == 0 and run.flagged == 0
    assert _approved(repo) == []
    assert _events(repo, "joint.auto_approved") == []


def test_a_second_pass_with_nothing_changed_does_nothing(repo, drive):
    """Idempotence is what makes the schedule safe to retry or overlap."""
    project = _project(repo, drive)
    _photograph(drive, project)
    model = ByWidth()

    run_project(repo, drive, model, project.id)
    calls, sheets = model.calls, len(repo.sheets)

    again = run_project(repo, drive, model, project.id)

    assert again.extracted == 0
    assert again.generated == 0
    assert model.calls == calls  # not a single paid request
    assert len(repo.sheets) == sheets


def test_a_joint_missing_an_angle_gets_no_sheets(repo, drive):
    """A partial set writes "not inspected, condition 5" for whatever was not
    photographed — a finding, not a blank. Better to wait for the last photo."""
    project = _project(repo, drive)
    _photograph(drive, project, types=("BOX", "PIN", "RH BOX"))

    run = run_project(repo, drive, ByWidth(), project.id)

    assert run.extracted == 3
    assert run.generated == 0
    assert repo.sheets == []


def test_the_last_photo_arriving_completes_the_joint(repo, drive):
    project = _project(repo, drive)
    _photograph(drive, project, types=("BOX", "PIN", "RH BOX"))
    run_project(repo, drive, ByWidth(), project.id)

    _photograph(drive, project, types=("RH PIN",))
    run = run_project(repo, drive, ByWidth(), project.id)

    assert run.extracted == 1
    assert run.generated == 1


# ---------------------------------------------------------------------------
# Photo-type spelling — the bug that would have dropped every RH photo
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("spelled", ["RH-BOX", "RHBOX", "RH_BOX", "rh box"])
def test_however_the_model_spells_rh_the_main_tube_sheet_is_built(repo, drive, spelled):
    """The prompt warns RH BOX may come back hyphenated or run together.

    Stored any other way than "RH BOX", Postgres rejects it outright — and if it
    did not, process_joint would find no RH findings and silently build no
    MAIN_TUBE sheet. This checks the whole path, model text to spreadsheet.
    """
    project = _project(repo, drive)
    _photograph(drive, project)
    model = ByWidth({"RH BOX": _reading("RH BOX", spelled=spelled)})

    run = run_project(repo, drive, model, project.id)

    assert run.errors == []
    joint = repo.list_joints(project.id)[0]
    assert "RH BOX" in repo.latest_extractions(joint.id)
    assert "MAIN_TUBE" in {s.type for s in repo.sheets_for(joint.id)}


def test_a_bare_rh_is_stored_as_unknown_rather_than_guessed(repo, drive):
    project = _project(repo, drive)
    _photograph(drive, project, types=("RH BOX",))
    model = ByWidth({"RH BOX": _reading("RH BOX", spelled="RH")})

    run_project(repo, drive, model, project.id)

    extracted = _events(repo, "photo.extracted")
    assert extracted[0]["detail"]["photo_type"] is None


def test_the_fake_rejects_a_spelling_postgres_would(repo):
    """The fake is only worth trusting while it is as strict as the schema."""
    project = repo.create_project("Rig A", "HMF")
    joint = repo.get_or_create_joint(project.id, SHORT)
    photo = repo.add_photo(joint.id, filename="p.png")
    with pytest.raises(ValueError, match="photo_type"):
        repo.add_extraction(photo.id, "vision_model", {"findings": []}, "RH_BOX")


# ---------------------------------------------------------------------------
# Autonomous projects — the gate
# ---------------------------------------------------------------------------


def test_an_autonomous_project_approves_a_clean_joint(repo, drive):
    project = _project(repo, drive, autonomy="autonomous")
    _photograph(drive, project)

    run = run_project(repo, drive, ByWidth(), project.id)

    assert run.approved == 1 and run.flagged == 0
    joint = repo.list_joints(project.id)[0]
    sheets = repo.sheets_for(joint.id)
    assert all(s.approved_at is not None for s in sheets)
    assert {s.approved_by for s in sheets} == {None}  # by the system
    [entry] = _events(repo, "joint.auto_approved")
    assert entry["actor"] == "system"
    assert entry["detail"]["sheets"] == len(sheets)


def test_an_autonomous_project_still_sends_a_doubtful_joint_to_a_person(repo, drive):
    """Earned autonomy is not blanket autonomy."""
    project = _project(repo, drive, autonomy="autonomous")
    _photograph(drive, project)
    model = ByWidth({"PIN": _reading("PIN", warnings=["inspector initials unclear"])})

    run = run_project(repo, drive, model, project.id)

    assert run.generated == 1  # sheets are built either way
    assert run.approved == 0 and run.flagged == 1
    assert _approved(repo) == []
    [entry] = _events(repo, "joint.flagged_for_review")
    assert "inspector initials unclear" in entry["detail"]["warnings"]


# ---------------------------------------------------------------------------
# Changes after the first pass
# ---------------------------------------------------------------------------


def test_an_operators_correction_leaves_the_next_pass_nothing_to_do(repo, drive):
    """A correction rebuilds the sheets itself, so the unattended pass that
    follows finds them current: nothing to read, nothing to rebuild."""
    project = _project(repo, drive)
    _photograph(drive, project)
    run_project(repo, drive, ByWidth(), project.id)
    repo.add_member(project.id, "op-di", "editor")
    joint = repo.find_joint(project.id, SHORT)
    sheets_before = len(repo.sheets_for(joint.id))

    service.save_findings(
        repo,
        project.id,
        SHORT,
        "BOX",
        json.loads(_reading("BOX", condition=5)),
        "op-di",
        _current_id(repo, project, "BOX"),
    )
    assert len(repo.sheets_for(joint.id)) == sheets_before + 3  # rebuilt at once
    run = run_project(repo, drive, ByWidth(), project.id)

    assert run.extracted == 0 and run.generated == 0


def test_a_replaced_photo_is_read_again_and_its_sheets_rebuilt(repo, drive):
    project = _project(repo, drive)
    files = _photograph(drive, project)
    model = ByWidth()
    run_project(repo, drive, model, project.id)
    calls = model.calls

    drive.replace_file(files["PIN"], content=_png(WIDTH["PIN"]), version="2")
    run = run_project(repo, drive, model, project.id)

    assert model.calls == calls + 1
    assert run.generated == 1


def test_operator_photo_types_are_normalised_too(repo, drive):
    """The URL form an operator's client is likely to send."""
    project = _project(repo, drive)
    _photograph(drive, project)
    run_project(repo, drive, ByWidth(), project.id)
    repo.add_member(project.id, "op-di", "editor")

    revised = service.save_findings(
        repo,
        project.id,
        SHORT,
        "rh_box",
        json.loads(_reading("RH BOX", 5)),
        "op-di",
        _current_id(repo, project, "rh_box"),
    )

    assert revised.photo_type == "RH BOX"


# ---------------------------------------------------------------------------
# Bounds and failures — nobody is watching
# ---------------------------------------------------------------------------


def test_a_pass_spends_no_more_than_its_cap_and_the_next_one_continues(repo, drive):
    project = _project(repo, drive)
    _photograph(drive, project)
    model = ByWidth()

    first = run_project(repo, drive, model, project.id, max_extractions=3)
    assert first.extracted == 3 and model.calls == 3
    assert first.generated == 0  # the fourth angle has not been read

    second = run_project(repo, drive, model, project.id, max_extractions=3)
    assert second.extracted == 1
    assert second.generated == 1


def test_one_unreadable_photo_does_not_stop_the_others(repo, drive):
    project = _project(repo, drive)
    _photograph(drive, project, short="J17")
    folder = drive.create_folder(project.drive_folder_id, "J18")
    bad = drive.add_file("box.png", folder, content=_png(UNREADABLE))

    run = run_project(repo, drive, ByWidth(), project.id)

    assert run.extracted == 4
    assert run.extraction_failures == 1
    assert run.generated == 1  # J17 still finished
    # Still owed a reading, so the next pass tries again rather than forgetting.
    photo = repo.get_photo_by_drive_id(bad)
    assert photo.id in repo.pending_extraction(project.id)


class _Unreachable(FakeDrive):
    """A Drive in which one project's folder was never shared."""

    def __init__(self):
        super().__init__()
        self.forbidden = set()

    def list_children(self, folder_id):
        if folder_id in self.forbidden:
            raise PermissionError("folder not shared with the service account")
        return super().list_children(folder_id)


def test_one_unshared_folder_does_not_stop_the_other_projects():
    drive = _Unreachable()
    repo = InMemoryRepository()
    broken = _project(repo, drive, name="Rig A")
    working = _project(repo, drive, name="Rig B")
    _photograph(drive, working)
    drive.forbidden.add(broken.drive_folder_id)

    runs = {r.project_id: r for r in run_all(repo, drive, ByWidth())}

    assert runs[broken.id].reconciled is False
    assert runs[broken.id].errors
    assert runs[working.id].generated == 1


# ---------------------------------------------------------------------------
# The off-site copy of the trail
# ---------------------------------------------------------------------------


def test_the_audit_trail_is_copied_into_the_projects_folder(repo, drive):
    project = _project(repo, drive)
    _photograph(drive, project)

    run = run_project(repo, drive, ByWidth(), project.id)

    assert run.audit_exported
    [folder] = [
        f
        for f in drive.list_children(project.drive_folder_id)
        if f.is_folder and f.name == AUDIT_FOLDER
    ]
    [copy] = drive.list_children(folder.id)
    lines = drive.download(copy.id).decode("utf-8").splitlines()
    events = [json.loads(line)["event"] for line in lines]
    assert events.count("photo.extracted") == 4
    assert "sheets.generated" in events


def test_the_audit_folder_is_not_mistaken_for_a_joint(repo, drive):
    project = _project(repo, drive)
    _photograph(drive, project)

    run_project(repo, drive, ByWidth(), project.id)
    run_project(repo, drive, ByWidth(), project.id)

    assert [j.short_number for j in repo.list_joints(project.id)] == [SHORT]


def test_the_copy_is_rewritten_in_place_not_duplicated(repo, drive):
    project = _project(repo, drive)
    _photograph(drive, project)

    run_project(repo, drive, ByWidth(), project.id)
    run_project(repo, drive, ByWidth(), project.id)

    [folder] = [f for f in drive.list_children(project.drive_folder_id) if f.name == AUDIT_FOLDER]
    assert len(drive.list_children(folder.id)) == 1


def _current_id(repo, project, photo_type):
    """The version a correction is made against: the current one."""
    from app.service import normalise_photo_type

    joint = repo.find_joint(project.id, SHORT)
    return repo.latest_extractions(joint.id)[normalise_photo_type(photo_type)].id


def test_the_unattended_pass_reads_photos_the_right_way_up(repo, drive):
    """Every path reads through service.read_photo. The worker once skipped
    the camera's orientation tag, so the model saw sideways what an operator
    re-reading the same photo saw upright."""
    import io as _io

    from PIL import Image as _Image

    project = _project(repo, drive)
    folder = drive.create_folder(project.drive_folder_id, SHORT)
    img = _Image.new("RGB", (40, 20))
    exif = img.getexif()
    exif[0x0112] = 6  # the camera was turned
    buf = _io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    drive.add_file("box.jpg", folder, content=buf.getvalue())
    seen = []

    class Shape:
        model_id = "shape"

        def extract(self, image, prompt):
            seen.append(image.size)
            return json.dumps({"photo_type": "BOX", "findings": [], "warnings": []})

    run_project(repo, drive, Shape(), project.id)

    assert seen == [(20, 40)]
