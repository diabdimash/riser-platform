"""The joint review page: what it shows, what it lets each role do, and
that a correction saved here is versioned, attributed and rebuilds the sheets.

A joint is taken through the real unattended pass (fake Drive, fake vision
model) so the page is looking at exactly what production would hold.
"""

import io
import json

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.deps import get_authenticator, get_drive, get_repository
from app.main import app
from app.web import images
from app.web import session as sess
from app.web.pages import get_sessions
from app.worker.run import run_project

from fakes import FakeAuthenticator, FakeDrive, FakeSessions, InMemoryRepository
from fakes.photos import SHORT, WIDTH, ByWidth, photograph, png, reading

BASE = "http://localhost:8000"
SAME_SITE = {"Origin": BASE}


@pytest.fixture(autouse=True)
def empty_cache():
    images.CACHE = images.ByteCache()


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def repo():
    return InMemoryRepository()


@pytest.fixture
def project(repo, drive):
    root = drive.add_folder("Rig A")
    p = repo.create_project("Rig A", "HMF", drive_folder_id=root)
    for role in ("viewer", "editor"):
        repo.add_member(p.id, f"op-{role}", role)
    photograph(drive, p)
    run_project(repo, drive, ByWidth(), p.id)
    return repo.get_project(p.id)


@pytest.fixture
def client(repo, drive, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_drive] = lambda: drive
    app.dependency_overrides[get_authenticator] = lambda: FakeAuthenticator()
    app.dependency_overrides[get_sessions] = lambda: FakeSessions()
    yield TestClient(app, base_url=BASE, follow_redirects=False)
    app.dependency_overrides.clear()


def _as(client, who):
    client.cookies.set(sess.ACCESS_COOKIE, f"op-{who}")
    return client


def _url(project, rest=""):
    return f"/projects/{project.id}/joints/{SHORT}{rest}"


def _current(repo, project, photo_type="BOX"):
    joint = repo.find_joint(project.id, SHORT)
    return repo.latest_extractions(joint.id)[photo_type]


# ---------------------------------------------------------------------------
# What the page shows
# ---------------------------------------------------------------------------


def test_the_page_shows_every_type_and_its_findings(client, project):
    r = _as(client, "viewer").get(_url(project))

    assert r.status_code == 200
    for photo_type in ("BOX", "PIN", "RH BOX", "RH PIN"):
        assert f'data-type-panel="{photo_type}"' in r.text
    assert "Kill Line" in r.text and "K-3#" in r.text
    assert "Sheets ready" in r.text


def test_a_viewer_reads_but_cannot_edit(client, project):
    text = _as(client, "viewer").get(_url(project)).text
    assert '::lines"' not in text and "Save changes" not in text
    assert ">Claim<" not in text


def test_an_editor_gets_the_corrections_form(client, project):
    text = _as(client, "editor").get(_url(project)).text
    assert 'name="BOX::lines"' in text and "Save changes" in text


def test_a_joint_that_does_not_exist_is_not_found_and_not_created(client, repo, project):
    before = len(repo.joints)

    r = _as(client, "viewer").get(f"/projects/{project.id}/joints/NOPE")

    assert r.status_code == 404
    assert len(repo.joints) == before


def test_a_stranger_sees_nothing(client, project):
    assert _as(client, "stranger").get(_url(project)).status_code == 404


def test_history_answers_the_audit_questions(client, project):
    r = _as(client, "viewer").get(_url(project, "?tab=history"))

    # What was read, by whom, what was built from it, and where it stands.
    assert "<strong>Vision model</strong> read the BOX photo" in r.text
    assert "built the sheets" in r.text and "Where it stands" in r.text
    assert 'data-history-filter="merit"' in r.text


def test_history_shows_exactly_what_a_correction_changed(client, repo, project):
    before = _current(repo, project)
    lines = _lines(repo, project)
    changed = lines[0] + " IW"
    _save(_as(client, "editor"), project, "BOX", before.id, [changed, *lines[1:]], signature="QZ")

    text = _as(client, "viewer").get(_url(project, "?tab=history")).text

    assert "corrected the BOX photo" in text and "BOX v2" in text
    assert (
        f'<span class="tl-from">{lines[0]}</span>' in text
        and f'<span class="tl-to">{changed}</span>' in text
    )
    assert '<span class="tl-field">Inspector</span>' in text
    assert "Restore v1" in _as(client, "editor").get(_url(project, "?tab=history")).text


