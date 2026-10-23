"""Tests for the Google Drive adapter, driven by a stub API client.

The network is not exercised here — but the parts most likely to be wrong are
not the network. They are the mapping from Drive's JSON onto our records, the
pagination loops, and the flags without which a Shared Drive silently returns
nothing. All three are testable against a stub that mimics the client's fluent
chain, and all three fail quietly in production if they are wrong.
"""

from app.adapters.google_drive import GoogleDrive, _to_file


class _Call:
    """One leaf of googleapiclient's ``svc.files().list(...).execute()`` chain."""

    def __init__(self, result, recorder, name, kwargs):
        self._result = result
        recorder.append((name, kwargs))

    def execute(self):
        return self._result


class _Resource:
    def __init__(self, responses, recorder, prefix):
        self._responses = responses
        self._recorder = recorder
        self._prefix = prefix

    def __getattr__(self, method):
        key = f"{self._prefix}.{method}"

        def call(**kwargs):
            queued = self._responses.get(key)
            if isinstance(queued, list):
                result = queued.pop(0) if queued else {}
            else:
                result = queued or {}
            return _Call(result, self._recorder, key, kwargs)

        return call


class StubService:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    def files(self):
        return _Resource(self.responses, self.calls, "files")

    def changes(self):
        return _Resource(self.responses, self.calls, "changes")

    def kwargs_for(self, key):
        return [kw for name, kw in self.calls if name == key]


# ---------------------------------------------------------------------------
# The mapping — where a rename could be mistaken for a replacement
# ---------------------------------------------------------------------------


def test_content_marker_comes_from_the_checksum_not_the_version():
    """Drive's ``version`` bumps on metadata changes; a rename is one.

    Mapping it onto our content marker would make every rename look like a
    replaced photo — re-running the vision model over an unchanged image and
    invalidating findings that were still correct. The checksum moves only when
    the bytes move, so it is the only safe source.
    """
    f = _to_file(
        {
            "id": "abc",
            "name": "box.jpg",
            "mimeType": "image/jpeg",
            "parents": ["folder1"],
            "md5Checksum": "deadbeef",
            "version": "42",
        }
    )

    assert f.version == "deadbeef"


def test_a_rename_does_not_move_the_content_marker():
    before = _to_file({"id": "abc", "name": "DSC_0001.jpg", "md5Checksum": "same", "version": "7"})
    # Same bytes, new name, and Drive has bumped its own version counter.
    after = _to_file({"id": "abc", "name": "BOX_side.jpg", "md5Checksum": "same", "version": "8"})

    assert before.version == after.version  # reconcile sees no change
    assert before.name != after.name


def test_google_native_files_fall_back_to_version():
    """Docs and Sheets have no fixed bytes, so no checksum. Never photos."""
    f = _to_file(
        {
            "id": "d1",
            "name": "Notes",
            "mimeType": "application/vnd.google-apps.document",
            "version": "3",
        }
    )

    assert f.version == "3"
    assert f.is_image is False


def test_trashed_and_folder_flags_map_through():
    folder = _to_file({"id": "f1", "name": "J17", "mimeType": "application/vnd.google-apps.folder"})
    trashed = _to_file({"id": "p1", "name": "box.jpg", "mimeType": "image/jpeg", "trashed": True})

    assert folder.is_folder and not folder.is_image
    assert trashed.trashed and trashed.is_image


# ---------------------------------------------------------------------------
# Shared-drive flags — omitted, a Shared Drive returns nothing and no error
# ---------------------------------------------------------------------------


def test_listing_passes_the_shared_drive_flags():
    svc = StubService({"files.list": {"files": []}})
    GoogleDrive(svc, drive_id="drive-1").list_children("folder-1")

    kw = svc.kwargs_for("files.list")[0]
    assert kw["supportsAllDrives"] is True
    assert kw["includeItemsFromAllDrives"] is True
    assert kw["driveId"] == "drive-1"
    assert kw["corpora"] == "drive"


def test_without_a_shared_drive_no_drive_id_is_sent():
    svc = StubService({"files.list": {"files": []}})
    GoogleDrive(svc).list_children("folder-1")

    kw = svc.kwargs_for("files.list")[0]
    assert kw["supportsAllDrives"] is True
    assert "driveId" not in kw


# ---------------------------------------------------------------------------
# Pagination — a dropped page is a silently half-synced project
# ---------------------------------------------------------------------------


