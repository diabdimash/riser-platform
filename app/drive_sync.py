"""Bringing the database into agreement with Drive.

Drive is authoritative for what files exist; the database is authoritative for
what has been done with them (ADR-0008). This pass exists to keep the first
kind of fact current, and it is the only place that reads Drive to discover
things rather than to fetch something specific.

Two modes, and the difference is the whole point of ADR-0007:

  * **First sync** walks the project — one listing for the joint folders,
    then one per fifty joint folders for their photos. It grows with the
    joints, and is paid once, and only once.

  * **Every pass after that** lists the project's folder (a page per
    thousand joints) and reads the change stream, whose cost tracks how many
    files changed rather than how many exist. A project with two thousand
    joints and one new photo costs a few requests, not two thousand.

The pass deliberately does not extract anything or generate anything. It
records what is there and reports what that implies; deciding to act on it is
the scheduler's job. Keeping discovery separate from work means a reconcile can
run often and cheaply without committing to spend.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from datetime import timedelta

from .access import checked_access
from .drive import Drive, DriveFile
from .inspection.joint import JointNotFound, JointRecord, same_joint
from .inspection.renames import HELD_BECAUSE, serial_change
from .repository import Repository

logger = logging.getLogger(__name__)


@dataclass
class ReconcileResult:
    """What the pass found. Counts for reporting, ids for the scheduler."""

    joints_discovered: int = 0
    photos_discovered: int = 0
    photos_replaced: int = 0
    photos_removed: int = 0
    # Already known: moved from another joint's folder, or back out of the
    # trash. Not new, and not queued for that reason alone.
    photos_moved: int = 0
    photos_restored: int = 0

    # Photos this pass newly discovered or found replaced. Useful for
    # reporting what a run surfaced — but NOT the work queue.
    #
    # The queue is ``Repository.pending_extraction``, which asks the database
    # what lacks findings rather than asking Drive what changed. The two are
    # different questions, and only the first one is safe: a photo discovered
    # by an earlier pass but never successfully read produces no change event,
    # so a queue built from the change stream would drop it and never mention
    # it again. Work to do is a property of state, not of recent events.
    surfaced: list = field(default_factory=list)

    joints_renamed: int = 0

    full_sync: bool = False
    error: str | None = None
    # Another check had the project, or one ran moments ago.
    skipped: bool = False

    @property
    def changed(self) -> bool:
        return bool(
            self.full_sync
            or self.joints_discovered
            or self.joints_renamed
            or self.photos_discovered
            or self.photos_replaced
            or self.photos_removed
            or self.photos_moved
            or self.photos_restored
        )


class ProjectFolderUnavailable(Exception):
    """The project's Drive folder is not where the pass looks any more."""


# Stored as the project's reconcile error and shown on its dashboard as
# written, so they say what to do. Fixed text, so the page can tell a folder
# problem, which a new folder in Settings may be the answer to, from others.
FOLDER_MISSING = (
    "The project's Drive folder could not be found. It may have been moved out of the "
    "shared drive, deleted, or no longer shared with the service account. If it was moved "
    "or unshared, move it back or share it again in Drive."
)
FOLDER_TRASHED = "The project's Drive folder is in the trash. Take it out of the trash in Drive."


def is_folder_problem(error: str | None) -> bool:
    return error in (FOLDER_MISSING, FOLDER_TRASHED)


def reconcile_project(
    repo: Repository,
    drive: Drive,
    project_id: str,
    min_age_seconds: int = 0,
) -> ReconcileResult:
    """Bring the project up to date with Drive, if no other check is.

    One check per project at a time: the scheduled check and someone opening
    the dashboard can start together, and both would advance the same change
    token. ``min_age_seconds`` also skips a check when one finished that
    recently, so a dashboard opened by several people costs one.
    """
    project = repo.get_project(project_id)
    if project is None:
        return ReconcileResult(error=f"No project {project_id!r}.")
    with repo.drive_check_lock(project_id, min_age_seconds) as ours:
        if not ours:
            return ReconcileResult(skipped=True)
        return _reconcile(repo, drive, project)