# ---------------------------------------------------------------------------
# Photos
# ---------------------------------------------------------------------------


def _photo(repo, project, photo_type="BOX"):
    joint = repo.find_joint(project.id, SHORT)
    return next(p for p in repo.photos_for(joint.id) if p.type == photo_type)


def test_photos_are_served_as_jpeg_with_a_validator(client, repo, project):
    photo = _photo(repo, project)

    r = _as(client, "viewer").get(f"/projects/{project.id}/photos/{photo.id}?size=thumb")

    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(r.content)).format == "JPEG"
    again = client.get(
        f"/projects/{project.id}/photos/{photo.id}?size=thumb",
        headers={"If-None-Match": r.headers["etag"]},
    )
    assert again.status_code == 304


def test_a_photo_from_another_project_looks_like_no_photo(client, repo, drive, project):
    other_root = drive.add_folder("Rig B")
    other = repo.create_project("Rig B", "HMF", drive_folder_id=other_root)
    joint = repo.get_or_create_joint(other.id, "X1")
    foreign = repo.add_photo(joint.id, filename="x.png", drive_file_id="file-elsewhere")

    r = _as(client, "viewer").get(f"/projects/{project.id}/photos/{foreign.id}")

    assert r.status_code == 404


def test_photos_are_turned_the_right_way_up():
    """Phones store orientation as a tag; the browser must not have to."""
    img = Image.new("RGB", (40, 20))
    exif = img.getexif()
    exif[0x0112] = 6  # rotate 90° clockwise to display
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())

    out = Image.open(io.BytesIO(images.render_photo(buf.getvalue(), "thumb")))

    assert out.size == (20, 40)


# ---------------------------------------------------------------------------
# Sheets
# ---------------------------------------------------------------------------


def test_the_sheet_preview_renders_the_filed_sheet(client, project):
    r = _as(client, "viewer").get(_url(project, "/sheets/BOX"))

    assert r.status_code == 200
    # Every section of the template, read from the filed file itself.
    assert 'class="sheet-view"' in r.text and r.text.count('class="sv-section"') >= 5
    assert "Choke Line (Box)" in r.text and "Serial No. / Joint No." in r.text
    assert "edited in Drive" not in r.text


def test_a_sheet_edited_in_drive_is_flagged_not_hidden(client, repo, drive, project):
    joint = repo.find_joint(project.id, SHORT)
    sheet = [s for s in repo.sheets_for(joint.id) if s.type == "BOX"][-1]
    drive.replace_file(sheet.drive_file_id, content=b"not the sheet that was filed")

    r = _as(client, "viewer").get(_url(project, "/sheets/BOX"))

    assert "edited in Drive" in r.text


def test_a_sheet_downloads_with_a_safe_name(client, project):
    r = _as(client, "viewer").get(_url(project, "/sheets/MAIN_TUBE/download"))

    assert r.status_code == 200
    assert r.headers["content-disposition"] == f'attachment; filename="MAIN_TUBE_{SHORT}.xlsx"'


# ---------------------------------------------------------------------------
# Corrections
# ---------------------------------------------------------------------------


def _lines(repo, project, photo_type="BOX"):
    return [f["raw_text"] for f in _current(repo, project, photo_type).findings["findings"]]


def _form(ptype, expected, lines, **details):
    """One photo's fields as the joint form names them: "BOX::lines"..."""
    data = {f"{ptype}::expected": expected, f"{ptype}::lines": lines, "shown_type": ptype}
    data.update({f"{ptype}::{k}": v for k, v in details.items()})
    return data


def _save(client, project, ptype, expected, lines, headers=SAME_SITE, **details):
    return client.post(
        _url(project, "/save"), headers=headers, data=_form(ptype, expected, lines, **details)
    )


def test_a_correction_is_saved_as_a_new_version_and_rebuilds_the_sheets(client, repo, project):
    joint = repo.find_joint(project.id, SHORT)
    before = _current(repo, project)
    sheets_before = len(repo.sheets_for(joint.id))
    lines = _lines(repo, project)
    lines[0] = lines[0].replace("-3#", "-5#")

    r = _save(_as(client, "editor"), project, "BOX", before.id, lines)

    assert r.status_code == 303 and "Sheets+rebuilt" in r.headers["location"]
    after = _current(repo, project)
    assert after.version == before.version + 1
    assert after.source == "operator" and after.operator_id == "op-editor"
    assert after.findings["findings"][0]["condition"] == 5
    assert len(repo.sheets_for(joint.id)) == sheets_before + 3
    # The untouched lines kept the model's own interpretation, unchanged.
    assert after.findings["findings"][1:] == before.findings["findings"][1:]


