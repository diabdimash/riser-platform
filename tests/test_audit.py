"""Tests for the audit trail.

Two things are being checked, and the second is the one that is easy to get
wrong. First, that the three questions ADR-0008 promises to answer actually
have answers. Second, that a change and the entry recording it land together —
because the trail is the one thing in this database that cannot be rebuilt from
Drive, so an entry lost to a crash is lost for good.
"""

import ast
import io
import json
import pathlib

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.deps import get_authenticator, get_drive, get_extractor, get_repository
from app.main import app

from fakes import FakeAuthenticator, FakeDrive, InMemoryRepository

SHORT, DI = "J17", "op-di"


def _png():
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, format="PNG")
    return buf.getvalue()


def _canned(photo_type="BOX", condition=3):
    return json.dumps(
        {
            "joint_number": SHORT,
            "photo_type": photo_type,
            "signature": "DA",
            "findings": [
                {
                    "component": "K",
                    "raw_text": f"K-{condition}#",
                    "clauses": [{"damage": "Pit", "zones": ["A"], "condition": condition}],
                }
            ],
            "warnings": [],
        }
    )


class _Queued:
    model_id = "test-vision-model"

    def __init__(self, q):
        self._q = q

    def extract(self, img, prompt):
        assert self._q, "model called with nothing queued"
        return self._q.pop(0)


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def repo(drive):
    r = InMemoryRepository()
    root = drive.add_folder("Rig A")
    p = r.create_project("Rig A", "HMF", drive_folder_id=root)
    r.add_member(p.id, DI, "admin")
    return r


@pytest.fixture
def project(repo):
    return next(iter(repo.projects.values()))


@pytest.fixture
def client(repo, drive):
    q: list = []
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_drive] = lambda: drive
    app.dependency_overrides[get_extractor] = lambda: _Queued(q)
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    c = TestClient(app, headers={"Authorization": f"Bearer {DI}"})
    c.queue = q  # type: ignore[attr-defined]
    yield c
    app.dependency_overrides.clear()


def _seed(client, project, condition=3, photo_type="BOX"):
    client.queue.append(_canned(photo_type, condition=condition))
    return client.post(
        f"/api/projects/{project.id}/joints/{SHORT}/photos",
        files={"file": ("p.png", _png(), "image/png")},
    )


# ---------------------------------------------------------------------------
# The three questions ADR-0008 promises to answer
# ---------------------------------------------------------------------------


def test_the_history_answers_all_three_audit_questions(client, project, repo):
    _seed(client, project, condition=3)
    _seed(client, project, photo_type="RH BOX")  # the box side, whole

    current = [
        v
        for v in client.get(f"/api/projects/{project.id}/joints/{SHORT}/history").json()[
            "findings_versions"
        ]
        if v["photo_type"] == "BOX"
    ][-1]["extraction_id"]
    client.put(
        f"/api/projects/{project.id}/joints/{SHORT}/findings/BOX",
        headers={"If-Match": current},
        json={
            "photo_type": "BOX",
            "warnings": [],
            "findings": [
                {
                    "component": "K",
                    "condition": 5,
                    "raw_text": "K-5#",
                    "clauses": [{"damage": "Pit", "zones": ["A"], "condition": 5}],
                }
            ],
        },
    )

    client.post(f"/api/projects/{project.id}/joints/{SHORT}/sheets")

    h = client.get(f"/api/projects/{project.id}/joints/{SHORT}/history").json()

    # 1. What the vision model originally reported — kept verbatim, and
    #    identifiable as the model's rather than anyone's revision of it.
    original = [
        v
        for v in h["findings_versions"]
        if v["source"] == "vision_model" and v["photo_type"] == "BOX"
    ]
    assert len(original) == 1
    assert original[0]["version"] == 1
    assert original[0]["has_raw_response"] is True
    # Which model read it is kept on the record (cost, audit), never shown.
    assert "vision_model" not in original[0]
    joint = repo.find_joint(project.id, SHORT)
    kept = [e for e in repo.extraction_history(joint.id) if e.source == "vision_model"][0]
    assert kept.vision_model == "test-vision-model"

    # 2. Every change since, and who made it.
    edits = [v for v in h["findings_versions"] if v["source"] == "operator"]
    assert len(edits) == 1
    assert edits[0]["version"] == 2
    assert edits[0]["operator_id"] == DI
    # An operator revises an interpretation; they do not produce a new reading.
    assert edits[0]["has_raw_response"] is False

    # 3. Exactly which spreadsheet was produced, by hash. The edit rebuilt
    #    the box side's sheet (the side is whole), and the request built it
    #    again: each one is on record.
    assert [s["type"] for s in h["sheets"]] == ["BOX", "BOX"]
    assert all(len(s["content_hash"]) == 64 for s in h["sheets"])
    assert all(s["drive_file_id"] is not None for s in h["sheets"])


def test_a_sheet_can_be_traced_back_to_the_findings_it_was_built_from(client, project):
    _seed(client, project)
    _seed(client, project, photo_type="RH BOX")  # the box side, whole
    client.post(f"/api/projects/{project.id}/joints/{SHORT}/sheets")

    h = client.get(f"/api/projects/{project.id}/joints/{SHORT}/history").json()

    built = h["sheets"][0]["built_from"]
    assert built and built[0]["photo_type"] == "BOX"
    # The extraction it names is really in the history.
    ids = {v["version"] for v in h["findings_versions"]}
    assert built[0]["version"] in ids


