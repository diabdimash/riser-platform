"""The real Drive adapter, on top of Google's API client.

Satisfies the ``Drive`` protocol in ``app/drive.py``. Everything the reconcile
pass depends on is exercised against ``FakeDrive`` in the tests; this is the
transport, and the notes below are the parts that are easy to get wrong and
hard to notice.

UNVERIFIED: written without Google credentials to test against. The call
shapes follow Drive API v3, but expect to fix something on first contact.
Scopes, shared-drive flags, and the change-stream loop are the likely spots.
"""

from __future__ import annotations

import io
import os

from ..drive import ChangePage, DriveChange, DriveFile

# Read and write: the service account discovers photos and files generated
# spreadsheets back into the project folder.
SCOPES = ["https://www.googleapis.com/auth/drive"]

# Everything the reconcile pass reads off a file. Drive returns a minimal set
# unless fields are named explicitly, so an omission here shows up as a
# mysteriously empty attribute rather than an error.
FILE_FIELDS = "id, name, mimeType, parents, modifiedTime, trashed, md5Checksum, version"


def credentials_from_env():
    """The identity the system acts as in Drive.

    A service account is the production identity (ADR-0006): not a person,
    so nobody leaving, changing a password or revoking consent stops the
    automation, and it sees only what is shared with it.

    A person's Google account, approved once in a browser, is the fallback
    for testing where no service account is available yet (ADR-0013). It
    works on a shared drive because files created there belong to the
    drive, not to whoever created them. It is not for production: the
    system would act as that person, and stop when they do.

    Exactly one must be configured; both is refused rather than guessed at.
    """
    service_account_file = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE")
    user_token_file = os.environ.get("GOOGLE_USER_TOKEN_FILE")

    if service_account_file and user_token_file:
        raise RuntimeError("Set GOOGLE_SERVICE_ACCOUNT_FILE or GOOGLE_USER_TOKEN_FILE, not both.")
    if service_account_file:
        from google.oauth2 import service_account

        return service_account.Credentials.from_service_account_file(
            service_account_file, scopes=SCOPES
        )
    if user_token_file:
        from google.oauth2.credentials import Credentials

        # Holds a refresh token; the client library renews the short-lived
        # access token from it as needed.
        return Credentials.from_authorized_user_file(user_token_file, SCOPES)
    raise RuntimeError(
        "No Drive identity: set GOOGLE_SERVICE_ACCOUNT_FILE, or GOOGLE_USER_TOKEN_FILE for testing."
    )


def _quoted(value: str) -> str:
    """A value for a Drive search query, quoted and escaped.

    Names come from people: a folder called O'Brien would otherwise end the
    string early and turn the query into an error, or into a different query.
    """
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _to_file(payload: dict) -> DriveFile:
    """Map Drive's JSON onto our record.

    THE CONTENT MARKER IS ``md5Checksum``, NOT ``version``. Drive's ``version``
    is documented as increasing on *every* server-side change including ones
    invisible to the user — renaming a file bumps it. Using it here would make
    a rename indistinguishable from a replacement, which is precisely the
    distinction ADR-0007's identity decision exists to preserve, and would
    silently re-run the vision model over unchanged photos.

    ``md5Checksum`` moves only when the bytes move. It is absent for
    Google-native formats (Docs, Sheets), which have no fixed bytes — those are
    never photos, so falling back to ``version`` for them costs nothing.
    """
    return DriveFile(
        id=payload["id"],
        name=payload.get("name", ""),
        mime_type=payload.get("mimeType", ""),
        parents=tuple(payload.get("parents") or ()),
        modified_time=payload.get("modifiedTime"),
        version=payload.get("md5Checksum") or payload.get("version"),
        trashed=bool(payload.get("trashed")),
    )


