"""The seam to Google Drive.

Third seam in the system, same shape as the vision model and the database, and
for the same reason: the reconcile pass is the most intricate logic here and it
must be testable without a Google account.

Drive is reached through its API and never as a mounted filesystem (ADR-0007).
The interface below is shaped by that decision — in particular by the two ways
of finding out what is there, which have very different costs:

  * ``list_children`` walks one folder. Finding every photo in a project this
    way costs one call per joint, which is the O(joints) behaviour the old
    system had over syscalls. Used only for the first sync of a project.

  * ``list_changes`` returns everything that changed across the drive since a
    token, paginated. Its cost tracks the number of *changes*, not the number
    of joints. This is the call that makes the design work, and the reason
    ``project.drive_change_token`` exists.

A project that has never been reconciled pays the walk once. Every pass after
that is incremental.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol

# Drive's own type for a folder. Anything else is a file.
FOLDER_MIME = "application/vnd.google-apps.folder"

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff")


@dataclass(frozen=True)
class DriveFile:
    id: str
    name: str
    mime_type: str = ""
    parents: tuple = ()
    modified_time: Optional[str] = None

    # Drive's own change marker, bumped whenever content changes. Comparing it
    # is how a replaced photo is told from an untouched one — cheaper and more
    # reliable than re-reading bytes, and unlike mtime it is not something a
    # sync client can quietly rewrite.
    version: Optional[str] = None

    trashed: bool = False

    @property
    def is_folder(self) -> bool:
        return self.mime_type == FOLDER_MIME

    @property
    def is_image(self) -> bool:
        return (not self.is_folder) and self.name.lower().endswith(IMAGE_SUFFIXES)


@dataclass(frozen=True)
class DriveChange:
    """One entry from the change stream.

    ``removed`` covers deletion, trashing, and losing access — from our side
    they are the same fact: the file is no longer there for us.
    """
    file_id: str
    removed: bool = False
    file: Optional[DriveFile] = None


@dataclass
class ChangePage:
    changes: list = field(default_factory=list)
    next_token: Optional[str] = None


class Drive(Protocol):
    def get_start_token(self) -> str:
        """A token marking 'now', for a project being synced the first time."""
        ...

    def list_children(self, folder_id: str) -> list:
        """Immediate children of a folder. One API call's worth."""
        ...

    def list_changes(self, token: str) -> ChangePage:
        """Everything changed since ``token``, plus the token to use next."""
        ...

    def download(self, file_id: str) -> bytes:
        ...

    def create_folder(self, parent_id: str, name: str) -> str:
        ...

    def find_folder(self, parent_id: str, name: str) -> Optional[str]:
        """The id of a subfolder with this name, or None. One request.

        For looking at one joint without listing a project of thousands.
        """
        ...

    def upload(self, parent_id: str, name: str, content: bytes,
               mime_type: str) -> str:
        """Create or replace a file by name within a folder. Returns its id."""
        ...


# ---------------------------------------------------------------------------
# In-memory implementation
# ---------------------------------------------------------------------------

class FakeDrive:
    """A Drive that lives in dictionaries, with a real change log.

    The change log is the part worth faking properly: reconcile's correctness
    depends on it, so the fake records every mutation as a change the way Drive
    does, rather than letting tests assert against a static tree.
    """

    def __init__(self):
        self.files: dict = {}
        self._changes: list = []          # (sequence, DriveChange)
        self._seq = 0
        self._n = 0

    # -- test construction --------------------------------------------------

    def _next_id(self, prefix="f") -> str:
        self._n += 1
        return f"{prefix}{self._n}"

    def _record(self, change: DriveChange) -> None:
        self._seq += 1
        self._changes.append((self._seq, change))

    def add_folder(self, name: str, parent_id: Optional[str] = None) -> str:
        fid = self._next_id("folder")
        f = DriveFile(fid, name, FOLDER_MIME, (parent_id,) if parent_id else ())
        self.files[fid] = f
        self._record(DriveChange(fid, file=f))
        return fid

    def add_file(self, name: str, parent_id: str, content: bytes = b"x",
                 version: str = "1") -> str:
        fid = self._next_id("file")
        f = DriveFile(fid, name, "image/jpeg", (parent_id,), version=version)
        self.files[fid] = f
        self._contents = getattr(self, "_contents", {})
        self._contents[fid] = content
        self._record(DriveChange(fid, file=f))
        return fid

    def replace_file(self, file_id: str, content: bytes = b"y",
                     version: str = "2") -> None:
        """Same file, new content — the case that must be distinguishable."""
        old = self.files[file_id]
        f = DriveFile(old.id, old.name, old.mime_type, old.parents,
                      old.modified_time, version)
        self.files[file_id] = f
        getattr(self, "_contents", {})[file_id] = content
        self._record(DriveChange(file_id, file=f))

    def rename_file(self, file_id: str, name: str) -> None:
        """A rename must NOT read as a new photo — the id is the identity."""
        old = self.files[file_id]
        f = DriveFile(old.id, name, old.mime_type, old.parents,
                      old.modified_time, old.version)
        self.files[file_id] = f
        self._record(DriveChange(file_id, file=f))

    def remove_file(self, file_id: str) -> None:
        self.files.pop(file_id, None)
        self._record(DriveChange(file_id, removed=True))

    # -- Drive --------------------------------------------------------------

    def get_start_token(self) -> str:
        return str(self._seq)

    def list_children(self, folder_id: str) -> list:
        return [f for f in self.files.values() if folder_id in f.parents]

    def list_changes(self, token: str) -> ChangePage:
        since = int(token or 0)
        changes = [c for seq, c in self._changes if seq > since]
        return ChangePage(changes=changes, next_token=str(self._seq))

    def download(self, file_id: str) -> bytes:
        return getattr(self, "_contents", {})[file_id]

    def create_folder(self, parent_id: str, name: str) -> str:
        return self.find_folder(parent_id, name) or self.add_folder(name, parent_id)

    def find_folder(self, parent_id: str, name: str) -> Optional[str]:
        for f in self.list_children(parent_id):
            if f.is_folder and f.name == name:
                return f.id
        return None

    def upload(self, parent_id: str, name: str, content: bytes,
               mime_type: str = "application/octet-stream") -> str:
        for f in self.list_children(parent_id):
            if not f.is_folder and f.name == name:
                self.replace_file(f.id, content)
                return f.id
        return self.add_file(name, parent_id, content)
