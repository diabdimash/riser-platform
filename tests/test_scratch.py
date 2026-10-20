"""Single test mode: read, correct, download - and nothing kept but the cost."""

import base64
import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import scratch
from app.access import NotPermitted
from app.deps import get_authenticator, get_drive, get_extractor, get_repository
from app.main import app
from app.web import session as sess
from app.web.pages import get_sessions

from fakes import FakeAuthenticator, FakeDrive, FakeSessions, InMemoryRepository
from fakes.photos import WIDTH, ByWidth, png, reading

BASE = "http://localhost:8000"
SAME_SITE = {"Origin": BASE}


@pytest.fixture
def repo():
    return InMemoryRepository()


@pytest.fixture
def project(repo):
    p = repo.create_project("Rig A", "HMF", drive_folder_id="root-a")
    repo.add_member(p.id, "op-editor", "editor")
    repo.add_member(p.id, "op-viewer", "viewer")
    return p


def _uploads(*types):
    return [(f"{t.lower().replace(' ', '_')}.png", png(WIDTH[t])) for t in types]


def _nothing_kept(repo):
    return not (repo.joints or repo.photos or repo.extractions or repo.audit)


def _edited(photos):
    return [
        {
            "photo_type": p.photo_type,
            "reading": p.reading,
            "lines": [f["raw_text"] for f in p.reading["findings"]],
        }
        for p in photos
    ]


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------


def test_reading_keeps_nothing_but_the_cost(repo, project):
    photos = scratch.read_photos(
        repo, ByWidth(), project.id, "op-editor", _uploads("BOX", "PIN", "RH BOX", "RH PIN")
    )

    assert [p.photo_type for p in photos] == ["BOX", "PIN", "RH BOX", "RH PIN"]
    assert all(p.rows and p.picture[:2] == b"\xff\xd8" for p in photos)  # a JPEG
    assert _nothing_kept(repo)
    assert repo.vision_spend == [
        {
            "project_id": project.id,
            "operator_id": "op-editor",
            "photos": 4,
            "vision_model": "test-vision-model",
        }
    ]


def test_the_sheets_are_built_from_the_corrected_lines(repo, project):
    photos = scratch.read_photos(
        repo, ByWidth(), project.id, "op-editor", _uploads("BOX", "PIN", "RH BOX", "RH PIN")
    )
    edited = _edited(photos)

    sheets = scratch.build_sheets(repo, project.id, "op-editor", edited, "PAR 9")

    names = zipfile.ZipFile(io.BytesIO(sheets.zip())).namelist()
    assert {"BOX_PAR_9.xlsx", "PIN_PAR_9.xlsx"} <= set(names)
    assert _nothing_kept(repo)


def test_a_sheet_that_cannot_be_made_is_explained_beside_the_rest(repo, project):
    photos = scratch.read_photos(repo, ByWidth(), project.id, "op-editor", _uploads("BOX", "BOX"))

    sheets = scratch.build_sheets(repo, project.id, "op-editor", _edited(photos), "T1")

    archive = zipfile.ZipFile(io.BytesIO(sheets.zip()))
    notes = archive.read("notes.txt").decode()
    assert "Two photos were marked BOX" in notes
    assert "\\n" not in notes  # real line breaks, not the two characters


def test_a_line_that_cannot_be_read_stops_the_build(repo, project):
    photos = scratch.read_photos(repo, ByWidth(), project.id, "op-editor", _uploads("BOX"))
    edited = _edited(photos)
    edited[0]["lines"].append("ZZ-3# P A")  # no such component

    with pytest.raises(ValueError, match="No sheets were built"):
        scratch.build_sheets(repo, project.id, "op-editor", edited, "T1")


def test_a_photo_with_no_type_is_left_out(repo, project):
    with pytest.raises(ValueError, match="Mark at least one photo"):
        scratch.build_sheets(
            repo, project.id, "op-editor", [{"photo_type": "", "reading": {}, "lines": []}], "T1"
        )


@pytest.mark.parametrize(
    "uploads, message",
    [
        ([], "at least one photo"),
        (_uploads("BOX", "PIN", "RH BOX", "RH PIN", "BOX"), "Up to 4"),
        ([("notes.txt", b"hello")], "could not be read as an image"),
    ],
)
def test_what_is_not_one_joints_photos_is_refused_before_any_spend(repo, project, uploads, message):
    with pytest.raises(ValueError, match=message):
        scratch.read_photos(repo, ByWidth(), project.id, "op-editor", uploads)
    assert repo.vision_spend == []


def test_test_mode_is_for_editors(repo, project):
    with pytest.raises(NotPermitted):
        scratch.read_photos(repo, ByWidth(), project.id, "op-viewer", _uploads("BOX"))