def _reconcile(repo: Repository, drive: Drive, project) -> ReconcileResult:
    project_id = project.id
    token = repo.get_project_sync(project_id)
    first_ever = not token and not repo.list_joints(project_id)

    try:
        _check_project_folder(drive, project)
        if token:
            result = _incremental(repo, drive, project, token)
        else:
            result = _first_sync(repo, drive, project, quiet=first_ever)
    except Exception as e:
        # A project whose folder was never shared with the service account
        # fails here, and reporting it is the point: it stays invisible to
        # automation while remaining visible to an operator with their own
        # access, which is a confusing state to leave unexplained (ADR-0006).
        said = _said(e)
        if not isinstance(e, ProjectFolderUnavailable):
            logger.exception("Drive check failed for project %s", project_id)
        repo.set_project_sync(project_id, token, error=said)
        return ReconcileResult(error=said)

    # When the check ran is the project's own state (last_succeeded_at); the
    # trail gets an entry only for a check that found something. Each photo
    # that arrived, went, moved or was replaced has its own entry already,
    # written with it.
    repo.set_project_sync(project_id, result_token(result, drive), error=None)
    if result.changed:
        repo.add_audit(
            event="project.reconciled",
            actor="system",
            project_id=project_id,
            detail={
                "full_sync": result.full_sync,
                "joints_discovered": result.joints_discovered,
                "joints_renamed": result.joints_renamed,
                "photos_discovered": result.photos_discovered,
                "photos_replaced": result.photos_replaced,
                "photos_removed": result.photos_removed,
                "photos_moved": result.photos_moved,
                "photos_restored": result.photos_restored,
                "surfaced": len(result.surfaced),
            },
        )
    return result


def _said(e: Exception) -> str:
    """The reason a check failed, as the dashboard shows it.

    A folder problem is already a sentence that says what to do. Anything
    else is unexpected: it is named by its kind as well, since some errors
    say almost nothing alone (a missing key reads as just ``'fileId'``), and
    the whole of it is in the log.
    """
    if isinstance(e, ProjectFolderUnavailable):
        return str(e)
    return (
        f"Something went wrong while checking Drive ({type(e).__name__}: {e}). "
        "The full error is in the app's log."
    )


def result_token(result: ReconcileResult, drive: Drive) -> str:
    return getattr(result, "_token", None) or drive.get_start_token()


# ---------------------------------------------------------------------------


def _check_project_folder(drive, project) -> None:
    """Refuse to reconcile a project whose folder has gone.

    Listings are scoped to the shared drive, and a folder moved out of it,
    deleted, or no longer shared lists as empty rather than failing. Without
    this a project whose folder went elsewhere would reconcile to nothing
    every hour, look healthy, and never say why its photos stopped coming.
    """
    folder = drive.get_folder(project.drive_folder_id)
    if folder is None:
        raise ProjectFolderUnavailable(FOLDER_MISSING)
    if folder.trashed:
        raise ProjectFolderUnavailable(FOLDER_TRASHED)


def _first_sync(repo, drive, project, quiet: bool = False) -> ReconcileResult:
    """Walk the project once, and take a change token for next time.

    ``quiet`` for a project's very first walk, which finds everything: its
    joints' trails need not each say "4 new photos", and nobody needs
    telling about all of it.

    The token is taken *before* the walk. Taking it afterwards would silently
    drop anything that changed while the walk was running — the window is
    small, but a photo lost that way stays lost until something else touches
    it, which is exactly the kind of gap nobody notices.
    """
    result = ReconcileResult(full_sync=True)
    result._token = drive.get_start_token()  # type: ignore[attr-defined]

    root = drive.list_children(project.drive_folder_id)
    _note_loose_photos(repo, project, root)
    folders = _joint_folders(project, root)
    joints = _ProjectJoints(repo, drive, project, result, folders)
    walked = {}
    for entry in folders:
        joint = joints.for_folder(entry, walk=False)  # walked below, all together
        if joint is not None:
            walked[entry.id] = joint
    joints.note_missing()

    present = set()
    children = drive.list_children_of(list(walked))
    for folder_id, joint in walked.items():
        for child in children[folder_id]:
            if not child.is_image or child.trashed:
                continue
            present.add(child.id)
            _seen(repo, joint, child, result, quiet)

    # A project walked again after it was pointed at another folder: what
    # the new folder does not hold is gone, as sync_joint would find joint
    # by joint. A project's first walk has nothing on record to remove.
    for joint in repo.list_joints(project.id):
        for photo in repo.photos_for(joint.id):
            if photo.drive_file_id and photo.drive_file_id not in present:
                _remove(repo, project.id, photo, result)

    return result