def test_saving_what_is_already_there_saves_nothing(client, repo, project):
    before = _current(repo, project)

    r = _save(_as(client, "editor"), project, "BOX", before.id, _lines(repo, project))

    assert "Nothing+had+changed" in r.headers["location"]
    assert _current(repo, project).id == before.id


def test_a_correction_to_findings_that_moved_on_is_refused(client, repo, project):
    """Two people editing the same photo: the second save must not quietly
    discard the first."""
    opened = _current(repo, project)
    lines = _lines(repo, project)
    client = _as(client, "editor")
    _save(client, project, "BOX", opened.id, [l.replace("-3#", "-4#") for l in lines])
    first = _current(repo, project)

    r = _save(client, project, "BOX", opened.id, [l.replace("-3#", "-2#") for l in lines])

    assert "error=" in r.headers["location"] and "changed+after+you+opened" in r.headers["location"]
    assert _current(repo, project).id == first.id


def test_a_viewer_cannot_save(client, repo, project):
    before = _current(repo, project)

    r = _save(_as(client, "viewer"), project, "BOX", before.id, ["K-5#"])

    assert r.status_code == 403
    assert _current(repo, project).id == before.id


def test_a_save_from_another_site_is_refused(client, repo, project):
    before = _current(repo, project)

    r = _save(
        _as(client, "editor"),
        project,
        "BOX",
        before.id,
        ["K-5#"],
        headers={"Origin": "https://evil.example"},
    )

    assert r.status_code == 403
    assert _current(repo, project).id == before.id


def test_the_preview_says_what_each_line_means_without_saving(client, repo, project):
    before = _current(repo, project)

    r = _as(client, "editor").post(
        _url(project, "/findings/BOX/preview"),
        headers=SAME_SITE,
        data={"lines": ["K-4# PIT SG OW B", "", "C-2#"]},
    )

    rows = r.json()
    assert rows[0]["component_name"] == "Kill Line" and rows[0]["condition"] == 4
    assert "outer wall" in rows[0]["notes"]
    assert rows[1] is None
    assert rows[2]["component_name"] == "Choke Line"
    assert _current(repo, project).id == before.id


# ---------------------------------------------------------------------------
# Claims
# ---------------------------------------------------------------------------

FETCH = {**SAME_SITE, "X-Requested-With": "fetch"}


def test_the_page_claims_in_the_background_and_others_see_it(client, repo, project):
    joint = repo.find_joint(project.id, SHORT)
    repo.add_member(project.id, "op-luke", "editor")
    repo.operators["di@example.com"] = "op-editor"

    r = _as(client, "editor").post(_url(project, "/claim"), headers=FETCH)

    assert r.json() == {"granted": True, "held_by": None}
    assert repo.get_claim(joint.id)["operator_id"] == "op-editor"
    # A colleague opening the joint sees who is on it...
    assert "di@example.com is working on this joint" in _as(client, "luke").get(_url(project)).text
    # ...and a colleague who starts editing too is told, not refused.
    second = client.post(_url(project, "/claim"), headers=FETCH)
    assert second.json() == {"granted": False, "held_by": "di@example.com"}


def test_saving_ends_the_claim(client, repo, project):
    joint = repo.find_joint(project.id, SHORT)
    client = _as(client, "editor")
    client.post(_url(project, "/claim"), headers=FETCH)

    _save(
        client,
        project,
        "BOX",
        _current(repo, project).id,
        [line.replace("-3#", "-4#") for line in _lines(repo, project)],
    )

    assert repo.get_claim(joint.id) is None


def test_leaving_or_discarding_releases_quietly(client, repo, project):
    joint = repo.find_joint(project.id, SHORT)
    client = _as(client, "editor")
    client.post(_url(project, "/claim"), headers=FETCH)

    r = client.post(_url(project, "/release"), headers=FETCH)

    assert r.status_code == 204 and repo.get_claim(joint.id) is None


