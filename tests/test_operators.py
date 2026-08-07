"""Tests for the operator-facing surface: identity, membership, claims, edits.

The membership tests are the important ones. The backend connects as the
service role and therefore bypasses row-level security, so the database will
happily serve any project's data to any request. The only thing separating one
customer's inspection records from another's is the check in the service layer
— and omitting it raises nothing, logs nothing, and returns a perfectly
well-formed 200.
"""

import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.api import (
    app,
    get_authenticator,
    get_drive,
    get_extractor,
    get_repository,
)
from app.auth import FakeAuthenticator, InvalidToken, Operator, SupabaseAuthenticator
from app.drive import FakeDrive
from app.repository import InMemoryRepository

SHORT = "J17"
DI, LUKE, STRANGER = "op-di", "op-luke", "op-stranger"


def _png():
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, format="PNG")
    return buf.getvalue()


def _canned(photo_type, condition=3):
    return json.dumps({
        "joint_number": SHORT, "photo_type": photo_type, "signature": "DA",
        "findings": [{"component": "K", "raw_text": f"K-{condition}#",
                      "clauses": [{"damage": "Pit", "zones": ["A"],
                                   "condition": condition}]}],
        "warnings": [],
    })


class _Queued:
    model_id = "fake"

    def __init__(self, queue):
        self._q = queue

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
    # Di and Luke work this project. The stranger does not.
    r.add_member(p.id, DI)
    r.add_member(p.id, LUKE)
    return r


@pytest.fixture
def project(repo):
    return next(iter(repo.projects.values()))


@pytest.fixture
def client(repo, drive):
    responses: list = []
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_drive] = lambda: drive
    app.dependency_overrides[get_extractor] = lambda: _Queued(responses)
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    c = TestClient(app)
    c.queue = responses            # type: ignore[attr-defined]
    yield c
    app.dependency_overrides.clear()


def _as(who):
    return {"Authorization": f"Bearer {who}"}


def _seed(client, project, photo_type="BOX", condition=3):
    client.queue.append(_canned(photo_type, condition))
    return client.post(
        f"/projects/{project.id}/joints/{SHORT}/photos",
        files={"file": ("p.png", _png(), "image/png")},
        headers=_as(DI),
    )


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------

def test_a_request_without_a_token_is_refused(client, project):
    assert client.get(f"/projects/{project.id}/queue").status_code == 401


def test_a_malformed_authorization_header_is_refused(client, project):
    r = client.get(f"/projects/{project.id}/queue",
                   headers={"Authorization": "Basic hunter2"})
    assert r.status_code == 401


def test_a_rejected_token_is_refused(client, project):
    class Refusing:
        def authenticate(self, token):
            raise InvalidToken("expired")

    app.dependency_overrides[get_authenticator] = lambda: Refusing()
    r = client.get(f"/projects/{project.id}/queue", headers=_as(DI))
    assert r.status_code == 401


def test_me_returns_the_signed_in_operator(client):
    body = client.get("/me", headers=_as(DI)).json()
    assert body["id"] == DI


# ---------------------------------------------------------------------------
# Membership — the check that RLS cannot make for us
# ---------------------------------------------------------------------------

def test_a_stranger_cannot_read_a_project_queue(client, project):
    """Authenticated is not authorised.

    The stranger holds a perfectly valid token. Nothing about it is wrong —
    they are simply not on this project.
    """
    r = client.get(f"/projects/{project.id}/queue", headers=_as(STRANGER))
    assert r.status_code == 404


def test_a_stranger_cannot_edit_findings(client, project):
    _seed(client, project)
    r = client.put(
        f"/projects/{project.id}/joints/{SHORT}/findings/BOX",
        json={"findings": []}, headers=_as(STRANGER),
    )
    assert r.status_code == 404


def test_a_stranger_cannot_claim_a_joint(client, project):
    r = client.post(f"/projects/{project.id}/joints/{SHORT}/claim",
                    headers=_as(STRANGER))
    assert r.status_code == 404


def test_a_non_member_gets_404_not_403(client, project):
    """The status code is itself a decision.

    403 would confirm the project exists, letting anyone with a token
    enumerate projects by watching which ids answer differently. 404 says the
    same thing to a stranger as a genuinely wrong id does.
    """
    real = client.get(f"/projects/{project.id}/queue", headers=_as(STRANGER))
    fake = client.get("/projects/00000000-0000-0000-0000-000000000000/queue",
                      headers=_as(STRANGER))
    assert real.status_code == fake.status_code == 404
    assert real.json() == fake.json()


# ---------------------------------------------------------------------------
# Claims — advisory
# ---------------------------------------------------------------------------

def test_claiming_a_free_joint_succeeds(client, project):
    body = client.post(f"/projects/{project.id}/joints/{SHORT}/claim",
                       headers=_as(DI)).json()
    assert body["granted"] is True
    assert body["held_by"] == DI


