"""A Drive that lives in dictionaries, with a real change log."""

from __future__ import annotations

from app.drive import FOLDER_MIME, ChangePage, DriveChange, DriveFile


class FakeDrive:
    """A Drive that lives in dictionaries, with a real change log.

    The change log is the part worth faking properly: reconcile's correctness
    depends on it, so the fake records every mutation as a change the way Drive
    does, rather than letting tests assert against a static tree.
    """

    def __init__(self):
        self.files: dict = {}
        self._changes: list = []  # (sequence, DriveChange)
        self._seq = 0
        self._n = 0
        self.listings = 0  # folder-listing requests the adapter would make

    # -- test construction --------------------------------------------------

    def _next_id(self, prefix="f") -> str:
        self._n += 1
        return f"{prefix}{self._n}"

    def _record(self, change: DriveChange) -> None:
        self._seq += 1
        self._changes.append((self._seq, change))

    def add_folder(self, name: str, parent_id: str | None = None) -> str:
        fid = self._next_id("folder")
        f = DriveFile(fid, name, FOLDER_MIME, (parent_id,) if parent_id else ())
        self.files[fid] = f
        self._record(DriveChange(fid, file=f))
        return fid

    def add_file(self, name: str, parent_id: str, content: bytes = b"x", version: str = "1") -> str:
        fid = self._next_id("file")
        f = DriveFile(fid, name, "image/jpeg", (parent_id,), version=version)
        self.files[fid] = f
        self._contents = getattr(self, "_contents", {})
        self._contents[fid] = content
        self._record(DriveChange(fid, file=f))
        return fid

    def replace_file(self, file_id: str, content: bytes = b"y", version: str = "2") -> None:
        """Same file, new content — the case that must be distinguishable."""
        old = self.files[file_id]
        f = DriveFile(old.id, old.name, old.mime_type, old.parents, old.modified_time, version)
        self.files[file_id] = f
        getattr(self, "_contents", {})[file_id] = content
        self._record(DriveChange(file_id, file=f))

    def rename_file(self, file_id: str, name: str) -> None:
        """A rename must NOT read as a new photo — the id is the identity."""
        old = self.files[file_id]
        f = DriveFile(old.id, name, old.mime_type, old.parents, old.modified_time, old.version)
        self.files[file_id] = f
        self._record(DriveChange(file_id, file=f))

    def remove_file(self, file_id: str) -> None:
        self.files.pop(file_id, None)
        self._record(DriveChange(file_id, removed=True))

    def move_file(self, file_id: str, parent_id: str) -> None:
        """Same file, same content, another folder — Drive keeps the id."""
        old = self.files[file_id]
        f = DriveFile(old.id, old.name, old.mime_type, (parent_id,), old.modified_time, old.version)
        self.files[file_id] = f
        self._record(DriveChange(file_id, file=f))

    def trash_file(self, file_id: str, trashed: bool = True) -> None:
        """Into the trash, or back out of it with ``trashed=False``.

        Recorded as Drive sends it, a change carrying the file with
        ``trashed`` set, not as a removal: the pass must not depend on the
        adapter having translated it.
        """
        old = self.files[file_id]
        f = DriveFile(
            old.id, old.name, old.mime_type, old.parents, old.modified_time, old.version, trashed
        )
        self.files[file_id] = f
        self._record(DriveChange(file_id, file=f))

    # -- Drive --------------------------------------------------------------

    def get_start_token(self) -> str:
        return str(self._seq)

    def list_children(self, folder_id: str) -> list:
        # Like the adapter's query: the trash is not listed.
        self.listings += 1
        return [f for f in self.files.values() if folder_id in f.parents and not f.trashed]

    def list_children_of(self, folder_ids: list) -> dict:
        # Requests as the adapter makes them: one per fifty folders.
        ids = list(dict.fromkeys(folder_ids))
        self.listings += -(-len(ids) // 50)
        return {
            folder_id: [f for f in self.files.values() if folder_id in f.parents and not f.trashed]
            for folder_id in ids
        }

    def get_folder(self, folder_id: str) -> DriveFile | None:
        f = self.files.get(folder_id)
        return f if f is not None and f.is_folder else None

    def list_changes(self, token: str) -> ChangePage:
        since = int(token or 0)
        changes = [c for seq, c in self._changes if seq > since]
        return ChangePage(changes=changes, next_token=str(self._seq))

    def download(self, file_id: str) -> bytes:
        return getattr(self, "_contents", {})[file_id]

    def create_folder(self, parent_id: str, name: str) -> str:
        return self.find_folder(parent_id, name) or self.add_folder(name, parent_id)

    def find_folder(self, parent_id: str, name: str) -> str | None:
        for f in self.list_children(parent_id):
            if f.is_folder and f.name == name:
                return f.id
        return None

    def upload(
        self, parent_id: str, name: str, content: bytes, mime_type: str = "application/octet-stream"
    ) -> str:
        for f in self.list_children(parent_id):
            if not f.is_folder and f.name == name:
                self.replace_file(f.id, content)
                return f.id
        return self.add_file(name, parent_id, content)