def test_the_page_has_no_claim_button_to_forget(client, project):
    text = _as(client, "editor").get(_url(project)).text
    assert ">Claim<" not in text and ">Release<" not in text


# ---------------------------------------------------------------------------
# Drive, checked when the page opens
# ---------------------------------------------------------------------------


def test_the_drive_check_finds_nothing_new_on_a_settled_joint(client, project):
    r = _as(client, "viewer").post(_url(project, "/drive-check"), headers=FETCH)

    assert 'data-kind="ok"' in r.text and "Up to date with Drive" in r.text


def test_the_drive_check_records_a_new_photo_at_once(client, repo, drive, project):
    """No waiting for the next pass: the joint being looked at is current."""
    folder = drive.find_folder(project.drive_folder_id, SHORT)
    drive.add_file("extra.png", folder, content=b"x")

    r = _as(client, "viewer").post(_url(project, "/drive-check"), headers=FETCH)

    assert "1 new photo." in r.text and "1 photo not read yet" in r.text
    # A viewer is told the pass will read it, not offered to spend on it.
    assert "Read now" not in r.text and "will read it" in r.text
    joint = repo.find_joint(project.id, SHORT)
    assert len(repo.photos_for(joint.id)) == 5
    # Recorded exactly as the periodic pass would: the next one adds nothing.
    from app.drive_sync import reconcile_project

    assert reconcile_project(repo, drive, project.id).photos_discovered == 0


def test_the_drive_check_notices_removed_and_replaced_photos(client, repo, drive, project):
    box = _photo(repo, project, "BOX")
    pin = _photo(repo, project, "PIN")
    drive.remove_file(box.drive_file_id)
    drive.replace_file(pin.drive_file_id, content=b"new bytes", version="2")

    text = _as(client, "viewer").post(_url(project, "/drive-check"), headers=FETCH).text

    assert "1 replaced photo, 1 removed photo." in text and "1 photo not read yet" in text


def test_the_drive_check_says_when_the_folder_is_gone(client, repo, drive, project):
    folder = drive.find_folder(project.drive_folder_id, SHORT)
    drive.files.pop(folder)

    text = _as(client, "viewer").post(_url(project, "/drive-check"), headers=FETCH).text

    assert 'data-kind="warn"' in text and "folder was not found in Drive" in text


def test_read_now_reads_only_this_joints_new_photos(
    with_extractor, repo, drive, project, extractor
):
    folder = drive.find_folder(project.drive_folder_id, SHORT)
    pin = _photo(repo, project, "PIN")
    drive.replace_file(pin.drive_file_id, content=png(WIDTH["PIN"]), version="2")
    banner = _as(with_extractor, "editor").post(_url(project, "/drive-check"), headers=FETCH)
    assert "Read now" in banner.text
    other = drive.add_folder("J99", project.drive_folder_id)
    drive.add_file("box.png", other, content=png(WIDTH["BOX"]))

    r = with_extractor.post(_url(project, "/read-new"), headers=SAME_SITE)

    assert "Read+1+photo" in r.headers["location"]
    assert len(extractor.sizes) == 1  # J99 untouched
    assert repo.pending_extraction(project.id) == [] or all(
        repo.get_photo(p).joint_id != repo.find_joint(project.id, SHORT).id
        for p in repo.pending_extraction(project.id)
    )
    assert folder


# ---------------------------------------------------------------------------
# Photo details: type, joint number, RFID, inspector. One save, one version.
# ---------------------------------------------------------------------------


def test_details_and_findings_save_as_one_version(client, repo, project):
    before = _current(repo, project)

    r = _save(
        _as(client, "editor"),
        project,
        "BOX",
        before.id,
        _lines(repo, project),
        new_type="BOX",
        joint_number="PAR 117",
        rfid_present="no",
        signature="DA",
    )

    after = _current(repo, project)
    assert r.status_code == 303 and after.version == before.version + 1
    assert (
        after.findings["joint_number"],
        after.findings["rfid_present"],
        after.findings["signature"],
    ) == ("PAR 117", False, "DA")
    assert after.findings["findings"] == before.findings["findings"]


