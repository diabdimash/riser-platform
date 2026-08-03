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

from app.api import app, get_extractor, get_repository
from app.repository import InMemoryRepository
from fakes import FakeVisionExtractor

SHORT = "J17"


def _png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, format="PNG")
    return buf.getvalue()


def _canned(photo_type, component="K", condition=3):
    return json.dumps({
        "joint_number": SHORT,
        "rfid_present": True,
        "photo_type": photo_type,
        "signature": "DA",
        "findings": [
            {"component": component, "raw_text": f"{component}-{condition}#",
             "clauses": [{"damage": "Pit", "location": "SG", "iw_ow": "IW",
                          "zones": ["A"], "condition": condition}]},
        ],
        "warnings": [],
    })


@pytest.fixture
def repo():
    r = InMemoryRepository()
    r.create_project("Rig A", "HMF")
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
            raise AssertionError(
                "the vision model was called but no canned response was queued"
            )
        return self._queue.pop(0)


@pytest.fixture
def client(repo):
    """A client wired to the in-memory repository and a queue of canned replies.

    ``client.queue`` is a list the test appends to before each upload; each
    call to the model consumes one.
    """
    responses: list = []

    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_extractor] = lambda: _QueuedExtractor(responses)
    c = TestClient(app)
    c.queue = responses          # type: ignore[attr-defined]
    yield c
    app.dependency_overrides.clear()


@pytest.fixture
def project(repo):
    return next(iter(repo.projects.values()))


def _upload(client, project, photo_type, **kw):
    client.queue.append(_canned(photo_type, **kw))
    return client.post(
        f"/projects/{project.id}/joints/{SHORT}/photos",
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
        "/projects/does-not-exist/joints/J17/photos",
        files={"file": ("photo.png", _png_bytes(), "image/png")},
    )
    assert r.status_code == 404


def test_a_file_that_is_not_an_image_is_rejected_without_calling_the_model(client, project):
    """Vision calls cost money; a file we can't even open must not incur one."""
    client.queue.append(_canned("BOX"))

    r = client.post(
        f"/projects/{project.id}/joints/{SHORT}/photos",
        files={"file": ("notes.txt", b"this is not a picture", "text/plain")},
    )

    assert r.status_code == 400
    assert len(client.queue) == 1        # the reply is still there: never called
    assert client.queue[0] is not None


def test_generating_sheets_returns_a_zip_of_real_spreadsheets(client, project):
    _upload(client, project, "BOX")
    _upload(client, project, "PIN", component="C", condition=2)

    r = client.post(f"/projects/{project.id}/joints/{SHORT}/sheets")

    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"

    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        names = z.namelist()
        assert sorted(names) == [f"BOX_{SHORT}.xlsx", f"PIN_{SHORT}.xlsx"]
        for n in names:
            assert z.read(n)[:2] == b"PK"      # each entry is itself an xlsx

    # The hashes of what was sent travel with the response, so a caller can
    # record exactly what it received without opening the archive.
    hashes = dict(p.split("=") for p in r.headers["x-sheet-hashes"].split(","))
    assert set(hashes) == {"BOX", "PIN"}
    assert all(len(h) == 64 for h in hashes.values())


def test_generating_with_no_findings_explains_why(client, project):
    r = client.post(f"/projects/{project.id}/joints/{SHORT}/sheets")

    assert r.status_code == 422
    assert "No findings" in str(r.json()["detail"])


def test_the_hash_in_the_header_matches_the_bytes_delivered(client, project):
    """The header is the provenance claim; it has to describe what arrived."""
    import hashlib

    _upload(client, project, "BOX")
    r = client.post(f"/projects/{project.id}/joints/{SHORT}/sheets")

    hashes = dict(p.split("=") for p in r.headers["x-sheet-hashes"].split(","))
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        delivered = z.read(f"BOX_{SHORT}.xlsx")

    assert hashlib.sha256(delivered).hexdigest() == hashes["BOX"]