def test_the_recorded_hash_identifies_the_file_in_drive(client, project, drive):
    """Provenance rests on this: a file whose bytes no longer hash to what was
    recorded has been edited since it was produced (ADR-0011)."""
    import hashlib

    _seed(client, project)
    _seed(client, project, photo_type="RH BOX")  # the box side, whole
    client.post(f"/api/projects/{project.id}/joints/{SHORT}/sheets")

    sheet = client.get(f"/api/projects/{project.id}/joints/{SHORT}/history").json()["sheets"][0]
    in_drive = drive.download(sheet["drive_file_id"])
    assert hashlib.sha256(in_drive).hexdigest() == sheet["content_hash"]

    # And the check detects tampering, which is the point of keeping it.
    drive.replace_file(sheet["drive_file_id"], content=b"edited by hand")
    changed = drive.download(sheet["drive_file_id"])
    assert hashlib.sha256(changed).hexdigest() != sheet["content_hash"]


def test_events_record_whether_a_person_or_the_system_acted(client, project):
    _seed(client, project)  # system: nobody asked
    client.post(f"/api/projects/{project.id}/joints/{SHORT}/claim")  # operator

    events = client.get(f"/api/projects/{project.id}/joints/{SHORT}/history").json()["events"]
    by_event = {e["event"]: e for e in events}

    assert by_event["photo.extracted"]["actor"] == "system"
    assert by_event["photo.extracted"]["operator_id"] is None
    assert by_event["joint.claimed"]["actor"] == "operator"
    assert by_event["joint.claimed"]["operator_id"] == DI


def test_a_stranger_cannot_read_a_joints_history(client, project):
    _seed(client, project)
    r = client.get(
        f"/api/projects/{project.id}/joints/{SHORT}/history",
        headers={"Authorization": "Bearer op-stranger"},
    )
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Atomicity — an entry lost to a crash is lost for good
# ---------------------------------------------------------------------------


def test_a_failure_rolls_back_the_change_and_its_entry_together(repo, project):
    """Half a record is worse than none.

    A state change that commits without its audit entry is indistinguishable
    afterwards from one that was never audited at all — and since the trail
    cannot be rebuilt from Drive, nothing later can tell the difference.
    """
    joint = repo.get_or_create_joint(project.id, SHORT)
    photo = repo.add_photo(joint.id, filename="p.jpg")

    before_ext = len(repo.extractions)
    before_audit = len(repo.audit)

    original = repo.add_audit

    def exploding(*a, **kw):
        raise RuntimeError("audit write failed")

    repo.add_audit = exploding
    try:
        with pytest.raises(RuntimeError), repo.transaction():
            repo.add_extraction(photo.id, "operator", {"findings": []}, "BOX")
            repo.add_audit("findings.edited", "operator")
    finally:
        repo.add_audit = original

    # The findings went back with the entry that failed to record them.
    assert len(repo.extractions) == before_ext
    assert len(repo.audit) == before_audit


def test_a_successful_block_commits_both(repo):
    before = len(repo.audit)

    with repo.transaction():
        repo.add_member("proj-x", "op-x", "viewer")
        repo.add_audit("thing.happened", "operator", project_id="proj-x")

    assert ("proj-x", "op-x") in repo.members
    assert len(repo.audit) == before + 1


def test_nested_transactions_do_not_commit_early(repo):
    """An inner block joining an outer one must not escape its rollback.

    Service functions call each other, so a nested block is normal. If the
    inner one committed on its own, an outer failure would leave exactly the
    half-written state transactions exist to prevent.
    """
    before = dict(repo.members)

    with pytest.raises(RuntimeError), repo.transaction():
        repo.add_member("proj-x", "op-outer", "viewer")
        with repo.transaction():
            repo.add_member("proj-x", "op-inner", "viewer")
        raise RuntimeError("outer fails after the inner block finished")

    assert repo.members == before  # neither survived


# ---------------------------------------------------------------------------
# Completeness, checked structurally
# ---------------------------------------------------------------------------

APP = pathlib.Path(__file__).resolve().parent.parent / "app"
# The worker is checked as well as the core: it approves sheets with
# nobody watching. And merit.py, because what reaches Merit is the third
# thing ADR-0008 promises the trail can answer.
CHECKED = [
    *sorted((APP / "inspection").glob("*.py")),
    APP / "worker" / "run.py",
    APP / "worker" / "processing.py",
    APP / "merit.py",
    APP / "drive_sync.py",
    APP / "projects.py",
    *sorted((APP / "reports").glob("*.py")),
    APP / "admin.py",
]
MUTATORS = (
    "add_extraction",
    "add_sheet",
    "set_claim",
    "release_claim",
    "approve_sheets",
    "set_project_merit_site",
    "set_joint_serial",
    "start_merit_upload",
    "set_merit_inspection",
    "finish_merit_upload",
    "create_project",
    "add_member",
    "remove_member",
    "set_project_autonomy",
    "set_project_timezone",
    "add_daily_report",
)


def _state_changing_functions():
    for path in CHECKED:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                # Private helpers too: a write split out of a public function
                # must still record itself.
                body = ast.unparse(node)
                if any(f".{m}(" in body for m in MUTATORS):
                    yield f"{path.name}:{node.name}", body


def test_there_are_state_changing_functions_to_check():
    names = [n for n, _ in _state_changing_functions()]
    assert len(names) >= 9
    assert "run.py:_autonomous_gate" in names
    assert "merit.py:upload_joint" in names


def test_every_state_change_is_recorded():
    unaudited = [n for n, body in _state_changing_functions() if "add_audit" not in body]
    assert not unaudited, f"these change state without recording it: {unaudited}"


def test_every_state_change_is_recorded_atomically():
    """Auditing is not enough if the entry can be lost separately."""
    loose = [n for n, body in _state_changing_functions() if "repo.transaction()" not in body]
    assert not loose, f"these audit outside a transaction: {loose}"