def test_changing_the_type_moves_the_photo_and_says_what_it_displaced(client, repo, project):
    box = _current(repo, project, "BOX")
    pin_photo = _current(repo, project, "PIN").photo_id

    r = _save(_as(client, "editor"), project, "BOX", box.id, _lines(repo, project), new_type="PIN")

    assert "BOX+is+now+PIN" in r.headers["location"]
    assert "end+of+the+photo+strip" in r.headers["location"]
    latest = repo.latest_extractions(repo.find_joint(project.id, SHORT).id)
    assert latest["PIN"].photo_id == box.photo_id
    assert "BOX" not in latest
    # The displaced photo is in the strip, once, ready to be placed.
    page = client.get(_url(project)).text
    assert f'data-type-tab="photo-{pin_photo}"' in page and f"/photos/{pin_photo}/type" in page
    assert page.count(f"/photos/{pin_photo}?size=thumb") == 1


def test_a_bad_detail_is_refused_whole(client, repo, project):
    before = _current(repo, project)

    r = _save(
        _as(client, "editor"),
        project,
        "BOX",
        before.id,
        _lines(repo, project),
        signature="not initials!",
    )

    assert "error=" in r.headers["location"]
    assert _current(repo, project).id == before.id


def test_saving_the_form_unchanged_writes_nothing(client, repo, project):
    """The form always posts every detail. Posting them as they were is not
    a change and must not add a version."""
    before = _current(repo, project)
    f = before.findings
    rfid = {True: "yes", False: "no"}.get(f.get("rfid_present"), "unknown")

    _save(
        _as(client, "editor"),
        project,
        "BOX",
        before.id,
        _lines(repo, project),
        new_type="BOX",
        joint_number=f.get("joint_number") or "",
        rfid_present=rfid,
        signature=f.get("signature") or "",
    )

    assert _current(repo, project).id == before.id


# ---------------------------------------------------------------------------
# Reading again, placing photos, rebuilding, restoring
# ---------------------------------------------------------------------------


class _Recording(ByWidth):
    """ByWidth that remembers the size of each image it was shown."""

    def __init__(self):
        super().__init__()
        self.sizes = []

    def extract(self, img, prompt):
        self.sizes.append(img.size)
        return super().extract(img, prompt)


@pytest.fixture
def extractor():
    return _Recording()


@pytest.fixture
def with_extractor(client, extractor):
    from app.deps import get_extractor

    app.dependency_overrides[get_extractor] = lambda: extractor
    return client


def test_read_again_is_attributed_to_the_operator(with_extractor, repo, project, extractor):
    before = _current(repo, project)
    photo = _photo(repo, project)

    r = _as(with_extractor, "editor").post(
        _url(project, f"/photos/{photo.id}/reread"),
        headers=SAME_SITE,
        data={"rotation": "90", "shown_type": "BOX"},
    )

    assert r.status_code == 303 and "read+again" in r.headers["location"]
    after = _current(repo, project)
    assert after.version == before.version + 1 and after.source == "vision_model"
    assert extractor.sizes
    event = [e for e in repo.audit if e["event"] == "photo.extracted"][-1]
    assert event["actor"] == "operator" and event["operator_id"] == "op-editor"


def test_read_again_reads_the_photo_the_way_it_was_turned(repo, drive, project):
    """Rotate then read: the model sees the photo as the operator does."""

    joint = repo.find_joint(project.id, SHORT)
    wide = drive.add_file(
        "wide.png", drive.create_folder(project.drive_folder_id, SHORT), content=_wide_png()
    )
    photo = repo.add_photo(joint.id, filename="wide.png", drive_file_id=wide)
    seen = []

    class Shape:
        model_id = "shape"

        def extract(self, img, prompt):
            seen.append(img.size)
            return json.dumps({"photo_type": "BOX", "findings": [], "warnings": []})

    from app.inspection.extraction import reread_photo

    repo.add_member(project.id, "op-x", "editor")
    reread_photo(repo, drive, Shape(), project.id, SHORT, photo.id, "op-x", rotation=90)

    assert seen == [(20, 40)]


def _wide_png():
    buf = io.BytesIO()
    Image.new("RGB", (40, 20)).save(buf, format="PNG")
    return buf.getvalue()


def test_rotation_must_be_quarter_turns(with_extractor, repo, project):
    photo = _photo(repo, project)
    r = _as(with_extractor, "editor").post(
        _url(project, f"/photos/{photo.id}/reread"), headers=SAME_SITE, data={"rotation": "45"}
    )
    assert "error=" in r.headers["location"]


