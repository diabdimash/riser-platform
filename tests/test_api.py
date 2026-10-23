"""Tests for the HTTP layer.

Both dependencies are overridden — the repository with the in-memory one, the
vision extractor with a fake — so these exercise real request handling with no
database, no network and no API key.
"""

import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.deps import get_authenticator, get_drive, get_extractor, get_repository
from app.main import app

from fakes import FakeAuthenticator, FakeDrive, InMemoryRepository

SHORT = "J17"
OPERATOR = "op-test"


def _png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, format="PNG")
    return buf.getvalue()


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
def drive():
    return FakeDrive()


@pytest.fixture
def repo(drive):
    """A project whose Drive folder exists, so generated sheets are filed."""
    r = InMemoryRepository()
    root = drive.add_folder("Rig A")
    p = r.create_project("Rig A", "HMF", drive_folder_id=root)
    r.add_member(p.id, OPERATOR, "admin")
    return r


class _QueuedExtractor:
    """A fake that consumes from a queue shared with the test.

    Two things make this different from ``FakeVisionExtractor``, and both
    matter here. It holds the test's list by reference rather than copying it,
    so a test can queue replies after the client is built. And it pops when
    ``extract`` is actually *called* rather than when it is constructed —
    FastAPI resolves dependencies before the handler body runs, so a request
    rejected during validation still builds one of these. Popping on call keeps
    the queue an accurate record of what the model really saw.
    """

    model_id = "fake-vision-model"

    def __init__(self, queue: list):
        self._queue = queue

    def extract(self, img, prompt):
        if not self._queue:
            raise AssertionError("the vision model was called but no canned response was queued")
        return self._queue.pop(0)


@pytest.fixture
def client(repo, drive):
    """A client wired to the in-memory repository and a queue of canned replies.

    ``client.queue`` is a list the test appends to before each upload; each
    call to the model consumes one.
    """
    responses: list = []

    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_extractor] = lambda: _QueuedExtractor(responses)
    app.dependency_overrides[get_drive] = lambda: drive
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    # Every project-scoped route needs a signed-in operator, so the client
    # carries one by default. Tests about *refusing* requests set their own.
    c = TestClient(app, headers={"Authorization": f"Bearer {OPERATOR}"})
    c.queue = responses  # type: ignore[attr-defined]
    yield c
    app.dependency_overrides.clear()


@pytest.fixture
def project(repo):
    return next(iter(repo.projects.values()))


def _upload(client, project, photo_type, **kw):
    client.queue.append(_canned(photo_type, **kw))
    return client.post(
        f"/api/projects/{project.id}/joints/{SHORT}/photos",
        files={"file": ("photo.png", _png_bytes(), "image/png")},
    )


# ---------------------------------------------------------------------------


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_uploading_a_photo_returns_what_was_found(client, project):
    r = _upload(client, project, "BOX")

    assert r.status_code == 201
    body = r.json()
    assert body["photo_type"] == "BOX"
    assert body["version"] == 1
    assert body["finding_count"] == 1


def test_uploading_to_an_unknown_project_is_404(client):
    client.queue.append(_canned("BOX"))
    r = client.post(
        "/api/projects/does-not-exist/joints/J17/photos",
        files={"file": ("photo.png", _png_bytes(), "image/png")},
    )
    assert r.status_code == 404


def test_a_file_that_is_not_an_image_is_rejected_without_calling_the_model(client, project):
    """Vision calls cost money; a file we can't even open must not incur one."""
    client.queue.append(_canned("BOX"))

    r = client.post(
        f"/api/projects/{project.id}/joints/{SHORT}/photos",
        files={"file": ("notes.txt", b"this is not a picture", "text/plain")},
    )

    assert r.status_code == 400
    assert len(client.queue) == 1  # the reply is still there: never called
    assert client.queue[0] is not None


def test_generating_sheets_returns_a_zip_of_real_spreadsheets(client, project):
    # One side done, both of its photos: its sheet, and only its sheet.
    _upload(client, project, "BOX")
    _upload(client, project, "RH BOX", component="C", condition=2)

    r = client.post(f"/api/projects/{project.id}/joints/{SHORT}/sheets")

    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"

    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        names = z.namelist()
        assert sorted(names) == [f"BOX_{SHORT}.xlsx"]
        for n in names:
            assert z.read(n)[:2] == b"PK"  # each entry is itself an xlsx

    # The hashes of what was sent travel with the response, so a caller can
    # record exactly what it received without opening the archive.
    hashes = dict(p.split("=") for p in r.headers["x-sheet-hashes"].split(","))
    assert set(hashes) == {"BOX"}
    assert all(len(h) == 64 for h in hashes.values())


