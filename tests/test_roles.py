"""Roles, per project (ADR-0014): what each may and may not do.

A refusal to a member is 403 — they can see the project, so there is nothing
to hide. A refusal to a stranger is still 404. Each role includes the ones
before it: viewer < editor < reviewer < admin.
"""

import pytest
from fastapi.testclient import TestClient

from app.access import role_allows
from app.deps import get_authenticator, get_drive, get_extractor, get_merit, get_repository
from app.inspection.joint import joint_status
from app.main import app
from app.repository import JointOverview

from fakes import FakeAuthenticator, FakeDrive, FakeMerit, InMemoryRepository

SHORT = "J17"
BOX = {
    "photo_type": "BOX",
    "warnings": [],
    "findings": [
        {
            "component": "K",
            "condition": 3,
            "raw_text": "K-3#",
            "clauses": [{"damage": "Pit", "zones": ["A"], "condition": 3}],
        }
    ],
}


@pytest.fixture
def repo():
    r = InMemoryRepository()
    p = r.create_project("Rig A", "HMF")
    for role in ("viewer", "editor", "reviewer", "admin"):
        r.add_member(p.id, f"op-{role}", role)
    joint = r.get_or_create_joint(p.id, SHORT)
    photo = r.add_photo(joint.id, filename="box.jpg")
    r.add_extraction(photo.id, "vision_model", BOX, "BOX")
    return r


@pytest.fixture
def project(repo):
    return next(iter(repo.projects.values()))


@pytest.fixture
def client(repo):
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_drive] = lambda: FakeDrive()
    app.dependency_overrides[get_extractor] = lambda: None
    app.dependency_overrides[get_merit] = lambda: FakeMerit()
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    yield TestClient(app)
    app.dependency_overrides.clear()


def _as(who):
    return {"Authorization": f"Bearer op-{who}"}


def _calls(project_id):
    base = f"/api/projects/{project_id}"
    joint = f"{base}/joints/{SHORT}"
    return {
        "read the queue": ("get", f"{base}/queue", None),
        "read a joint's history": ("get", f"{joint}/history", None),
        "claim a joint": ("post", f"{joint}/claim", None),
        "correct findings": ("put", f"{joint}/findings/BOX", BOX),
        "rebuild sheets": ("post", f"{joint}/sheets", None),
        "approve": ("post", f"{joint}/approve", {"BOX": "x"}),
        "upload to Merit": ("post", f"{joint}/merit-upload", None),
        "set the Merit site": ("put", f"{base}/merit-site", {"site_id": "s"}),
        "import serials": ("put", f"{base}/serials", {SHORT: "SER"}),
    }


# The least role each action needs.
NEEDS = {
    "read the queue": "viewer",
    "read a joint's history": "viewer",
    "claim a joint": "editor",
    "correct findings": "editor",
    "rebuild sheets": "editor",
    "approve": "reviewer",
    "upload to Merit": "reviewer",
    "set the Merit site": "admin",
    "import serials": "admin",
}


@pytest.mark.parametrize("who", ["viewer", "editor", "reviewer", "admin"])
@pytest.mark.parametrize("action", list(NEEDS))
def test_each_role_can_do_exactly_what_it_should(client, repo, project, who, action):
    method, url, body = _calls(project.id)[action]
    kwargs = {"json": body} if body is not None else {}
    headers = _as(who)
    if action == "correct findings":
        joint = repo.find_joint(project.id, SHORT)
        headers["If-Match"] = repo.latest_extractions(joint.id)["BOX"].id

    r = getattr(client, method)(url, headers=headers, **kwargs)

    allowed = role_allows(who, NEEDS[action])
    if allowed:
        # Allowed through the gate; the action itself may still refuse for
        # its own reasons (409 for an unapproved upload, and so on).
        assert r.status_code != 403, (who, action, r.text)
    else:
        assert r.status_code == 403, (who, action, r.status_code, r.text)
        assert NEEDS[action] in r.json()["detail"]


def test_a_stranger_is_told_nothing_exists(client, project):
    r = client.get(f"/api/projects/{project.id}/queue", headers=_as("stranger"))
    assert r.status_code == 404


def test_a_refused_change_leaves_nothing_behind(client, repo, project):
    before = len(repo.extractions), len(repo.audit)

    client.put(
        f"/api/projects/{project.id}/joints/{SHORT}/findings/BOX", headers=_as("viewer"), json=BOX
    )

    assert (len(repo.extractions), len(repo.audit)) == before


def test_a_membership_needs_a_real_role(repo, project):
    with pytest.raises(ValueError):
        repo.add_member(project.id, "op-x", "superuser")


def test_changing_a_role_replaces_it(repo, project):
    repo.add_member(project.id, "op-viewer", "reviewer")
    assert repo.member_role(project.id, "op-viewer") == "reviewer"


def test_projects_are_listed_with_the_role_held(repo, project):
    other = repo.create_project("Rig B", "FTH")
    repo.add_member(other.id, "op-editor", "admin")

    assert [(p.name, role) for p, role in repo.projects_for("op-editor")] == [
        ("Rig A", "editor"),
        ("Rig B", "admin"),
    ]


# ---------------------------------------------------------------------------
# Where a joint has got to
# ---------------------------------------------------------------------------


def _row(**kw):
    base = dict(
        joint_id="j",
        short_number="J1",
        serial_number=None,
        photos=0,
        photos_read=0,
        photo_types=(),
        edited=False,
        finding_count=0,
        warning_count=0,
        max_condition=None,
        sheet_types=(),
        all_approved=False,
        merit_status=None,
        claimed_by=None,
    )
    base.update(kw)
    return JointOverview(**base)


ALL = ("BOX", "MAIN_TUBE", "PIN")


@pytest.mark.parametrize(
    "row,expected",
    [
        (_row(), "no_photos"),
        (_row(photos=4), "found"),
        (_row(photos=4, photos_read=2), "reading"),
        (_row(photos=4, photos_read=4), "read"),
        (_row(photos=4, photos_read=4, sheet_types=ALL), "sheets_ready"),
        (
            _row(photos=4, photos_read=4, sheet_types=("BOX", "PIN"), all_approved=True),
            "side_done",
        ),  # approved, but not a full set: a sheet is still to come
        (_row(photos=2, photos_read=2, sheet_types=("BOX",)), "side_done"),
        (_row(photos=4, photos_read=4, sheet_types=ALL, all_approved=True), "approved"),
        (_row(sheet_types=ALL, all_approved=True, merit_status="pending"), "upload_pending"),
        (_row(sheet_types=ALL, all_approved=True, merit_status="failed"), "upload_failed"),
        (_row(sheet_types=ALL, all_approved=True, merit_status="saved"), "uploaded"),
        (_row(sheet_types=ALL, all_approved=True, merit_status="abandoned"), "approved"),
    ],
)
def test_joint_status(row, expected):
    assert joint_status(row) == expected


def test_the_queue_reports_status_and_counts(client, project):
    [row] = client.get(f"/api/projects/{project.id}/queue", headers=_as("viewer")).json()["joints"]

    assert row["status"] == "read"  # uploaded directly: no Drive version to lag
    assert row["photo_types"] == ["BOX"]
    assert row["finding_count"] == 1