def test_a_photo_of_unknown_type_can_be_placed(client, repo, project):
    joint = repo.find_joint(project.id, SHORT)
    stray = repo.add_photo(joint.id, filename="extra.jpg", drive_file_id="file-extra")
    repo.add_extraction(stray.id, "vision_model", {"findings": [], "warnings": []}, photo_type=None)

    r = _as(client, "editor").post(
        _url(project, f"/photos/{stray.id}/type"), headers=SAME_SITE, data={"photo_type": "RH PIN"}
    )

    assert r.status_code == 303 and "Photo+set+as+RH+PIN" in r.headers["location"]
    assert repo.latest_extractions(joint.id)["RH PIN"].photo_id == stray.id


def test_rebuild_sheets_on_request(client, repo, project):
    joint = repo.find_joint(project.id, SHORT)
    before = len(repo.sheets_for(joint.id))

    r = _as(client, "editor").post(_url(project, "/rebuild"), headers=SAME_SITE)

    assert "Sheets+rebuilt" in r.headers["location"]
    assert len(repo.sheets_for(joint.id)) == before + 3


def test_restore_brings_back_an_earlier_version_as_a_new_one(client, repo, project):
    client = _as(client, "editor")
    original = _current(repo, project)
    _save(
        client,
        project,
        "BOX",
        original.id,
        [line.replace("-3#", "-5#") for line in _lines(repo, project)],
    )
    assert _current(repo, project).id != original.id

    r = client.post(_url(project, f"/restore/{original.id}"), headers=SAME_SITE)

    assert "Restored+as+version+3" in r.headers["location"]
    restored = _current(repo, project)
    assert restored.version == 3 and restored.findings == original.findings
    assert "Restore" in client.get(_url(project, "?tab=history")).text


# ---------------------------------------------------------------------------
# Uploaded joints are locked
# ---------------------------------------------------------------------------


def _upload_saved(repo, project):
    joint = repo.find_joint(project.id, SHORT)
    u = repo.start_merit_upload(joint.id, "riser-1", [])
    repo.finish_merit_upload(u.id, "saved", payload={})


def test_an_uploaded_joint_cannot_be_changed(client, repo, project):
    _upload_saved(repo, project)
    before = _current(repo, project)
    client = _as(client, "editor")

    saved = _save(client, project, "BOX", before.id, ["K-5#"])
    rebuilt = client.post(_url(project, "/rebuild"), headers=SAME_SITE)

    for r in (saved, rebuilt):
        assert "uploaded+to+Merit" in r.headers["location"]
    assert _current(repo, project).id == before.id
    page = client.get(_url(project)).text
    assert "locked" in page and '::lines"' not in page


# ---------------------------------------------------------------------------
# The dashboard: needs attention, process now
# ---------------------------------------------------------------------------


def test_needs_attention_lists_joints_whose_sheets_carry_warnings(client, repo, drive):
    root = drive.add_folder("Rig W")
    p = repo.create_project("Rig W", "HMF", drive_folder_id=root)
    repo.add_member(p.id, "op-viewer", "viewer")
    photograph(drive, p)
    run_project(repo, drive, ByWidth({"PIN": reading("PIN", warnings=["smudged"])}), p.id)

    text = _as(client, "viewer").get(f"/projects/{p.id}?status=attention").text

    assert "Needs attention" in text and SHORT in text.split("<tbody>")[1]


def test_process_now_runs_one_pass_at_a_time(client, repo, project, monkeypatch):
    from app.deps import get_extractor
    from app.worker import processing

    processing.reset()
    started = []

    def fake_start(repo_, drive_, extractor_, project_id, operator_id, **kw):
        if started:
            raise processing.AlreadyRunning(project_id)
        started.append((project_id, operator_id))

    monkeypatch.setattr(processing, "start", fake_start)
    app.dependency_overrides[get_extractor] = lambda: ByWidth()

    first = _as(client, "editor").post(f"/projects/{project.id}/process", headers=SAME_SITE)
    second = client.post(f"/projects/{project.id}/process", headers=SAME_SITE)

    from urllib.parse import unquote_plus

    assert "Processing started" in unquote_plus(first.headers["location"])
    assert "Already processing" in unquote_plus(second.headers["location"])
    assert started == [(project.id, "op-editor")]
    viewer = _as(client, "viewer").post(f"/projects/{project.id}/process", headers=SAME_SITE)
    assert viewer.status_code == 403