def test_listing_follows_every_page():
    svc = StubService(
        {
            "files.list": [
                {"files": [{"id": "1", "name": "a.jpg"}], "nextPageToken": "p2"},
                {"files": [{"id": "2", "name": "b.jpg"}], "nextPageToken": "p3"},
                {"files": [{"id": "3", "name": "c.jpg"}]},
            ]
        }
    )

    files = GoogleDrive(svc).list_children("folder-1")

    assert [f.id for f in files] == ["1", "2", "3"]
    assert len(svc.kwargs_for("files.list")) == 3
    assert svc.kwargs_for("files.list")[1]["pageToken"] == "p2"


def test_the_change_stream_drains_and_keeps_the_final_token():
    """``newStartPageToken`` arrives only on the last page.

    Storing ``nextPageToken`` instead would replay the same window forever;
    storing nothing would lose the stream's position entirely. Both are quiet.
    """
    svc = StubService(
        {
            "changes.list": [
                {
                    "changes": [{"fileId": "1", "file": {"id": "1", "name": "a.jpg"}}],
                    "nextPageToken": "p2",
                },
                {
                    "changes": [{"fileId": "2", "file": {"id": "2", "name": "b.jpg"}}],
                    "newStartPageToken": "TOKEN-99",
                },
            ]
        }
    )

    page = GoogleDrive(svc).list_changes("TOKEN-1")

    assert [c.file_id for c in page.changes] == ["1", "2"]
    assert page.next_token == "TOKEN-99"
    assert len(svc.kwargs_for("changes.list")) == 2


def test_a_trashed_file_reads_as_removed():
    """Trashing is not deletion to Drive, but it is to us: the file stops
    appearing in listings, so treating it as present leaves the database
    describing something no operator can see."""
    svc = StubService(
        {
            "changes.list": [
                {
                    "changes": [
                        {"fileId": "1", "file": {"id": "1", "name": "a.jpg", "trashed": True}}
                    ],
                    "newStartPageToken": "T2",
                },
            ]
        }
    )

    page = GoogleDrive(svc).list_changes("T1")

    assert page.changes[0].removed is True
    assert page.changes[0].file is None


def test_changes_to_the_shared_drive_itself_are_passed_over():
    """A shared drive's stream also says when the drive itself changed: its
    name, settings or members. Such an entry names no file, and reading it
    as one failed every pass on the missing fileId."""
    svc = StubService(
        {
            "changes.list": [
                {
                    "changes": [
                        {"changeType": "drive", "driveId": "drive-1", "removed": False},
                        {
                            "changeType": "file",
                            "fileId": "1",
                            "file": {"id": "1", "name": "a.jpg", "mimeType": "image/jpeg"},
                        },
                    ],
                    "newStartPageToken": "T2",
                },
            ]
        }
    )

    page = GoogleDrive(svc, drive_id="drive-1").list_changes("T1")

    assert [c.file_id for c in page.changes] == ["1"]
    assert "changeType" in svc.kwargs_for("changes.list")[0]["fields"]


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def test_creating_a_folder_reuses_one_that_already_exists():
    """Drive allows duplicate names, so a blind create makes a second
    ``spreadsheets`` folder on the next run and output splits across both."""
    svc = StubService({"files.list": {"files": [{"id": "existing"}]}})

    folder_id = GoogleDrive(svc).create_folder("parent", "spreadsheets")

    assert folder_id == "existing"
    assert svc.kwargs_for("files.create") == []  # nothing was created


def test_creating_a_folder_when_absent():
    svc = StubService(
        {
            "files.list": {"files": []},
            "files.create": {"id": "new-folder"},
        }
    )

    assert GoogleDrive(svc).create_folder("parent", "spreadsheets") == "new-folder"


def test_uploading_replaces_a_file_of_the_same_name(monkeypatch):
    """Regenerating a joint's sheets should leave one file per type, not a new
    copy each run — and updating in place keeps the file id stable."""

    class _Media:
        def __init__(self, *a, **k):
            pass

    monkeypatch.setitem(
        __import__("sys").modules,
        "googleapiclient.http",
        type("m", (), {"MediaIoBaseUpload": _Media, "MediaIoBaseDownload": object}),
    )

    svc = StubService(
        {
            "files.list": {"files": [{"id": "already-there"}]},
            "files.update": {"id": "already-there"},
        }
    )

    file_id = GoogleDrive(svc).upload("parent", "BOX_J17.xlsx", b"data", "application/vnd.ms-excel")

    assert file_id == "already-there"
    assert svc.kwargs_for("files.create") == []
    assert svc.kwargs_for("files.update")[0]["fileId"] == "already-there"


# ---------------------------------------------------------------------------
# The project folder itself — gone reads as empty, so it is asked for directly
# ---------------------------------------------------------------------------