def _incremental(repo, drive, project, token) -> ReconcileResult:
    """Apply the change stream. Cost tracks changes, not joints."""
    result = ReconcileResult(full_sync=False)

    # The stream is drive-wide: it carries everything shared with the service
    # account, including other projects. Filtering by known parents here is
    # cheaper than asking Drive to scope it, and correct as long as a photo's
    # folder is a joint folder we know about — which the listing below makes
    # sure of, linking any folder not linked yet.
    root = drive.list_children(project.drive_folder_id)
    _note_loose_photos(repo, project, root)
    folders = _joint_folders(project, root)
    joints = _ProjectJoints(repo, drive, project, result, folders)
    for entry in folders:
        joints.for_folder(entry)
    joints.note_missing()
    joints.walk_pending()

    page = drive.list_changes(token)
    result._token = page.next_token  # type: ignore[attr-defined]

    # Folders first: a photo moved into a joint folder made in the same
    # window must find its joint, whichever order the stream lists them in.
    changes = sorted(page.changes, key=lambda c: not (c.file is not None and c.file.is_folder))

    for change in changes:
        f: DriveFile | None = change.file

        # Trashed is gone, the same as deleted: the trash is not listed, so
        # nobody looking at the folder sees the photo.
        if change.removed or (f is not None and f.trashed):
            _gone(repo, project.id, change.file_id, joints.ids, result)
            continue

        if f is None:
            continue

        # A joint folder appearing under the project, or renamed there.
        if f.is_folder and project.drive_folder_id in f.parents:
            if not _not_a_joint(project, f):
                joints.for_folder(f)
            continue

        if not f.is_image:
            continue

        joint = next((joints.by_folder[p] for p in f.parents if p in joints.by_folder), None)
        if joint is None:
            # Another project's photo, or one of ours moved out of every joint
            # folder: into a folder we skip, or out of the project. Either way
            # no joint of this project holds it now.
            _gone(repo, project.id, f.id, joints.ids, result)
            continue

        _seen(repo, joint, f, result)

    joints.walk_pending()  # folders the stream linked
    return result


def _joint_folders(project, root: list) -> list:
    return [e for e in root if e.is_folder and not _not_a_joint(project, e)]


def _note_loose_photos(repo, project, root: list) -> None:
    """Photos in the project's own folder, outside every joint folder.

    No joint holds them, so nothing reads them; the dashboard names them so
    someone moves each into its joint's folder. From the listing every pass
    makes anyway: no extra request.
    """
    names = sorted(f.name for f in root if f.is_image and not f.trashed)
    repo.set_project_loose_photos(project.id, names)


