"""Tests for the operator-facing surface: identity, membership, claims, edits.

The membership tests are the important ones. The backend connects as the
service role and therefore bypasses row-level security, so the database will
happily serve any project's data to any request. The only thing separating one
customer's inspection records from another's is the role check in the core
— and omitting it raises nothing, logs nothing, and returns a perfectly
well-formed 200.
"""

import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.access import InvalidToken
from app.adapters.supabase_auth import SupabaseAuthenticator
from app.deps import get_authenticator, get_drive, get_extractor, get_repository
from app.main import app

from fakes import FakeAuthenticator, FakeDrive, InMemoryRepository

SHORT = "J17"
DI, LUKE, STRANGER = "op-di", "op-luke", "op-stranger"


def _png():
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, format="PNG")
    return buf.getvalue()


def _if_match(client, project, who, photo_type="BOX"):
    """The current version of a photo, as an API client learns it: from the
    history, which lists every version's extraction_id."""
    history = client.get(
        f"/api/projects/{project.id}/joints/{SHORT}/history", headers=_as(who)
    ).json()
    latest = [v for v in history["findings_versions"] if v["photo_type"] == photo_type][-1]
    return {"If-Match": latest["extraction_id"]}


def _canned(photo_type, condition=3):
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
    r.add_member(p.id, DI, "admin")
    r.add_member(p.id, LUKE, "editor")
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
    c.queue = responses  # type: ignore[attr-defined]
    yield c
    app.dependency_overrides.clear()


def _as(who):
    return {"Authorization": f"Bearer {who}"}


def _seed(client, project, photo_type="BOX", condition=3):
    client.queue.append(_canned(photo_type, condition))
    return client.post(
        f"/api/projects/{project.id}/joints/{SHORT}/photos",
        files={"file": ("p.png", _png(), "image/png")},
        headers=_as(DI),
    )


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


def test_a_request_without_a_token_is_refused(client, project):
    assert client.get(f"/api/projects/{project.id}/queue").status_code == 401


def test_a_malformed_authorization_header_is_refused(client, project):
    r = client.get(f"/api/projects/{project.id}/queue", headers={"Authorization": "Basic hunter2"})
    assert r.status_code == 401


def test_a_rejected_token_is_refused(client, project):
    class Refusing:
        def authenticate(self, token):
            raise InvalidToken("expired")

    app.dependency_overrides[get_authenticator] = lambda: Refusing()
    r = client.get(f"/api/projects/{project.id}/queue", headers=_as(DI))
    assert r.status_code == 401


def test_me_returns_the_signed_in_operator(client):
    body = client.get("/api/me", headers=_as(DI)).json()
    assert body["id"] == DI


# ---------------------------------------------------------------------------
# Membership — the check that RLS cannot make for us
# ---------------------------------------------------------------------------


def test_a_stranger_cannot_read_a_project_queue(client, project):
    """Authenticated is not authorised.

    The stranger holds a perfectly valid token. Nothing about it is wrong —
    they are simply not on this project.
    """
    r = client.get(f"/api/projects/{project.id}/queue", headers=_as(STRANGER))
    assert r.status_code == 404


def test_a_stranger_cannot_edit_findings(client, project):
    _seed(client, project)
    r = client.put(
        f"/api/projects/{project.id}/joints/{SHORT}/findings/BOX",
        json={"findings": []},
        headers=_as(STRANGER),
    )
    assert r.status_code == 404


def test_a_stranger_cannot_claim_a_joint(client, project):
    r = client.post(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(STRANGER))
    assert r.status_code == 404


def test_a_non_member_gets_404_not_403(client, project):
    """The status code is itself a decision.

    403 would confirm the project exists, letting anyone with a token
    enumerate projects by watching which ids answer differently. 404 says the
    same thing to a stranger as a genuinely wrong id does.
    """
    real = client.get(f"/api/projects/{project.id}/queue", headers=_as(STRANGER))
    fake = client.get(
        "/api/projects/00000000-0000-0000-0000-000000000000/queue", headers=_as(STRANGER)
    )
    assert real.status_code == fake.status_code == 404
    assert real.json() == fake.json()


# ---------------------------------------------------------------------------
# Claims — advisory
# ---------------------------------------------------------------------------


def test_claiming_a_free_joint_succeeds(client, project):
    body = client.post(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI)).json()
    assert body["granted"] is True
    assert body["held_by"] == DI


def test_a_second_operator_is_told_who_holds_it(client, project):
    client.post(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI))
    r = client.post(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(LUKE))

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
    client.post(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI))

    r = client.put(
        f"/api/projects/{project.id}/joints/{SHORT}/findings/BOX",
        json={"findings": []},
        headers={**_as(LUKE), **_if_match(client, project, LUKE)},
    )

    assert r.status_code == 200
    assert r.json()["edited_by"] == LUKE


