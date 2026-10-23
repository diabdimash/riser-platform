"""The seam to Google Drive.

Third seam in the system, same shape as the vision model and the database, and
for the same reason: the reconcile pass is the most intricate logic here and it
must be testable without a Google account.

Drive is reached through its API and never as a mounted filesystem (ADR-0007).
The interface below is shaped by that decision — in particular by the two ways
of finding out what is there, which have very different costs:

  * ``list_children`` lists one folder, and ``list_children_of`` many at once:
    fifty folders to a request. Finding every photo in a project this way
    still grows with its joints, a fiftieth as fast; it is for a project's
    first walk, and for a folder the change stream says nothing inside of.

  * ``list_changes`` returns everything that changed across the drive since a
    token, paginated. Its cost tracks the number of *changes*, not the number
    of joints. This is the call that makes the design work, and the reason
    ``project.drive_change_token`` exists.

A project that has never been reconciled pays the walk once. Every pass after
that is incremental.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

# Drive's own type for a folder. Anything else is a file.
FOLDER_MIME = "application/vnd.google-apps.folder"

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff")


@dataclass(frozen=True)
class DriveFile:
    id: str
    name: str
    mime_type: str = ""
    parents: tuple = ()
    modified_time: str | None = None

    # Drive's own change marker, bumped whenever content changes. Comparing it
    # is how a replaced photo is told from an untouched one — cheaper and more
    # reliable than re-reading bytes, and unlike mtime it is not something a
    # sync client can quietly rewrite.
    version: str | None = None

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
    file: DriveFile | None = None


@dataclass
class ChangePage:
    changes: list = field(default_factory=list)
    next_token: str | None = None


class Drive(Protocol):
    def get_start_token(self) -> str:
        """A token marking 'now', for a project being synced the first time."""
        ...

    def list_children(self, folder_id: str) -> list:
        """Immediate children of a folder, every page of them."""
        ...

    def list_children_of(self, folder_ids: list) -> dict:
        """``{folder_id: [children]}`` for several folders: one request (and
        its pages) per fifty folders rather than one per folder."""
        ...

    def list_changes(self, token: str) -> ChangePage:
        """Everything changed since ``token``, plus the token to use next."""
        ...

    def get_folder(self, folder_id: str) -> DriveFile | None:
        """The folder itself, or None if it is not where the system looks.

        None covers deleted, no longer shared, and moved off the configured
        shared drive: in each the folder's children list as empty rather than
        as an error, so this is how the pass tells "nothing changed" from
        "the project is gone". One request.
        """
        ...

    def download(self, file_id: str) -> bytes: ...

    def rename_file(self, file_id: str, name: str) -> None:
        """Give a file another name, keeping its id and content."""
        ...

    def create_folder(self, parent_id: str, name: str) -> str: ...

    def find_folder(self, parent_id: str, name: str) -> str | None:
        """The id of a subfolder with this name, or None. One request.

        For looking at one joint without listing a project of thousands.
        """
        ...

    def upload(self, parent_id: str, name: str, content: bytes, mime_type: str) -> str:
        """Create or replace a file by name within a folder. Returns its id."""
        ...