class _ProjectJoints:
    """The project's joints by name and by Drive folder, as a pass changes them.

    A joint is named after its folder, but the folder's id is what stays put:
    a folder Drive knows by the id of a joint, under another name, has been
    renamed, and the joint follows it. A folder linked to a joint for the first
    time is walked once, because the change stream says nothing about what was
    already inside it: a folder moved in whole, or one that photos were moved
    into before the joint knew its folder. Those walks wait for
    :meth:`walk_pending`, which lists all of them together.

    ``folders`` are the joint folders the project's folder holds now.
    """

    def __init__(self, repo, drive, project, result: ReconcileResult, folders: tuple | list = ()):
        self.repo, self.drive, self.project, self.result = repo, drive, project, result
        self.folders = list(folders)
        self.present = {f.id for f in self.folders}
        # Joints taken out of the project too: a folder of theirs coming
        # back brings them back. By name, the one still in the project wins:
        # a joint taken out has freed its number.
        listed = repo.list_joints(project.id, include_removed=True)
        self.by_name = {j.short_number: j for j in sorted(listed, key=lambda j: not j.removed)}
        self.by_folder = {j.drive_folder_id: j for j in listed if j.drive_folder_id}
        self.ids = {j.id for j in listed}
        self.pending: dict = {}  # folder id -> the joint to walk it for

    def for_folder(self, folder: DriveFile, walk: bool = True, create: bool = True):
        """The joint this folder belongs to: linked, renamed or made as needed.
        None for a folder that is not one: another folder with a joint's
        number, or the folder of a joint taken out whose number is used."""
        joint = self.by_folder.get(folder.id)
        if joint is not None:
            joint = self._back(joint, folder, walk)
            if joint is None:
                return None
            if joint.short_number != folder.name:
                return self._renamed(joint, folder)
            if joint.drive_folder_name != folder.name:
                # A held rename, undone in Drive: nothing is waiting any more.
                return self._remember(joint, folder)
            return joint
        joint = self.by_name.get(folder.name)
        if joint is not None and joint.removed:
            # Its number is free: only its own folder brings it back.
            joint = None
        if joint is None:
            if not create:
                return None
            joint = self.repo.get_or_create_joint(self.project.id, folder.name)
            self.ids.add(joint.id)
            self.result.joints_discovered += 1
        elif joint.drive_folder_id in self.present:
            # Two folders, one number: the joint keeps the one it has, and
            # note_twins says so.
            return None
        else:
            joint = self._back(joint, folder, walk=False)  # linking walks it
            if joint is None:
                return None
        return self._link(joint, folder, walk)

    def walk_pending(self) -> None:
        """Look inside every folder linked, or back, in this pass: one
        listing for all of them, fifty folders to a request."""
        pending, self.pending = self.pending, {}
        if not pending:
            return
        children = self.drive.list_children_of(list(pending))
        for folder_id, joint in pending.items():
            for child in children.get(folder_id, []):
                if child.is_image and not child.trashed:
                    _seen(self.repo, joint, child, self.result)

    def note_missing(self) -> None:
        """Joints whose folder the project folder no longer holds as a joint
        folder: deleted, trashed, moved away, or renamed to be skipped. They
        keep everything, and are flagged once. And each joint's count of
        other folders with its number."""
        self._note_twins()
        for joint in list(self.by_name.values()):
            if (
                not joint.drive_folder_id
                or joint.drive_folder_id in self.present
                or joint.removed
                or joint.folder_missing
            ):
                continue
            with self.repo.transaction():
                self.repo.set_joint_folder_missing(joint.id, True)
                self.repo.add_audit(
                    event="joint.folder_gone",
                    actor="system",
                    project_id=self.project.id,
                    joint_id=joint.id,
                    detail={"folder": joint.drive_folder_name or joint.short_number},
                )
            self._keep(replace(joint, folder_missing=True))

    def _note_twins(self) -> None:
        names: dict = {}
        for f in self.folders:
            names.setdefault(f.name, []).append(f.id)
        for joint in list(self.by_name.values()):
            if joint.removed:
                continue
            others = [i for i in names.get(joint.short_number, []) if i != joint.drive_folder_id]
            # A joint with no folder yet takes one of them: the rest are others.
            twins = max(len(others) - (0 if joint.drive_folder_id in self.present else 1), 0)
            if twins != joint.folder_twins:
                self.repo.set_joint_folder_twins(joint.id, twins)
                self._keep(replace(joint, folder_twins=twins))

    def _back(self, joint, folder: DriveFile, walk: bool):
        """The joint's folder is in the project again: the flag goes, and a
        joint taken out of the project comes back with its history. The
        folder is walked, since what was in it may have gone with it.

        None when the joint was taken out and its number is another joint's
        now: it stays out, and its folder is another folder of that number.
        """
        if not (joint.folder_missing or joint.removed):
            return joint
        if joint.removed:
            holder = self.by_name.get(joint.short_number)
            if holder is not None and holder.id != joint.id and not holder.removed:
                return None
        with self.repo.transaction():
            self.repo.set_joint_folder_missing(joint.id, False)
            if joint.removed:
                self.repo.set_joint_removed(joint.id, False)
            self.repo.add_audit(
                event="joint.folder_back",
                actor="system",
                project_id=self.project.id,
                joint_id=joint.id,
                detail={"folder": folder.name, "was_removed": joint.removed},
            )
        joint = replace(joint, folder_missing=False, removed=False)
        self._keep(joint)
        if walk:
            self.pending[folder.id] = joint
        return joint

    def _link(self, joint, folder: DriveFile, walk: bool):
        held = self.by_folder.get(joint.drive_folder_id)
        if held is not None and held.id == joint.id:
            del self.by_folder[joint.drive_folder_id]
        self.repo.set_joint_folder(joint.id, folder.id, folder.name)
        joint = replace(joint, drive_folder_id=folder.id, drive_folder_name=folder.name)
        self._keep(joint)
        if walk:
            self.pending[folder.id] = joint
        return joint

    def _keep(self, joint) -> None:
        self.by_name[joint.short_number] = joint
        if joint.drive_folder_id:
            self.by_folder[joint.drive_folder_id] = joint

    def _remember(self, joint, folder: DriveFile):
        self.repo.set_joint_folder(joint.id, folder.id, folder.name)
        joint = replace(joint, drive_folder_name=folder.name)
        self._keep(joint)
        return joint

    def _renamed(self, joint, folder: DriveFile):
        """The joint's number changed. What came from the photos stays with
        it; what came from the number follows the new one: the serial, which
        the config file gives by number, and the sheets, which print it."""
        taken = self.by_name.get(folder.name)
        if taken is not None and taken.id != joint.id and not taken.removed:
            # Two joints, one number: merging them is a person's decision.
            return self._held(joint, folder, "taken")
        if JointRecord(self.repo, joint).locked:
            # Merit has it under the old number and serial, and nothing here
            # changes what was sent: a person decides.
            return self._held(joint, folder, "in_merit")

        old = joint.short_number
        serial = serial_for(self.repo, self.project.id, folder.name)
        with self.repo.transaction():
            self.repo.rename_joint(joint.id, folder.name)
            self.repo.set_joint_folder(joint.id, folder.id, folder.name)
            if serial != joint.serial_number:
                self.repo.set_joint_serial(joint.id, serial)
            self.repo.add_audit(
                event="joint.renamed",
                actor="system",
                project_id=self.project.id,
                joint_id=joint.id,
                detail={
                    "from": old,
                    "to": folder.name,
                    "serial_from": joint.serial_number,
                    "serial_to": serial,
                },
            )
        _rename_sheet_files(self.repo, self.drive, joint.id, folder.name)
        del self.by_name[old]
        joint = replace(
            joint, short_number=folder.name, drive_folder_name=folder.name, serial_number=serial
        )
        self._keep(joint)
        self.result.joints_renamed += 1
        return joint

    def _held(self, joint, folder: DriveFile, reason: str):
        """Keep the joint as it is, remember the folder's new name, and say
        so once: the joint waits for a person until the names agree again."""
        if joint.drive_folder_name != folder.name:
            with self.repo.transaction():
                self.repo.set_joint_folder(joint.id, folder.id, folder.name)
                self.repo.add_audit(
                    event="joint.rename_held",
                    actor="system",
                    project_id=self.project.id,
                    joint_id=joint.id,
                    detail={"from": joint.short_number, "to": folder.name, "reason": reason},
                )
        joint = replace(joint, drive_folder_name=folder.name)
        self._keep(joint)
        return joint