def test_re_claiming_your_own_joint_extends_it(client, project):
    first = client.post(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI)).json()
    again = client.post(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI)).json()
    assert again["granted"] is True
    assert again["expires_at"] >= first["expires_at"]


def test_releasing_frees_the_joint(client, project):
    client.post(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI))
    assert (
        client.delete(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI)).json()[
            "released"
        ]
        is True
    )

    body = client.post(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(LUKE)).json()
    assert body["granted"] is True


def test_you_cannot_release_somebody_elses_claim(client, project):
    client.post(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI))
    r = client.delete(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(LUKE))
    assert r.json()["released"] is False


# ---------------------------------------------------------------------------
# Editing findings — append, attributed
# ---------------------------------------------------------------------------


def test_saving_findings_appends_a_version_attributed_to_the_operator(client, project, repo):
    _seed(client, project, condition=3)

    edited = {
        "photo_type": "BOX",
        "findings": [
            {
                "component": "K",
                "condition": 5,
                "raw_text": "K-5#",
                "clauses": [{"damage": "Pit", "zones": ["A"], "condition": 5}],
            }
        ],
        "warnings": [],
    }

    r = client.put(
        f"/api/projects/{project.id}/joints/{SHORT}/findings/BOX",
        json=edited,
        headers={**_as(DI), **_if_match(client, project, DI)},
    )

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
    assert {"photo_type": "BOX", "from_version": 1, "to_version": 2}.items() <= entry[
        "detail"
    ].items()


def test_editing_a_photo_type_with_no_findings_is_rejected(client, project):
    _seed(client, project)  # a joint with a BOX reading, no PIN
    r = client.put(
        f"/api/projects/{project.id}/joints/{SHORT}/findings/PIN",
        json={"findings": []},
        headers={**_as(DI), "If-Match": "any"},
    )
    assert r.status_code == 422


def test_generated_sheets_use_the_edited_findings(client, project):
    """The point of the whole review step."""
    _seed(client, project, condition=3)
    _seed(client, project, "RH BOX")  # the box side, whole: its sheet can be built
    edited = {
        "photo_type": "BOX",
        "findings": [
            {
                "component": "K",
                "condition": 5,
                "raw_text": "K-5#",
                "clauses": [{"damage": "Pit", "zones": ["A"], "condition": 5}],
            }
        ],
        "warnings": [],
    }
    client.put(
        f"/api/projects/{project.id}/joints/{SHORT}/findings/BOX",
        json=edited,
        headers={**_as(DI), **_if_match(client, project, DI)},
    )

    r = client.post(f"/api/projects/{project.id}/joints/{SHORT}/sheets", headers=_as(DI))
    assert r.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert z.read(f"BOX_{SHORT}.xlsx")[:2] == b"PK"


# ---------------------------------------------------------------------------
# The queue
# ---------------------------------------------------------------------------


def test_the_queue_shows_state_and_who_holds_what(client, project):
    _seed(client, project, condition=4)
    client.post(f"/api/projects/{project.id}/joints/{SHORT}/claim", headers=_as(DI))

    rows = client.get(f"/api/projects/{project.id}/queue", headers=_as(LUKE)).json()["joints"]

    assert len(rows) == 1
    row = rows[0]
    assert row["short_number"] == SHORT
    assert row["photo_types"] == ["BOX"]
    assert row["max_condition"] == 4
    assert row["edited"] is False
    assert row["claimed_by"] == DI


def test_the_queue_marks_a_joint_an_operator_has_edited(client, project):
    _seed(client, project)
    client.put(
        f"/api/projects/{project.id}/joints/{SHORT}/findings/BOX",
        json={"photo_type": "BOX", "findings": [], "warnings": []},
        headers={**_as(DI), **_if_match(client, project, DI)},
    )

    rows = client.get(f"/api/projects/{project.id}/queue", headers=_as(DI)).json()["joints"]
    assert rows[0]["edited"] is True


# ---------------------------------------------------------------------------
# Token verification
# ---------------------------------------------------------------------------

# Signed the way a Supabase project created since late 2025 signs: ES256,
# public key published as JWKS. The JWKS client is replaced, not the
# verification — the real PyJWT decode runs on every token here.

PROJECT = "https://abc.supabase.co"
LEGACY_SECRET = "legacy-project-shared-secret-32-bytes"


def _ec_key():
    from cryptography.hazmat.primitives.asymmetric import ec

    return ec.generate_private_key(ec.SECP256R1())


