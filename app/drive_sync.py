"""Bringing the database into agreement with Drive.

Drive is authoritative for what files exist; the database is authoritative for
what has been done with them (ADR-0008). This pass exists to keep the first
kind of fact current, and it is the only place that reads Drive to discover
things rather than to fetch something specific.

Two modes, and the difference is the whole point of ADR-0007:

  * **First sync** walks the project — one call for the joint folders, one per
    joint folder for its photos. O(joints), paid once, and only once.

  * **Every pass after that** reads the change stream, whose cost tracks how
    many files changed rather than how many exist. A project with two thousand
    joints and one new photo costs one call, not two thousand.

The pass deliberately does not extract anything or generate anything. It
records what is there and reports what that implies; deciding to act on it is
the scheduler's job. Keeping discovery separate from work means a reconcile can
run often and cheaply without committing to spend.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .access import checked_access
from .drive import Drive, DriveFile
from .inspection.joint import JointNotFound
from .repository import Repository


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

    full_sync: bool = False
    error: str | None = None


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
) -> ReconcileResult:
    project = repo.get_project(project_id)
    if project is None:
        return ReconcileResult(error=f"No project {project_id!r}.")

    token = repo.get_project_sync(project_id)

    try:
        _check_project_folder(drive, project)
        if token:
            result = _incremental(repo, drive, project, token)
        else:
            result = _first_sync(repo, drive, project)
    except Exception as e:
        # A project whose folder was never shared with the service account
        # fails here, and reporting it is the point: it stays invisible to
        # automation while remaining visible to an operator with their own
        # access, which is a confusing state to leave unexplained (ADR-0006).
        repo.set_project_sync(project_id, token, error=str(e))
        return ReconcileResult(error=str(e))

    repo.set_project_sync(project_id, result_token(result, drive), error=None)
    repo.add_audit(
        event="project.reconciled",
        actor="system",
        project_id=project_id,
        detail={
            "full_sync": result.full_sync,
            "joints_discovered": result.joints_discovered,
            "photos_discovered": result.photos_discovered,
            "photos_replaced": result.photos_replaced,
            "photos_removed": result.photos_removed,
            "photos_moved": result.photos_moved,
            "photos_restored": result.photos_restored,
            "surfaced": len(result.surfaced),
        },
    )
    return result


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


def _first_sync(repo, drive, project) -> ReconcileResult:
    """Walk the project once, and take a change token for next time.

    The token is taken *before* the walk. Taking it afterwards would silently
    drop anything that changed while the walk was running — the window is
    small, but a photo lost that way stays lost until something else touches
    it, which is exactly the kind of gap nobody notices.
    """
    result = ReconcileResult(full_sync=True)
    result._token = drive.get_start_token()  # type: ignore[attr-defined]

    present = set()
    for entry in drive.list_children(project.drive_folder_id):
        if not entry.is_folder or _not_a_joint(project, entry):
            continue

        joint = repo.get_or_create_joint(project.id, entry.name)
        result.joints_discovered += 1

        for child in drive.list_children(entry.id):
            if not child.is_image or child.trashed:
                continue
            present.add(child.id)
            _seen(repo, joint.id, child, result)

    # A project walked again after it was pointed at another folder: what
    # the new folder does not hold is gone, as sync_joint would find joint
    # by joint. A project's first walk has nothing on record to remove.
    for joint in repo.list_joints(project.id):
        for photo in repo.photos_for(joint.id):
            if photo.drive_file_id and photo.drive_file_id not in present:
                repo.set_photo_drive_state(photo.id, removed=True)
                result.photos_removed += 1

    return result


def _incremental(repo, drive, project, token) -> ReconcileResult:
    """Apply the change stream. Cost tracks changes, not joints."""
    result = ReconcileResult(full_sync=False)

    # The stream is drive-wide: it carries everything shared with the service
    # account, including other projects. Filtering by known parents here is
    # cheaper than asking Drive to scope it, and correct as long as a photo's
    # folder is a joint folder we already know about.
    known_joints = {j.short_number: j for j in repo.list_joints(project.id)}
    ours = {j.id for j in known_joints.values()}

    folder_to_joint = {}
    for entry in drive.list_children(project.drive_folder_id):
        if entry.is_folder and entry.name in known_joints:
            folder_to_joint[entry.id] = known_joints[entry.name]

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
            _gone(repo, change.file_id, ours, result)
            continue

        if f is None:
            continue

        # A new joint folder appearing under the project.
        if f.is_folder and project.drive_folder_id in f.parents:
            if not _not_a_joint(project, f):
                joint = repo.get_or_create_joint(project.id, f.name)
                folder_to_joint[f.id] = joint
                result.joints_discovered += 1
            continue

        if not f.is_image:
            continue

        joint = next((folder_to_joint[p] for p in f.parents if p in folder_to_joint), None)
        if joint is None:
            # Another project's photo, or one of ours moved out of every joint
            # folder: into a folder we skip, or out of the project. Either way
            # no joint of this project holds it now.
            _gone(repo, f.id, ours, result)
            continue

        _seen(repo, joint.id, f, result)

    return result


def _gone(repo, file_id: str, joint_ids: set, result: ReconcileResult) -> None:
    """A file no joint of this project holds any more.

    Only this project's photos: the stream carries every project's changes,
    and another project's photo is that project's pass to record.
    """
    existing = repo.get_photo_by_drive_id(file_id)
    if existing is None or existing.removed or existing.joint_id not in joint_ids:
        return
    repo.set_photo_drive_state(existing.id, removed=True)
    result.photos_removed += 1


def _not_a_joint(project, folder: DriveFile) -> bool:
    """Folders in the project root that hold something other than photos.

    The output folder is matched by id, not name: this system created it,
    its id is stored, and an operator may rename it. Before this check the
    spreadsheets folder was discovered as a joint called "spreadsheets".
    Anything else is skipped by the underscore convention.
    """
    return folder.id == project.output_drive_folder_id or folder.name.startswith(("_", "."))


def _seen(repo, joint_id: str, f: DriveFile, result: ReconcileResult) -> None:
    """Record one Drive file, and decide whether it needs reading.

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
        photo = repo.add_photo(joint_id, filename=f.name, drive_file_id=f.id)
        repo.set_photo_drive_state(photo.id, drive_version=f.version, filename=f.name)
        result.photos_discovered += 1
        result.surfaced.append(photo.id)
        return

    if existing.joint_id != joint_id or existing.removed:
        _place(repo, existing, joint_id, f, result)

    known_version = repo.get_photo_drive_version(existing.id)
    if f.version is not None and known_version != f.version:
        joint = repo.get_joint(joint_id)
        # Each replacement on the joint's own trail, whichever pass found it:
        # from here on its findings describe a photo that is not there.
        with repo.transaction():
            repo.set_photo_drive_state(existing.id, drive_version=f.version, filename=f.name)
            repo.add_audit(
                event="photo.replaced",
                actor="system",
                project_id=joint.project_id if joint else None,
                joint_id=joint_id,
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


def _place(repo, existing, joint_id: str, f: DriveFile, result: ReconcileResult) -> None:
    """Put a known photo on the joint whose folder holds it now.

    Its findings go with it: they describe the photo, not the folder. The
    joint it left loses that reading and the joint it joined gains one, and
    each one's sheets go stale or become buildable by the usual rules, with
    nothing here deciding that. A move is written on both joints' trails,
    since both joints' findings changed.
    """
    if existing.joint_id == joint_id:
        repo.place_photo(existing.id, joint_id)
        result.photos_restored += 1
        return

    old = repo.get_joint(existing.joint_id)
    new = repo.get_joint(joint_id)
    detail = {
        "photo_id": existing.id,
        "photo_type": existing.type,
        "filename": f.name,
        "from_joint": old.short_number if old else None,
        "to_joint": new.short_number if new else None,
    }
    with repo.transaction():
        repo.place_photo(existing.id, joint_id)
        for joint in (old, new):
            if joint is not None:
                repo.add_audit(
                    event="photo.moved",
                    actor="system",
                    project_id=joint.project_id,
                    joint_id=joint.id,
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
    folder = drive.find_folder(project.drive_folder_id, joint.short_number)
    if folder is None:
        result.found_folder = False
        return result

    pass_result = ReconcileResult()
    present = set()
    for f in drive.list_children(folder):
        if not f.is_image or f.trashed:
            continue
        present.add(f.id)
        _seen(repo, joint.id, f, pass_result)
    for photo in repo.photos_for(joint.id):
        if photo.drive_file_id and photo.drive_file_id not in present:
            repo.set_photo_drive_state(photo.id, removed=True)
            pass_result.photos_removed += 1

    result.photos_discovered = (
        pass_result.photos_discovered + pass_result.photos_moved + pass_result.photos_restored
    )
    result.photos_replaced = pass_result.photos_replaced
    result.photos_removed = pass_result.photos_removed
    # Each move has its own photo.moved entry, so a move alone adds none here.
    arrived = pass_result.photos_discovered + pass_result.photos_restored
    if arrived or result.photos_replaced or result.photos_removed:
        repo.add_audit(
            event="joint.synced_from_drive",
            actor="system",
            project_id=project.id,
            joint_id=joint.id,
            detail={
                "photos_discovered": arrived,
                "photos_replaced": result.photos_replaced,
                "photos_removed": result.photos_removed,
                # Each replacement has its own photo.replaced entry.
                "replacements_listed": True,
            },
        )
    joint_photos = {p.id for p in repo.photos_for(joint.id)}
    result.unread = sum(1 for pid in repo.pending_extraction(project.id) if pid in joint_photos)
    return result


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
    return sync_joint(repo, drive, project, joint)