def serial_for(repo, project_id: str, short_number: str) -> str | None:
    """The serial the project's config file gives this joint number, if any.

    Matched as the config check matches it (``same_joint``). None when the
    file has no entry, or no file is read: a serial kept from the old number
    would belong to another joint, and Merit matches joints on it.
    """
    config = repo.get_project_config(project_id)
    serials = (config.serials if config else None) or {}
    if short_number in serials:
        return serials[short_number]
    found = [s for written, s in serials.items() if same_joint(written, short_number)]
    return found[0] if len(found) == 1 else None


def _rename_sheet_files(repo, drive, joint_id: str, short_number: str) -> None:
    """Give the joint's filed sheets their new number's names, in place.

    Rebuilding then writes into the same files (upload replaces by name), so
    nothing is left behind under the old number and links to the files keep
    working. The content says the old number until then, and the sheets show
    as out of date. A file that cannot be renamed is left as it is; the
    rebuild files a new one beside it.
    """
    current: dict = {}
    for sheet in repo.sheets_for(joint_id):
        current[sheet.type] = sheet  # oldest first: the last one stands
    for sheet in current.values():
        if not sheet.drive_file_id:
            continue
        try:
            drive.rename_file(sheet.drive_file_id, f"{sheet.type}_{short_number}.xlsx")
        except Exception:
            logger.exception("could not rename sheet file %s", sheet.drive_file_id)


def _gone(repo, project_id: str, file_id: str, joint_ids: set, result: ReconcileResult) -> None:
    """A file no joint of this project holds any more.

    Only this project's photos: the stream carries every project's changes,
    and another project's photo is that project's pass to record.
    """
    existing = repo.get_photo_by_drive_id(file_id)
    if existing is None or existing.removed or existing.joint_id not in joint_ids:
        return
    _remove(repo, project_id, existing, result)