class GoogleDrive:
    def __init__(self, service, drive_id: str | None = None):
        """``drive_id`` is set when the project lives on a Shared Drive.

        It scopes the change stream to that drive. Without it, changes are
        those of the service account's own My Drive, which for a shared folder
        is the wrong stream and comes back quietly empty.
        """
        self._svc = service
        self._drive_id = drive_id

    @classmethod
    def from_env(cls) -> GoogleDrive:
        from googleapiclient.discovery import build

        # cache_discovery=False: the default on-disk discovery cache warns and
        # misbehaves in containers with no writable home directory.
        service = build("drive", "v3", credentials=credentials_from_env(), cache_discovery=False)
        return cls(service, drive_id=os.environ.get("GOOGLE_SHARED_DRIVE_ID"))

    # -- shared-drive flags -------------------------------------------------
    #
    # These must be on EVERY call. A folder on a Shared Drive is invisible
    # without them — the API returns an empty list rather than an error, so the
    # failure looks like "the project has no joints" instead of like a
    # permissions problem.

    @property
    def _shared(self) -> dict:
        """For ``files.list``."""
        params = self._shared_changes
        if self._drive_id:
            params["corpora"] = "drive"
        return params

    @property
    def _shared_changes(self) -> dict:
        """For ``changes.list``, which takes the same flags but not ``corpora``:
        the client refuses the request outright, so with it every pass after a
        project's first failed before reaching Drive."""
        params: dict = {"supportsAllDrives": True, "includeItemsFromAllDrives": True}
        if self._drive_id:
            params["driveId"] = self._drive_id
        return params

    # -- Drive --------------------------------------------------------------

    def get_start_token(self) -> str:
        params: dict = {"supportsAllDrives": True}
        if self._drive_id:
            params["driveId"] = self._drive_id
        return self._svc.changes().getStartPageToken(**params).execute()["startPageToken"]

    def list_children(self, folder_id: str) -> list:
        return self._listing(f"{_quoted(folder_id)} in parents and trashed = false")

    # Folders asked about in one listing. Drive limits how long a query may
    # be; fifty parents stays well inside it.
    PARENTS_PER_LISTING = 50

    def list_children_of(self, folder_ids: list) -> dict:
        ids = list(dict.fromkeys(folder_ids))
        out: dict = {folder_id: [] for folder_id in ids}
        for start in range(0, len(ids), self.PARENTS_PER_LISTING):
            batch = ids[start : start + self.PARENTS_PER_LISTING]
            parents = " or ".join(f"{_quoted(folder_id)} in parents" for folder_id in batch)
            for f in self._listing(f"({parents}) and trashed = false"):
                for parent in f.parents:
                    if parent in out:
                        out[parent].append(f)
        return out

    def _listing(self, q: str) -> list:
        """Every file a query finds, following pagination.

        Drive caps a page at 1000; a joint folder never approaches that, but a
        project folder with thousands of joints does — and a missed page is a
        silently half-synced project.
        """
        out: list = []
        token = None
        while True:
            resp = (
                self._svc.files()
                .list(
                    q=q,
                    fields=f"nextPageToken, files({FILE_FIELDS})",
                    pageSize=1000,
                    pageToken=token,
                    **self._shared,
                )
                .execute()
            )
            out.extend(_to_file(f) for f in resp.get("files", []))
            token = resp.get("nextPageToken")
            if not token:
                return out

    def list_changes(self, token: str) -> ChangePage:
        """Drain the change stream from ``token``.

        Drive returns ``nextPageToken`` while more pages remain and
        ``newStartPageToken`` only on the last one. Returning the former as the
        stored token would replay the same window forever; returning nothing
        would lose the stream's position. Both are quiet failures, so the loop
        runs to the end and keeps the final token.
        """
        changes: list = []
        page = token
        while True:
            resp = (
                self._svc.changes()
                .list(
                    pageToken=page,
                    fields=(
                        "nextPageToken, newStartPageToken, "
                        f"changes(changeType, fileId, removed, file({FILE_FIELDS}))"
                    ),
                    pageSize=1000,
                    includeRemoved=True,
                    **self._shared_changes,
                )
                .execute()
            )

            for entry in resp.get("changes", []):
                # On a shared drive the stream also carries changes to the
                # drive itself (its name, settings, members), which name no
                # file. Nothing here is about photos; reading one as a file
                # failed every pass on its missing fileId.
                if entry.get("changeType", "file") != "file" or not entry.get("fileId"):
                    continue
                payload = entry.get("file")
                # A trashed file is gone from our point of view: it stops
                # appearing in listings, so treating it as present would leave
                # the database describing something no operator can see.
                removed = bool(entry.get("removed")) or bool(payload and payload.get("trashed"))
                changes.append(
                    DriveChange(
                        file_id=entry["fileId"],
                        removed=removed,
                        file=_to_file(payload) if payload and not removed else None,
                    )
                )

            if resp.get("nextPageToken"):
                page = resp["nextPageToken"]
                continue
            return ChangePage(changes=changes, next_token=resp.get("newStartPageToken", page))

    def get_folder(self, folder_id: str) -> DriveFile | None:
        """The folder, if it is still where the listings look.

        ``files.get`` is not scoped to a drive the way listings are, so a
        folder moved to someone's My Drive still comes back here; ``driveId``
        is how that move shows. A folder deleted or no longer shared is a 404.
        """
        from googleapiclient.errors import HttpError

        try:
            payload = (
                self._svc.files()
                .get(fileId=folder_id, fields=f"{FILE_FIELDS}, driveId", supportsAllDrives=True)
                .execute()
            )
        except HttpError as e:
            if e.resp.status == 404:
                return None
            raise
        if self._drive_id and payload.get("driveId") != self._drive_id:
            return None
        return _to_file(payload)

    def rename_file(self, file_id: str, name: str) -> None:
        """Metadata only: the id and the bytes stay, so links keep working."""
        self._svc.files().update(
            fileId=file_id, body={"name": name}, fields="id", supportsAllDrives=True
        ).execute()

    def download(self, file_id: str) -> bytes:
        from googleapiclient.http import MediaIoBaseDownload

        buf = io.BytesIO()
        request = self._svc.files().get_media(fileId=file_id, supportsAllDrives=True)
        downloader = MediaIoBaseDownload(buf, request)
        done = False
        while not done:
            _status, done = downloader.next_chunk()
        return buf.getvalue()

    def create_folder(self, parent_id: str, name: str) -> str:
        """Find a subfolder by name, creating it if absent.

        Drive permits duplicate names in one folder, so this looks first —
        otherwise a second run creates a second ``spreadsheets`` folder and
        output starts landing in two places.
        """
        existing = self.find_folder(parent_id, name)
        if existing:
            return existing

        created = (
            self._svc.files()
            .create(
                body={
                    "name": name,
                    "mimeType": "application/vnd.google-apps.folder",
                    "parents": [parent_id],
                },
                fields="id",
                supportsAllDrives=True,
            )
            .execute()
        )
        return created["id"]

    def find_folder(self, parent_id: str, name: str) -> str | None:
        found = (
            self._svc.files()
            .list(
                q=(
                    f"{_quoted(parent_id)} in parents and name = {_quoted(name)} "
                    "and mimeType = 'application/vnd.google-apps.folder' "
                    "and trashed = false"
                ),
                fields="files(id)",
                pageSize=1,
                **self._shared,
            )
            .execute()
            .get("files", [])
        )
        return found[0]["id"] if found else None

    def upload(
        self, parent_id: str, name: str, content: bytes, mime_type: str = "application/octet-stream"
    ) -> str:
        """Create the file, or replace the contents of one already there.

        Replacing rather than adding matters: regenerating a joint's sheets
        should leave one spreadsheet per type, not accumulate a new copy each
        run. Updating in place also keeps the file id stable, so anything
        already pointing at it keeps working.
        """
        from googleapiclient.http import MediaIoBaseUpload

        media = MediaIoBaseUpload(io.BytesIO(content), mimetype=mime_type, resumable=False)

        existing = (
            self._svc.files()
            .list(
                q=f"{_quoted(parent_id)} in parents and name = {_quoted(name)} and trashed = false",
                fields="files(id)",
                pageSize=1,
                **self._shared,
            )
            .execute()
            .get("files", [])
        )

        if existing:
            updated = (
                self._svc.files()
                .update(
                    fileId=existing[0]["id"],
                    media_body=media,
                    fields="id",
                    supportsAllDrives=True,
                )
                .execute()
            )
            return updated["id"]

        created = (
            self._svc.files()
            .create(
                body={"name": name, "parents": [parent_id]},
                media_body=media,
                fields="id",
                supportsAllDrives=True,
            )
            .execute()
        )
        return created["id"]