def test_a_processing_run_reports_what_it_did(repo, drive, project):
    from app.worker import processing

    processing.reset()
    photograph(drive, project, short="J18")

    processing.start(repo, drive, ByWidth(), project.id, "op-editor", background=False)

    run = processing.status(project.id)
    assert run["state"] == "done" and run["summary"]["extracted"] == 4
    assert [e for e in repo.audit if e["event"] == "project.processing_requested"]


def test_a_number_written_differently_is_the_same_joint():
    from app.web.pages import same_joint

    assert same_joint("PAR 117", "PAR-117") and same_joint("117", "PAR-117")
    assert not same_joint("PAR-101", "PAR-101B")


def test_a_photo_drive_cannot_supply_shows_a_message(client, repo, project, drive):
    photo = _photo(repo, project)
    drive.files.pop(photo.drive_file_id)
    drive._contents.pop(photo.drive_file_id)

    r = _as(client, "viewer").get(f"/projects/{project.id}/photos/{photo.id}?size=full")

    assert r.status_code == 200 and r.headers["content-type"] == "image/svg+xml"
    assert b"unavailable" in r.content


# ---------------------------------------------------------------------------
# One save for the whole joint
# ---------------------------------------------------------------------------


def test_one_save_writes_every_changed_photo_and_rebuilds_once(client, repo, project):
    joint = repo.find_joint(project.id, SHORT)
    box, pin, rh = (_current(repo, project, t) for t in ("BOX", "PIN", "RH BOX"))
    sheets_before = len(repo.sheets_for(joint.id))
    data = {}
    data.update(
        _form("BOX", box.id, [l.replace("-3#", "-4#") for l in _lines(repo, project, "BOX")])
    )
    data.update(_form("PIN", pin.id, _lines(repo, project, "PIN"), signature="DA"))
    data.update(_form("RH BOX", rh.id, _lines(repo, project, "RH BOX")))  # unchanged

    r = _as(client, "editor").post(_url(project, "/save"), headers=SAME_SITE, data=data)

    assert r.status_code == 303 and "Saved+BOX" in r.headers["location"]
    assert _current(repo, project, "BOX").version == box.version + 1
    assert _current(repo, project, "PIN").findings["signature"] == "DA"
    assert _current(repo, project, "RH BOX").id == rh.id  # left alone
    assert len(repo.sheets_for(joint.id)) == sheets_before + 3  # rebuilt once


def test_one_bad_photo_means_nothing_is_saved(client, repo, project):
    """All or nothing: a problem on one photo leaves every photo as it was."""
    box, pin = _current(repo, project, "BOX"), _current(repo, project, "PIN")
    data = {}
    data.update(
        _form("BOX", box.id, [l.replace("-3#", "-4#") for l in _lines(repo, project, "BOX")])
    )
    data.update(_form("PIN", pin.id, _lines(repo, project, "PIN"), signature="not initials"))

    r = _as(client, "editor").post(_url(project, "/save"), headers=SAME_SITE, data=data)

    assert "Nothing+was+saved" in r.headers["location"]
    assert _current(repo, project, "BOX").id == box.id
    assert _current(repo, project, "PIN").id == pin.id


def test_two_photos_can_swap_types_in_one_save(client, repo, project):
    box, pin = _current(repo, project, "BOX"), _current(repo, project, "PIN")
    data = {}
    data.update(_form("BOX", box.id, _lines(repo, project, "BOX"), new_type="PIN"))
    data.update(_form("PIN", pin.id, _lines(repo, project, "PIN"), new_type="BOX"))

    _as(client, "editor").post(_url(project, "/save"), headers=SAME_SITE, data=data)

    latest = repo.latest_extractions(repo.find_joint(project.id, SHORT).id)
    assert latest["PIN"].photo_id == box.photo_id
    assert latest["BOX"].photo_id == pin.photo_id


def test_the_page_remembers_which_photo_type_was_open(client, project):
    r = _as(client, "viewer").get(_url(project, "?type=RH%20PIN"))
    assert 'data-type-panel="RH PIN">' in r.text  # the open one carries no hidden


def test_conditions_four_and_five_are_marked_for_their_colours(client, repo, project):
    lines = [l.replace("-3#", "-5#") for l in _lines(repo, project)]
    _save(_as(client, "editor"), project, "BOX", _current(repo, project).id, lines)

    assert 'class="cond cond-5"' in client.get(_url(project)).text