def _remove(repo, project_id: str, photo, result: ReconcileResult) -> None:
    """The photo is not in its joint's folder any more. It is kept, with
    what was read from it, and its joint's trail says so in the same
    transaction (ADR-0008)."""
    with repo.transaction():
        repo.set_photo_drive_state(photo.id, removed=True)
        repo.add_audit(
            event="photo.removed",
            actor="system",
            project_id=project_id,
            joint_id=photo.joint_id,
            detail={"photo_id": photo.id, "photo_type": photo.type, "filename": photo.filename},
        )
    result.photos_removed += 1


def _arrived(repo, joint, photo_id: str, filename: str, ptype=None) -> None:
    """The joint's trail entry for a photo now in its folder: new, or back
    out of the trash. Written inside the caller's transaction."""
    repo.add_audit(
        event="photo.arrived",
        actor="system",
        project_id=joint.project_id,
        joint_id=joint.id,
        detail={"photo_id": photo_id, "photo_type": ptype, "filename": filename},
    )


def is_joint_folder(folder: DriveFile, output_folder_id: str | None) -> bool:
    """Whether a folder in a project's folder is a joint's.

    The output folder is matched by id, not name: this system created it,
    its id is stored, and an operator may rename it. Before this check the
    spreadsheets folder was discovered as a joint called "spreadsheets".
    Anything else is skipped by the underscore convention.
    """
    return (
        folder.is_folder
        and folder.id != output_folder_id
        and not folder.name.startswith(("_", "."))
    )


def _not_a_joint(project, folder: DriveFile) -> bool:
    return not is_joint_folder(folder, project.output_drive_folder_id)


def _seen(repo, joint, f: DriveFile, result: ReconcileResult, quiet: bool = False) -> None:
    """Record one Drive file on the joint whose folder holds it, and decide
    whether it needs reading. ``quiet``: a new photo is not written on the
    joint's trail (a project's first walk).

    The three cases this distinguishes are the reason photos are keyed on
    Drive's file id (ADR-0007):

      * unknown id            → a new photo
      * known id, new version → the same photo with different content, so
                                whatever was extracted from it is now stale
      * known id, same version → nothing happened, including when the file has
                                been renamed

    A known photo found in another joint's folder moves to that joint, and
    one found again after it was removed comes back; either way the content
    check still follows.
    """
    existing = repo.get_photo_by_drive_id(f.id)

    if existing is None:
        with repo.transaction():
            photo = repo.add_photo(joint.id, filename=f.name, drive_file_id=f.id)
            repo.set_photo_drive_state(photo.id, drive_version=f.version, filename=f.name)
            if not quiet:
                _arrived(repo, joint, photo.id, f.name)
        result.photos_discovered += 1
        result.surfaced.append(photo.id)
        return

    if existing.joint_id != joint.id or existing.removed:
        _place(repo, existing, joint, f, result)

    known_version = existing.drive_version  # read with the photo, no second query
    if f.version is not None and known_version != f.version:
        # Each replacement on the joint's own trail, whichever pass found it:
        # from here on its findings describe a photo that is not there.
        with repo.transaction():
            repo.set_photo_drive_state(existing.id, drive_version=f.version, filename=f.name)
            repo.add_audit(
                event="photo.replaced",
                actor="system",
                project_id=joint.project_id,
                joint_id=joint.id,
                detail={
                    "photo_id": existing.id,
                    "photo_type": existing.type,
                    "filename": f.name,
                    "drive_version": f.version,
                },
            )
        result.photos_replaced += 1
        result.surfaced.append(existing.id)
        return

    # Same content. A rename lands here — the name is updated, nothing else
    # happens, and no re-extraction is triggered.
    if f.name != existing.filename:
        repo.set_photo_drive_state(existing.id, filename=f.name)