class _Keys:
    """Answers JWKS lookups with a known public key."""

    def __init__(self, public_key):
        self.key = public_key

    def get_signing_key_from_jwt(self, token):
        return self


def _claims(**extra):
    return {
        "sub": "user-123",
        "email": "di@example.com",
        "aud": "authenticated",
        "iss": f"{PROJECT}/auth/v1",
        "user_metadata": {"full_name": "Di Abdimash"},
        **extra,
    }


def _signed(private_key, **extra):
    import jwt

    return jwt.encode(_claims(**extra), private_key, algorithm="ES256", headers={"kid": "k1"})


def _auth(public_key=None, legacy_secret=None):
    return SupabaseAuthenticator(
        PROJECT, legacy_secret=legacy_secret, jwks_client=_Keys(public_key)
    )


def test_a_token_signed_with_the_projects_key_is_accepted():
    key = _ec_key()

    operator = _auth(key.public_key()).authenticate(_signed(key))

    assert operator.id == "user-123"
    assert operator.display_name == "Di Abdimash"


def test_a_token_from_a_slightly_fast_clock_is_accepted():
    """Found on the first real sign-in: Supabase's clock ran a second ahead
    of ours, and a token "issued in the future" was refused."""
    import time

    key = _ec_key()
    token = _signed(key, iat=int(time.time()) + 5)

    assert _auth(key.public_key()).authenticate(token).id == "user-123"


def test_a_token_issued_well_in_the_future_is_still_refused():
    import time

    key = _ec_key()
    token = _signed(key, iat=int(time.time()) + 600)

    with pytest.raises(InvalidToken):
        _auth(key.public_key()).authenticate(token)


def test_an_expired_token_is_refused():
    import time

    key = _ec_key()
    token = _signed(key, exp=int(time.time()) - 600)

    with pytest.raises(InvalidToken):
        _auth(key.public_key()).authenticate(token)


def test_a_token_signed_with_some_other_key_is_refused():
    ours, theirs = _ec_key(), _ec_key()

    with pytest.raises(InvalidToken):
        _auth(ours.public_key()).authenticate(_signed(theirs))


def test_a_token_from_another_supabase_project_is_refused():
    """Validly signed, by a key we would trust, but not issued for us."""
    key = _ec_key()
    token = _signed(key, iss="https://someone-else.supabase.co/auth/v1")

    with pytest.raises(InvalidToken):
        _auth(key.public_key()).authenticate(token)


def test_an_unsigned_token_is_refused():
    import jwt

    token = jwt.encode(_claims(), None, algorithm="none")

    with pytest.raises(InvalidToken):
        _auth(_ec_key().public_key()).authenticate(token)


def test_hs256_is_refused_unless_a_legacy_secret_is_configured():
    """Otherwise anyone could pick HS256 and sign with a key they chose."""
    import jwt

    token = jwt.encode(_claims(), "any-secret-the-attacker-picked-32b!", algorithm="HS256")

    with pytest.raises(InvalidToken):
        _auth(_ec_key().public_key()).authenticate(token)


def test_legacy_projects_still_work_with_their_shared_secret():
    import jwt

    token = jwt.encode(_claims(), LEGACY_SECRET, algorithm="HS256")

    assert _auth(legacy_secret=LEGACY_SECRET).authenticate(token).id == "user-123"


def test_a_token_signed_with_the_wrong_secret_is_refused():
    import jwt

    token = jwt.encode(_claims(), "a-different-secret-of-proper-length-xx", algorithm="HS256")

    with pytest.raises(InvalidToken):
        _auth(legacy_secret=LEGACY_SECRET).authenticate(token)


# ---------------------------------------------------------------------------
# The API corrects by the same rules as the pages
# ---------------------------------------------------------------------------


def test_an_api_correction_must_name_the_version_it_corrects(client, project):
    _seed(client, project)
    r = client.put(
        f"/api/projects/{project.id}/joints/{SHORT}/findings/BOX",
        json={"findings": []},
        headers=_as(DI),
    )
    assert r.status_code == 428


def test_an_api_correction_to_a_version_that_moved_on_is_refused(client, project):
    _seed(client, project)
    stale = _if_match(client, project, DI)
    client.put(
        f"/api/projects/{project.id}/joints/{SHORT}/findings/BOX",
        json={"findings": []},
        headers={**_as(DI), **stale},
    )

    r = client.put(
        f"/api/projects/{project.id}/joints/{SHORT}/findings/BOX",
        json={"findings": []},
        headers={**_as(LUKE), **stale},
    )

    assert r.status_code == 412