def test_every_photo_is_in_the_strip_once_and_an_unknown_one_says_so(client, repo, project):
    joint = repo.find_joint(project.id, SHORT)
    stray = repo.add_photo(joint.id, filename="extra.jpg", drive_file_id="file-extra")
    repo.add_extraction(stray.id, "vision_model", {"findings": [], "warnings": []}, photo_type=None)

    page = _as(client, "viewer").get(_url(project)).text

    for photo in repo.photos_for(joint.id):
        assert page.count(f"/photos/{photo.id}?size=thumb") == 1
    strip = page.split('class="filmstrip"')[1].split("</div>")[0]
    assert f'data-type-tab="photo-{stray.id}"' in strip and ">Unknown" in strip
    assert "Other photos" not in page


def test_a_type_with_no_photo_has_no_slot(client, repo, drive):
    root = drive.add_folder("Rig C")
    p = repo.create_project("Rig C", "HMF", drive_folder_id=root)
    repo.add_member(p.id, "op-viewer", "viewer")
    photograph(drive, p, types=("BOX", "PIN"))
    run_project(repo, drive, ByWidth(), p.id)

    page = _as(client, "viewer").get(f"/projects/{p.id}/joints/{SHORT}").text

    strip = page.split('class="filmstrip"')[1].split('class="photo-slot"')[0]
    assert strip.count('role="tab"') == 2 and "RH PIN" not in strip
    assert 'data-type-panel="RH PIN"' not in page
    assert "none is marked RH BOX, RH PIN" in page  # the next step says what is missing


def test_read_all_reads_every_photo_of_the_joint_again(client, repo, project):
    from app.deps import get_extractor

    app.dependency_overrides[get_extractor] = lambda: ByWidth()
    joint = repo.find_joint(project.id, SHORT)
    before = {t: r.version for t, r in repo.latest_extractions(joint.id).items()}

    r = _as(client, "editor").post(_url(project, "/read-all"), headers=SAME_SITE)

    after = repo.latest_extractions(joint.id)
    assert r.status_code == 303 and "Read+4+photo" in r.headers["location"]
    assert all(after[t].version == v + 1 for t, v in before.items())
    viewer = _as(client, "viewer").post(_url(project, "/read-all"), headers=SAME_SITE)
    assert viewer.status_code == 403


def test_each_condition_on_the_sheet_is_its_own_line(client, repo, project):
    page = _as(client, "viewer").get(_url(project)).text
    notes = page.split('data-cell="notes">')[1].split("</div>")[0]
    assert '<span class="note-line">' in notes and "\n" not in notes


def test_the_sheet_shows_every_section_with_its_zones(client, project):
    from lib.riser_model import get_riser_model

    r = _as(client, "viewer").get(_url(project, "/sheets/BOX"))

    sections = get_riser_model(project.riser_model).config("Box")["components"].values()
    for section in sections:
        assert section["name"] in r.text
    assert r.text.count('class="sv-zone') >= 10  # each zone of each part, read from the file


def test_photo_warnings_go_under_what_they_are_about():
    from app.web.review import place_warnings

    rows = [
        {"raw_text": "B-3# MD SG A,B; SG TB A", "component": "B", "component_name": "Booster"},
        {"raw_text": "C-3# GS TB A", "component": "C", "component_name": "Choke Line"},
    ]
    warnings = [
        "B finding contains ambiguous second clause 'SG TB A'",
        "Bracketed region marking at 6 o'clock on photo not tied to a specific component finding",
        "Unknown inspector initials: 'JHD'. Signature kept as-is",
        "RFID tag partly covered",
    ]

    general, by_field, by_row = place_warnings(warnings, rows)

    assert general == [warnings[1]]
    assert by_field == {"signature": [warnings[2]], "rfid_present": [warnings[3]]}
    assert by_row == {0: [warnings[0]]}


def test_the_sheet_can_be_seen_as_excel_draws_it(client, project):
    page = _as(client, "viewer").get(_url(project)).text
    assert 'data-sheet-mode="excel"' in page and "?view=excel" in page

    r = client.get(_url(project, "/sheets/BOX?view=excel"))

    assert r.status_code == 200 and 'class="excel-grid"' in r.text