def _place(repo, existing, joint, f: DriveFile, result: ReconcileResult) -> None:
    """Put a known photo on the joint whose folder holds it now.

    Its findings go with it: they describe the photo, not the folder. The
    joint it left loses that reading and the joint it joined gains one, and
    each one's sheets go stale or become buildable by the usual rules, with
    nothing here deciding that. A move is written on both joints' trails,
    since both joints' findings changed.
    """
    if existing.joint_id == joint.id:
        with repo.transaction():
            repo.place_photo(existing.id, joint.id)
            _arrived(repo, joint, existing.id, f.name, existing.type)
        result.photos_restored += 1
        return

    old = repo.get_joint(existing.joint_id)
    detail = {
        "photo_id": existing.id,
        "photo_type": existing.type,
        "filename": f.name,
        "from_joint": old.short_number if old else None,
        "to_joint": joint.short_number,
    }
    with repo.transaction():
        repo.place_photo(existing.id, joint.id)
        for on in (old, joint):
            if on is not None:
                repo.add_audit(
                    event="photo.moved",
                    actor="system",
                    project_id=on.project_id,
                    joint_id=on.id,
                    detail=detail,
                )
    result.photos_moved += 1


# ---------------------------------------------------------------------------
# One joint, on demand
# ---------------------------------------------------------------------------


@dataclass
class JointSync:
    """What looking at one joint's Drive folder found."""

    found_folder: bool = True
    # New to this joint's folder: never seen, moved in from another joint's
    # folder, or back out of the trash.
    photos_discovered: int = 0
    photos_replaced: int = 0
    photos_removed: int = 0
    unread: int = 0
    # The folder was renamed in Drive and the joint now goes by this name;
    # the page asked for is under the old one.
    renamed_to: str | None = None
    # The project's check was running, so this one did not: they would race
    # on the same photos.
    busy: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.photos_discovered or self.photos_replaced or self.photos_removed)


def sync_joint(repo: Repository, drive: Drive, project, joint) -> JointSync:
    """Bring one joint's photos up to date with its Drive folder, now.

    The periodic pass keeps every joint in step eventually; this is for the
    joint someone is looking at, so what they see is what is in Drive at that
    moment rather than at the last pass. Two requests: find the folder, list
    it. The same rules as the pass decide new, replaced and removed — a
    renamed photo is still not new — so the next pass, seeing the same
    changes in Drive's change stream, finds nothing left to do.

    It records what Drive holds; it reads nothing. Reading costs money and
    is asked for separately.
    """
    result = JointSync()
    pass_result = ReconcileResult()
    folder, current = _joint_folder(repo, drive, project, joint, pass_result)
    if folder is None:
        result.found_folder = False
        return result
    if current.id != joint.id or current.short_number != joint.short_number:
        result.renamed_to = current.short_number
    joint = current

    present = set()
    for f in drive.list_children(folder):
        if not f.is_image or f.trashed:
            continue
        present.add(f.id)
        _seen(repo, joint, f, pass_result)
    for photo in repo.photos_for(joint.id):
        if photo.drive_file_id and photo.drive_file_id not in present:
            _remove(repo, project.id, photo, pass_result)

    result.photos_discovered = (
        pass_result.photos_discovered + pass_result.photos_moved + pass_result.photos_restored
    )
    result.photos_replaced = pass_result.photos_replaced
    result.photos_removed = pass_result.photos_removed
    joint_photos = {p.id for p in repo.photos_for(joint.id)}
    result.unread = sum(1 for pid in repo.pending_extraction(project.id) if pid in joint_photos)
    return result


def _joint_folder(repo, drive, project, joint, pass_result: ReconcileResult):
    """``(folder id, joint)``: the joint's folder now, and the joint, renamed
    if the folder was. One request either way: by id when the joint knows
    its folder, by name when it does not yet, and then it does."""
    if joint.drive_folder_id:
        found = drive.get_folder(joint.drive_folder_id)
        if (
            found is not None
            and not found.trashed
            and project.drive_folder_id in found.parents
            and not _not_a_joint(project, found)
        ):
            joints = _ProjectJoints(repo, drive, project, pass_result)
            return found.id, joints.for_folder(found, walk=False) or joint
    folder_id = drive.find_folder(project.drive_folder_id, joint.short_number)
    if folder_id is not None and folder_id != joint.drive_folder_id:
        repo.set_joint_folder(joint.id, folder_id)
    return folder_id, joint


# ---------------------------------------------------------------------------
# What the pass records, in words
# ---------------------------------------------------------------------------

# Changes Drive made to a joint, as the pass records them. Put into words
# here, once, for the bell, the joint's History and Reports alike.
DRIVE_EVENTS = (
    "photo.arrived",
    "photo.removed",
    "joint.synced_from_drive",
    "photo.replaced",
    "photo.moved",
    "joint.renamed",
    "joint.rename_held",
    "joint.folder_gone",
    "joint.folder_back",
)