# ---------------------------------------------------------------------------
# The pages
# ---------------------------------------------------------------------------


@pytest.fixture
def client(repo, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_drive] = lambda: FakeDrive()
    app.dependency_overrides[get_extractor] = lambda: ByWidth({"BOX": reading("BOX", condition=5)})
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    app.dependency_overrides[get_sessions] = lambda: FakeSessions()
    yield TestClient(app, base_url=BASE, follow_redirects=False)
    app.dependency_overrides.clear()


def _as(client, who):
    client.cookies.set(sess.ACCESS_COOKIE, who)
    return client


def test_the_page_reads_shows_and_downloads(client, repo, project):
    base = f"/projects/{project.id}/test-mode"
    assert _as(client, "op-viewer").get(base).status_code == 403

    page = _as(client, "op-editor").post(
        f"{base}/read",
        files=[("photos", (name, content)) for name, content in _uploads("BOX", "PIN")],
        headers=SAME_SITE,
    )
    assert page.status_code == 200
    assert "box.png" in page.text and 'name="1::lines"' in page.text
    assert 'class="cond cond-5"' in page.text  # what the model read, explained

    form = {"count": "2", "label": "J1"}
    for i, t in enumerate(("BOX", "PIN")):
        form[f"{i}::new_type"] = t
        form[f"{i}::reading"] = "{}"
        form[f"{i}::lines"] = "K-4# PIT SG OW B" if t == "BOX" else ""
    built = _as(client, "op-editor").post(f"{base}/sheets", data=form, headers=SAME_SITE)

    # The sheets come back in the page: shown, and each one downloadable.
    assert built.status_code == 200
    assert 'data-sheet-tab="BOX"' in built.text and 'class="excel-grid"' in built.text
    assert 'download="test_J1.zip"' in built.text and 'download="BOX_J1.xlsx"' in built.text
    assert "Build sheets again" in built.text and "PIT" in built.text  # the line, explained
    archive = built.text.split('href="data:application/zip;base64,')[1].split('"')[0]
    names = zipfile.ZipFile(io.BytesIO(base64.b64decode(archive))).namelist()
    assert "BOX_J1.xlsx" in names
    assert _nothing_kept(repo)


def test_a_line_that_cannot_be_read_brings_the_page_back_as_left(client, project):
    form = {
        "count": "1",
        "label": "J1",
        "0::new_type": "BOX",
        "0::reading": "{}",
        "0::lines": "ZZ-3# P A",
    }

    r = _as(client, "op-editor").post(
        f"/projects/{project.id}/test-mode/sheets", data=form, headers=SAME_SITE
    )

    assert r.status_code == 422 and "No sheets were built" in r.text and "ZZ-3# P A" in r.text


def test_test_mode_looks_like_a_joint_page(client, project):
    base = f"/projects/{project.id}/test-mode"
    empty = _as(client, "op-editor").get(base).text
    # Before anything is read: the frame the photos will fill.
    assert 'class="viewer viewer-empty"' in empty and 'class="filmstrip"' not in empty

    page = client.post(
        f"{base}/read",
        files=[("photos", (name, content)) for name, content in _uploads("BOX", "PIN")],
        headers=SAME_SITE,
    ).text
    assert 'class="filmstrip"' in page and 'name="0::new_type"' in page
    assert 'name="0::signature"' in page and "data-preview-url" in page
    assert page.count('role="tab"') == 2  # one per photo read, none for the types not among them


def test_the_details_as_corrected_go_on_the_sheets(client, project):
    form = {
        "count": "1",
        "label": "J1",
        "0::new_type": "BOX",
        "0::reading": "{}",
        "0::lines": "K-4# PIT SG OW B",
        "0::signature": "not initials!",
    }
    base = f"/projects/{project.id}/test-mode"

    refused = _as(client, "op-editor").post(f"{base}/sheets", data=form, headers=SAME_SITE)
    assert refused.status_code == 422 and "initials" in refused.text

    form["0::signature"] = "DA"
    built = client.post(f"{base}/sheets", data=form, headers=SAME_SITE)
    assert built.status_code == 200 and 'download="BOX_J1.xlsx"' in built.text


def test_typing_a_line_in_test_mode_is_explained(client, project):
    r = _as(client, "op-editor").post(
        f"/projects/{project.id}/test-mode/preview?type=BOX",
        data={"lines": ["K-4# PIT SG OW B", "ZZ nonsense"]},
        headers=SAME_SITE,
    )
    assert r.status_code == 200
    first, second = r.json()
    assert first["condition"] == 4 and ("error" in second or not second["recognised"])