_FOLDER = {"id": "root", "name": "Rig A", "mimeType": "application/vnd.google-apps.folder"}


def test_a_project_folder_on_the_shared_drive_is_found():
    svc = StubService({"files.get": {**_FOLDER, "driveId": "drive-1"}})
    folder = GoogleDrive(svc, drive_id="drive-1").get_folder("root")

    assert folder is not None and folder.is_folder
    kw = svc.kwargs_for("files.get")[0]
    assert kw["supportsAllDrives"] is True
    assert "driveId" in kw["fields"]


def test_a_project_folder_moved_off_the_shared_drive_is_not_found():
    """``files.get`` is not scoped to the drive, so the move shows only here."""
    elsewhere = StubService({"files.get": {**_FOLDER, "driveId": "another-drive"}})
    my_drive = StubService({"files.get": dict(_FOLDER)})

    assert GoogleDrive(elsewhere, drive_id="drive-1").get_folder("root") is None
    assert GoogleDrive(my_drive, drive_id="drive-1").get_folder("root") is None


def test_several_folders_are_listed_fifty_to_a_request():
    """One query names fifty parents; each file is given to the folder it is
    in, every page followed."""
    ids = [f"j{n}" for n in range(60)]
    svc = StubService(
        {
            "files.list": [
                {"files": [{"id": "a", "name": "a.jpg", "parents": ["j0"]}], "nextPageToken": "p2"},
                {"files": [{"id": "b", "name": "b.jpg", "parents": ["j49"]}]},
                {"files": [{"id": "c", "name": "c.jpg", "parents": ["j59"]}]},
            ]
        }
    )

    found = GoogleDrive(svc).list_children_of(ids)

    asked = svc.kwargs_for("files.list")
    assert len(asked) == 3  # two pages of the first fifty, one of the rest
    assert asked[0]["q"].count(" in parents") == 50
    assert asked[2]["q"].startswith("('j50' in parents or ")
    assert asked[0]["q"].endswith(") and trashed = false")
    assert [f.id for f in found["j0"]] == ["a"]
    assert [f.id for f in found["j49"]] == ["b"]
    assert [f.id for f in found["j59"]] == ["c"]
    assert found["j1"] == []


def _real_client(*responses):
    """Google's own client, from the API description it ships with, answered
    by canned responses: nothing leaves the machine, but every call is
    checked against the real API as it is built.

    The stub above accepts any keyword. The real client refuses one the
    method does not take, before any request is made; ``corpora`` on
    ``changes.list`` failed every pass that way, and no stub could say so.
    """
    import json

    from googleapiclient.discovery import build
    from googleapiclient.http import HttpMockSequence

    http = HttpMockSequence([({"status": "200"}, json.dumps(r)) for r in responses])
    return build("drive", "v3", http=http, static_discovery=True)


def test_every_call_is_one_the_real_drive_api_accepts():
    folder = {**_FOLDER, "driveId": "drive-1", "parents": ["root"]}
    drive = GoogleDrive(
        _real_client(
            {"startPageToken": "1"},
            {"files": [folder]},
            {"changes": [], "newStartPageToken": "2"},
            folder,
            {"files": [{"id": "root"}]},
            {"files": []},
            {"id": "made"},
            {"files": []},
            {"id": "uploaded"},
            {"id": "uploaded"},
            {"files": [{"id": "p", "name": "p.jpg", "parents": ["root"]}]},
        ),
        drive_id="drive-1",
    )

    assert drive.get_start_token() == "1"
    assert [f.id for f in drive.list_children("root")] == ["root"]
    assert drive.list_changes("1").next_token == "2"
    assert drive.get_folder("root").id == "root"
    assert drive.find_folder("parent", "J17") == "root"
    assert drive.create_folder("parent", "spreadsheets") == "made"
    assert drive.upload("parent", "BOX.xlsx", b"x", "application/octet-stream") == "uploaded"
    drive.rename_file("uploaded", "BOX_PAR-1233.xlsx")
    assert [f.id for f in drive.list_children_of(["root", "other"])["root"]] == ["p"]


def test_a_project_folder_drive_cannot_find_is_not_found():
    """Deleted or no longer shared: Drive answers 404."""
    import httplib2
    from googleapiclient.errors import HttpError

    class _NotFound(StubService):
        def files(self):
            class _Files:
                def get(self, **kwargs):
                    raise HttpError(httplib2.Response({"status": 404}), b"File not found")

            return _Files()

    assert GoogleDrive(_NotFound(), drive_id="drive-1").get_folder("root") is None