# One entry per photo that arrives or goes; said together when they came
# together. Older trails have one joint.synced_from_drive entry per check.
PHOTO_EVENTS = ("photo.arrived", "photo.removed")
# What each counts as, said together.
PHOTO_COUNTS = {"photo.arrived": "photos_discovered", "photo.removed": "photos_removed"}
_TOGETHER = timedelta(minutes=2)


def grouped(entries: list) -> list:
    """Photos that arrived on or went from a joint together, as one entry.

    A folder of four new photos has four entries, each written with its
    photo, and is still said once: "4 new photos". A run is the entries of
    these kinds on one joint, each within two minutes of the last, with
    nothing else on that joint between them; ``entries`` may come in either
    order. The run is one ``joint.synced_from_drive`` entry: its newest
    member's time and number, the counts, and every member's number
    (``ids``).
    """
    out: list = []
    runs: dict = {}  # joint_id -> (its run in out, the time of its last member)
    for e in entries:
        joint_id = e.get("joint_id")
        if e["event"] not in PHOTO_EVENTS:
            runs.pop(joint_id, None)
            out.append(e)
            continue
        key = PHOTO_COUNTS[e["event"]]
        run, last = runs.get(joint_id, (None, None))
        if run is None or abs(e["occurred_at"] - last) > _TOGETHER:
            run = {
                **e,
                "event": "joint.synced_from_drive",
                "detail": {
                    "photos_discovered": 0,
                    "photos_removed": 0,
                    "replacements_listed": True,
                },
                "ids": [],
            }
            out.append(run)
        run["detail"][key] += 1
        run["ids"].append(e["id"])
        if e["id"] > run["id"]:
            run.update(id=e["id"], occurred_at=e["occurred_at"])
        runs[joint_id] = (run, e["occurred_at"])
    return out


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def drive_sentence(event: str, d: dict) -> str:
    """One Drive change as a sentence, the same on whichever joint it is
    shown: a move names both joints."""
    ptype = d.get("photo_type") or "A"
    if event == "photo.moved":
        return (
            f"{ptype} photo moved from {d.get('from_joint') or '?'} to {d.get('to_joint') or '?'}"
        )
    if event == "photo.replaced":
        return f"{ptype} photo replaced in Drive"
    if event == "joint.renamed":
        return f"folder renamed from {d.get('from')} to {d.get('to')}" + serial_change(d)
    if event == "joint.rename_held":
        why = HELD_BECAUSE.get(d.get("reason") or "", "a person decides")
        return f"folder renamed to {d.get('to')}, waiting ({why})"
    if event == "joint.folder_gone":
        return "folder gone from Drive"
    if event == "joint.folder_back":
        return "folder back in Drive" + (" · back in the project" if d.get("was_removed") else "")
    if event == "photo.arrived":
        return "1 new photo"
    if event == "photo.removed":
        return "1 photo removed"
    # joint.synced_from_drive. Replacements recorded one by one (photo.replaced)
    # are not counted again; older entries counted them here.
    replaced = 0 if d.get("replacements_listed") else d.get("photos_replaced") or 0
    arrived, removed = d.get("photos_discovered") or 0, d.get("photos_removed") or 0
    parts = [
        _plural(arrived, "new photo") if arrived else "",
        _plural(replaced, "replaced photo") if replaced else "",
        f"{_plural(removed, 'photo')} removed" if removed else "",
    ]
    return " and ".join(p for p in parts if p) or ""


def check_joint_drive(
    repo: Repository, drive, project_id: str, short_number: str, operator_id: str
):
    """Look at the joint's Drive folder now and record what changed.

    Anyone who can see the joint may cause this: it reads Drive and records
    what is there, which is what the periodic pass would do anyway, and costs
    nothing. Reading new photos costs money and is :func:`read_new_photos`.
    """
    project, _ = checked_access(repo, project_id, operator_id, "viewer")
    joint = repo.find_joint(project_id, short_number)
    if joint is None:
        raise JointNotFound(short_number)
    # One check of the project's Drive at a time, this one included.
    with repo.drive_check_lock(project_id) as ours:
        if not ours:
            return JointSync(busy=True)
        return sync_joint(repo, drive, project, joint)