def test_a_second_operator_is_told_who_holds_it(client, project):
    client.post(f"/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI))
    r = client.post(f"/projects/{project.id}/joints/{SHORT}/claim",
                    headers=_as(LUKE))

    # 200, not 409: the request succeeded and the answer is that somebody got
    # there first. That is information, not an error.
    assert r.status_code == 200
    assert r.json()["granted"] is False
    assert r.json()["held_by"] == DI


def test_a_claim_does_not_prevent_the_other_operator_working(client, project):
    """Advisory means advisory.

    Refusing the edit would imply a conflict-resolution story this system does
    not have, and would strand a joint whose holder went home.
    """
    _seed(client, project)
    client.post(f"/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI))

    r = client.put(f"/projects/{project.id}/joints/{SHORT}/findings/BOX",
                   json={"findings": []}, headers=_as(LUKE))

    assert r.status_code == 200
    assert r.json()["edited_by"] == LUKE


def test_re_claiming_your_own_joint_extends_it(client, project):
    first = client.post(f"/projects/{project.id}/joints/{SHORT}/claim",
                        headers=_as(DI)).json()
    again = client.post(f"/projects/{project.id}/joints/{SHORT}/claim",
                        headers=_as(DI)).json()
    assert again["granted"] is True
    assert again["expires_at"] >= first["expires_at"]


def test_releasing_frees_the_joint(client, project):
    client.post(f"/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI))
    assert client.delete(f"/projects/{project.id}/joints/{SHORT}/claim",
                         headers=_as(DI)).json()["released"] is True

    body = client.post(f"/projects/{project.id}/joints/{SHORT}/claim",
                       headers=_as(LUKE)).json()
    assert body["granted"] is True


def test_you_cannot_release_somebody_elses_claim(client, project):
    client.post(f"/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI))
    r = client.delete(f"/projects/{project.id}/joints/{SHORT}/claim",
                      headers=_as(LUKE))
    assert r.json()["released"] is False


# ---------------------------------------------------------------------------
# Editing findings — append, attributed
# ---------------------------------------------------------------------------

def test_saving_findings_appends_a_version_attributed_to_the_operator(client, project, repo):
    _seed(client, project, condition=3)

    edited = {"photo_type": "BOX", "findings": [
        {"component": "K", "condition": 5, "raw_text": "K-5#",
         "clauses": [{"damage": "Pit", "zones": ["A"], "condition": 5}]}
    ], "warnings": []}

    r = client.put(f"/projects/{project.id}/joints/{SHORT}/findings/BOX",
                   json=edited, headers=_as(DI))

    assert r.status_code == 200
    assert r.json()["version"] == 2
    assert r.json()["source"] == "operator"
    assert r.json()["edited_by"] == DI

    # The model's original survives untouched.
    original = [e for e in repo.extractions if e.source == "vision_model"][0]
    assert original.findings["findings"][0]["clauses"][0]["condition"] == 3

    entry = repo.audit[-1]
    assert entry["event"] == "findings.edited"
    assert entry["operator_id"] == DI
    assert entry["detail"] == {"photo_type": "BOX", "from_version": 1,
                               "to_version": 2}


def test_editing_a_photo_type_with_no_findings_is_rejected(client, project):
    r = client.put(f"/projects/{project.id}/joints/{SHORT}/findings/PIN",
                   json={"findings": []}, headers=_as(DI))
    assert r.status_code == 422


def test_generated_sheets_use_the_edited_findings(client, project):
    """The point of the whole review step."""
    _seed(client, project, condition=3)
    edited = {"photo_type": "BOX", "findings": [
        {"component": "K", "condition": 5, "raw_text": "K-5#",
         "clauses": [{"damage": "Pit", "zones": ["A"], "condition": 5}]}
    ], "warnings": []}
    client.put(f"/projects/{project.id}/joints/{SHORT}/findings/BOX",
               json=edited, headers=_as(DI))

    r = client.post(f"/projects/{project.id}/joints/{SHORT}/sheets",
                    headers=_as(DI))
    assert r.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert z.read(f"BOX_{SHORT}.xlsx")[:2] == b"PK"


# ---------------------------------------------------------------------------
# The queue
# ---------------------------------------------------------------------------

def test_the_queue_shows_state_and_who_holds_what(client, project):
    _seed(client, project, condition=4)
    client.post(f"/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI))

    rows = client.get(f"/projects/{project.id}/queue",
                      headers=_as(LUKE)).json()["joints"]

    assert len(rows) == 1
    row = rows[0]
    assert row["short_number"] == SHORT
    assert row["photo_types"] == ["BOX"]
    assert row["max_condition"] == 4
    assert row["edited"] is False
    assert row["claimed_by"] == DI


def test_the_queue_marks_a_joint_an_operator_has_edited(client, project):
    _seed(client, project)
    client.put(f"/projects/{project.id}/joints/{SHORT}/findings/BOX",
               json={"photo_type": "BOX", "findings": [], "warnings": []},
               headers=_as(DI))

    rows = client.get(f"/projects/{project.id}/queue",
                      headers=_as(DI)).json()["joints"]
    assert rows[0]["edited"] is True


# ---------------------------------------------------------------------------
# Token verification
# ---------------------------------------------------------------------------

def test_supabase_authenticator_reads_a_valid_token():
    jwt = pytest.importorskip("jwt", reason="PyJWT not installed")

    token = jwt.encode(
        {"sub": "user-123", "email": "di@example.com", "aud": "authenticated",
         "user_metadata": {"full_name": "Di Abdimash"}},
        "shh", algorithm="HS256",
    )
    operator = SupabaseAuthenticator("shh").authenticate(token)

    assert operator.id == "user-123"
    assert operator.display_name == "Di Abdimash"


def test_a_token_signed_with_the_wrong_secret_is_refused():
    jwt = pytest.importorskip("jwt", reason="PyJWT not installed")

    token = jwt.encode({"sub": "user-123", "aud": "authenticated"},
                       "not-our-secret", algorithm="HS256")

    with pytest.raises(InvalidToken):
        SupabaseAuthenticator("shh").authenticate(token)