def test_half_a_side_builds_no_sheet(client, project):
    """A BOX photo without its RH BOX would make a sheet that reads the
    missing photo's components as findings: it waits for the pair."""
    _upload(client, project, "BOX")
    _upload(client, project, "PIN", component="C", condition=2)

    r = client.post(f"/api/projects/{project.id}/joints/{SHORT}/sheets")

    assert r.status_code == 422
    assert "both photos of a side" in str(r.json()["detail"])


def test_generating_with_no_findings_explains_why(client, project):
    r = client.post(f"/api/projects/{project.id}/joints/{SHORT}/sheets")

    assert r.status_code == 422
    assert "No findings" in str(r.json()["detail"])


def test_the_hash_in_the_header_matches_the_bytes_delivered(client, project):
    """The header is the provenance claim; it has to describe what arrived."""
    import hashlib

    _upload(client, project, "BOX")
    _upload(client, project, "RH BOX")
    r = client.post(f"/api/projects/{project.id}/joints/{SHORT}/sheets")

    hashes = dict(p.split("=") for p in r.headers["x-sheet-hashes"].split(","))
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        delivered = z.read(f"BOX_{SHORT}.xlsx")

    assert hashlib.sha256(delivered).hexdigest() == hashes["BOX"]


# ---------------------------------------------------------------------------
# Reconcile, and the whole loop through HTTP
# ---------------------------------------------------------------------------


def test_reconcile_reports_what_it_found_and_what_is_outstanding(client, project, drive):
    root = next(f.id for f in drive.files.values() if f.name == "Rig A")
    j17 = drive.add_folder("J17", root)
    drive.add_file("box.jpg", j17)
    drive.add_file("pin.jpg", j17)

    r = client.post(f"/api/projects/{project.id}/reconcile")

    assert r.status_code == 200
    body = r.json()
    assert body["full_sync"] is True
    assert body["joints_discovered"] == 1
    assert body["photos_discovered"] == 2
    assert body["pending_extraction"] == 2


def test_a_second_reconcile_costs_nothing_and_finds_nothing(client, project, drive):
    root = next(f.id for f in drive.files.values() if f.name == "Rig A")
    j17 = drive.add_folder("J17", root)
    drive.add_file("box.jpg", j17)

    client.post(f"/api/projects/{project.id}/reconcile")
    body = client.post(f"/api/projects/{project.id}/reconcile").json()

    assert body["full_sync"] is False
    assert body["photos_discovered"] == 0
    # Still outstanding — nothing has extracted it yet, and the queue knows
    # that from state rather than from this run's events.
    assert body["pending_extraction"] == 1


def test_an_unshared_folder_is_reported_as_a_bad_gateway(client, project, drive):
    """A folder never shared with the service account must not look like a
    project that simply has no joints."""

    def boom(_folder_id):
        raise PermissionError("service account cannot see this folder")

    drive.list_children = boom

    r = client.post(f"/api/projects/{project.id}/reconcile")

    assert r.status_code == 502
    assert "cannot see" in str(r.json()["detail"])


def test_the_whole_loop_through_http(client, project, drive):
    """Upload, generate, and find the spreadsheets filed in Drive.

    The bytes delivered in the response and the bytes in Drive must be the
    same ones the hash describes — regenerating would produce different bytes
    (ADR-0011), so this is the only moment they can be tied together.
    """
    import hashlib

    for photo_type in ("BOX", "RH BOX", "PIN", "RH PIN"):
        _upload(client, project, photo_type, component="C", condition=2)

    r = client.post(f"/api/projects/{project.id}/joints/{SHORT}/sheets")
    assert r.status_code == 200

    filed = dict(p.split("=") for p in r.headers["x-sheet-drive-ids"].split(","))
    hashes = dict(p.split("=") for p in r.headers["x-sheet-hashes"].split(","))
    assert set(filed) == {"BOX", "PIN", "MAIN_TUBE"}

    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        for sheet_type, drive_id in filed.items():
            delivered = z.read(f"{sheet_type}_{SHORT}.xlsx")
            in_drive = drive.download(drive_id)
            assert delivered == in_drive
            assert hashlib.sha256(in_drive).hexdigest() == hashes[sheet_type]
