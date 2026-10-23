"""Projects: creating them, their settings, their members, and the config file.

A project is one rig's inspection: a Drive folder of joint folders, a riser
model, an autonomy setting, a Merit site, and the joint dictionary that maps
each short number to its serial. Project admins change settings and members;
only system admins create projects (ADR-0014). Every change is audited.
"""

from __future__ import annotations

import io
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from lib.riser_model import UnknownRiserModel, get_riser_model

from .access import ROLES, NotPermitted, checked_access, require_role
from .drive_sync import is_joint_folder
from .inspection.joint import JOINT_STATUSES, needs_attention, same_joint
from .inspection.review import review_queue
from .inspection.sheets import SHEETS_SUBFOLDER
from .repository import ProjectConfig, Repository

AUTONOMY = ("assisted", "autonomous")


# ---------------------------------------------------------------------------
# Creating a project (system admins)
# ---------------------------------------------------------------------------

_FOLDER_URL = re.compile(r"/folders/([A-Za-z0-9_-]+)")
_FOLDER_ID = re.compile(r"^[A-Za-z0-9_-]{6,}$")


def folder_id_from(text: str) -> str:
    """A Drive folder id from what a person pastes: the folder's link, or the id."""
    text = (text or "").strip()
    match = _FOLDER_URL.search(text)
    folder_id = match.group(1) if match else text.split("?")[0]
    if not _FOLDER_ID.match(folder_id):
        raise ValueError("Paste the Drive folder's link, or its id.")
    return folder_id


def joint_folders(drive, folder_id: str) -> list:
    """The joint folders the system can see in a project folder, by name.

    Drive answers "nothing here" both for an empty folder and for one this
    server's Drive identity cannot see, so nothing visible is refused rather
    than accepted as a project with no joints.
    """
    try:
        children = drive.list_children(folder_id)
    except Exception as e:
        raise ValueError(f"Drive could not open that folder: {e}") from e
    if not children:
        raise ValueError(
            "Nothing is visible in that folder. Either it is empty, or it is "
            "not shared with this server's Drive account."
        )
    return sorted(c.name for c in children if c.is_folder and not c.name.startswith(("_", ".")))


def create_project(
    repo: Repository,
    drive,
    operator_id: str,
    name: str,
    riser_model: str,
    folder: str,
    autonomy: str = "assisted",
):
    """A new project, with its creator as its first project admin."""
    if not repo.is_system_admin(operator_id):
        raise NotPermitted("Only a system admin can create projects.")
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the project a name.")
    folder_id = folder_id_from(folder)
    if repo.project_for_folder(folder_id) is not None:
        raise ValueError("That Drive folder already belongs to a project.")
    joint_folders(drive, folder_id)
    project = record_project(repo, name, riser_model, folder_id, autonomy, operator_id, via="web")
    # Serials and Merit site from the config file at once, if it is there. A
    # problem with the file shows in Settings; it does not undo the project.
    sync_config(repo, drive, project, force=True)
    return project


def record_project(
    repo: Repository,
    name: str,
    riser_model: str,
    folder_id: str,
    autonomy: str,
    operator_id: str | None,
    via: str,
):
    """Write a new project. ``operator_id`` None: created from the command line."""
    try:
        model = get_riser_model(riser_model).name
    except UnknownRiserModel as e:
        raise ValueError(str(e)) from e
    if autonomy not in AUTONOMY:
        raise ValueError("Autonomy is assisted or autonomous.")
    with repo.transaction():
        project = repo.create_project(name, model, autonomy=autonomy, drive_folder_id=folder_id)
        repo.add_audit(
            event="project.created",
            actor="operator" if operator_id else "system",
            project_id=project.id,
            operator_id=operator_id,
            detail={
                "name": name,
                "riser_model": model,
                "autonomy": autonomy,
                "drive_folder_id": folder_id,
                "via": via,
            },
        )
        if operator_id:
            repo.add_member(project.id, operator_id, "admin")
            repo.add_audit(
                event="project.member_added",
                actor="operator",
                project_id=project.id,
                operator_id=operator_id,
                detail={"operator_id": operator_id, "role": "admin", "previous_role": None},
            )
    return project


# ---------------------------------------------------------------------------
# Pointing a project at another Drive folder (project admins)
# ---------------------------------------------------------------------------
#
# For a project that now lives in a different folder. A folder that was only
# moved or unshared keeps its id, and the fix for that is in Drive.


@dataclass
class FolderPreview:
    """What switching to a folder would do, worked out before anything changes."""

    folder_id: str
    name: str
    joints_matched: list = field(default_factory=list)  # short numbers we have
    joints_new: list = field(default_factory=list)
    # Joints we have with no folder in it: the next pass flags them
    # "folder gone", and they keep their history.
    joints_gone: list = field(default_factory=list)
    # The folder has its own spreadsheets folder, which the switch takes.
    has_sheets_folder: bool = False
    # Photos are matched by Drive file id (ADR-0007). A copy has a new id,
    # so it is a new photo: read again, one vision request each.
    photos_same: int = 0
    photos_copied: int = 0


def _new_folder(repo: Repository, drive, project, folder: str):
    """The folder a person pasted, if the project may move to it."""
    folder_id = folder_id_from(folder)
    if folder_id == project.drive_folder_id:
        raise ValueError("That is the folder the project uses now.")
    other = repo.project_for_folder(folder_id)
    if other is not None:
        raise ValueError(f"That folder already belongs to {other.name}.")
    found = drive.get_folder(folder_id)
    if found is None:
        raise ValueError(
            "The system can't see that folder on the shared drive. Check the link, move "
            "the folder to the shared drive, or share it with the service account."
        )
    if found.trashed:
        raise ValueError("That folder is in the trash.")
    return found


def preview_folder(repo: Repository, drive, project_id: str, folder: str, operator_id: str):
    """Look at the folder as the next full pass would, and change nothing.

    What a project's first walk costs in Drive: a listing of the folder,
    then one per fifty joint folders; and one read of which photos are on
    record. Asked for by a person pressing a button, never by the pass.
    """
    project, _ = checked_access(repo, project_id, operator_id, "admin")
    found = _new_folder(repo, drive, project, folder)
    known = {j.short_number for j in repo.list_joints(project_id)}
    preview = FolderPreview(found.id, found.name)
    entries = drive.list_children(found.id)
    # The spreadsheets folder the switch would take as the output folder.
    output = next((e.id for e in entries if e.is_folder and e.name == SHEETS_SUBFOLDER), None)
    preview.has_sheets_folder = output is not None
    folders = [e for e in entries if is_joint_folder(e, output)]
    names = {e.name for e in folders}
    preview.joints_matched = sorted(names & known)
    preview.joints_new = sorted(names - known)
    preview.joints_gone = sorted(known - names)
    children = drive.list_children_of([e.id for e in folders])
    photos = {c.id for kids in children.values() for c in kids if c.is_image and not c.trashed}
    preview.photos_same = len(repo.known_drive_ids(list(photos)))
    preview.photos_copied = len(photos) - preview.photos_same
    return preview


def switch_folder(repo: Repository, drive, project_id: str, folder: str, operator_id: str):
    """Point the project at the folder. The next pass walks it in full.

    The spreadsheets folder is the new folder's own if it has one, so a
    copied one is reused rather than read as a joint; otherwise it is made
    on first use. Reports and the audit copy find their folders by name.
    """
    project, _ = checked_access(repo, project_id, operator_id, "admin")
    found = _new_folder(repo, drive, project, folder)
    output = drive.find_folder(found.id, SHEETS_SUBFOLDER)
    with repo.transaction():
        repo.set_project_folder(project_id, found.id, output)
        repo.add_audit(
            event="project.drive_folder_changed",
            actor="operator",
            project_id=project_id,
            operator_id=operator_id,
            detail={
                "drive_folder_id": found.id,
                "folder_name": found.name,
                "previous": project.drive_folder_id,
            },
        )
    return found


def remove_joint(repo: Repository, project_id: str, short_number: str, operator_id: str):
    """Take a joint out of the project after its folder was removed on purpose.

    Only once its folder is gone from Drive: while it is there, the next
    check would find it again. Nothing is deleted. The joint leaves the
    dashboard, the counts, the reading queue and Merit; its history stays,
    the one record Drive cannot give back (ADR-0008), and its folder coming
    back brings it back with it. Its number is free: a new folder of that
    name is a new joint.
    """
    checked_access(repo, project_id, operator_id, "admin")
    joint = repo.find_joint(project_id, short_number)
    if joint is None:
        raise ValueError(f"No joint {short_number} in this project.")
    if not joint.folder_missing:
        raise ValueError(
            f"{short_number}'s folder is still in Drive. Delete or move the folder first; "
            "then the joint can be taken out of the project."
        )
    with repo.transaction():
        repo.set_joint_removed(joint.id, True)
        repo.add_audit(
            event="joint.removed",
            actor="operator",
            project_id=project_id,
            joint_id=joint.id,
            operator_id=operator_id,
            detail={"short_number": short_number, "serial_number": joint.serial_number},
        )
    return joint


# ---------------------------------------------------------------------------
# Settings (project admins)
# ---------------------------------------------------------------------------


def set_merit_site(repo: Repository, project_id: str, site_id: str, operator_id: str) -> None:
    project, _ = checked_access(repo, project_id, operator_id, "admin")
    site_id = (site_id or "").strip()
    if not site_id:
        raise ValueError("A Merit site id is required.")
    if site_id == project.merit_site_id:
        return
    with repo.transaction():
        repo.set_project_merit_site(project_id, site_id)
        repo.add_audit(
            event="project.merit_site_set",
            actor="operator",
            project_id=project_id,
            operator_id=operator_id,
            detail={"site_id": site_id, "previous": project.merit_site_id},
        )


def set_autonomy(repo: Repository, project_id: str, autonomy: str, operator_id: str) -> None:
    """Assisted: a person approves every joint. Autonomous: the system approves
    joints with no warnings, and sends the rest to a person (ADR-0009)."""
    project, _ = checked_access(repo, project_id, operator_id, "admin")
    if autonomy not in AUTONOMY:
        raise ValueError("Autonomy is assisted or autonomous.")
    if autonomy == project.autonomy:
        return
    with repo.transaction():
        repo.set_project_autonomy(project_id, autonomy)
        repo.add_audit(
            event="project.autonomy_set",
            actor="operator",
            project_id=project_id,
            operator_id=operator_id,
            detail={"autonomy": autonomy, "previous": project.autonomy},
        )


def complete_project(repo: Repository, project_id: str, operator_id: str) -> None:
    """The work is done: the project stays readable, and nothing runs on it."""
    project, _ = checked_access(repo, project_id, operator_id, "admin")
    if project.completed_at is not None:
        return
    with repo.transaction():
        repo.set_project_completed(project_id, datetime.now(UTC))
        repo.add_audit(
            event="project.completed",
            actor="operator",
            project_id=project_id,
            operator_id=operator_id,
            detail={},
        )


def reopen_project(repo: Repository, project_id: str, operator_id: str) -> None:
    """Back to work: the unattended pass picks the project up again."""
    project, _ = checked_access(repo, project_id, operator_id, "admin")
    if project.completed_at is None:
        return
    with repo.transaction():
        repo.set_project_completed(project_id, None)
        repo.add_audit(
            event="project.reopened",
            actor="operator",
            project_id=project_id,
            operator_id=operator_id,
            detail={"completed_at": project.completed_at.isoformat()},
        )


def project_summaries(repo: Repository, operator_id: str) -> list:
    """Every project the operator belongs to, with where its joints stand.

    For the projects page: active and completed alike, each with its counts
    by status and when anything last happened in it.
    """
    out = []
    for project, role in repo.projects_for(operator_id):
        rows = review_queue(repo, project.id, operator_id)
        counts = {status: 0 for status in JOINT_STATUSES}
        for row in rows:
            counts[row["status"]] += 1
        latest = repo.recent_audit(project.id, 1, skip=("project.reconciled",))
        out.append(
            {
                "project": project,
                "role": role,
                "joints": len(rows),
                "counts": counts,
                "attention": sum(1 for row in rows if needs_attention(row)),
                "last_activity": latest[0]["occurred_at"] if latest else None,
            }
        )
    return out


def set_timezone(repo: Repository, project_id: str, timezone: str, operator_id: str) -> None:
    """The project's own day, for daily reports: an IANA zone name."""
    project, _ = checked_access(repo, project_id, operator_id, "admin")
    timezone = (timezone or "").strip()
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"{timezone!r} is not a time zone.") from None
    if timezone == project.report_timezone:
        return
    with repo.transaction():
        repo.set_project_timezone(project_id, timezone)
        repo.add_audit(
            event="project.timezone_set",
            actor="operator",
            project_id=project_id,
            operator_id=operator_id,
            detail={"timezone": timezone, "previous": project.report_timezone},
        )


def set_serials(repo: Repository, project_id: str, serials: dict, operator_id: str) -> int:
    """Import the project's joint dictionary: short number -> serial number.

    Merit matches joints on serial, and the vision model only ever reads the
    short number, so this is what connects the two. Joints not seen yet are
    created, which lets the dictionary be loaded before any photographs.
    """
    require_role(repo, project_id, operator_id, "admin")
    clean = {}
    for short, serial in (serials or {}).items():
        short, serial = str(short).strip(), str(serial or "").strip()
        if not short or not serial:
            raise ValueError(f"Blank short or serial number: {short!r} -> {serial!r}")
        clean[short] = serial
    if not clean:
        raise ValueError("No serial numbers given.")

    with repo.transaction():
        for short, serial in clean.items():
            joint = repo.get_or_create_joint(project_id, short)
            repo.set_joint_serial(joint.id, serial)
        repo.add_audit(
            event="project.serials_imported",
            actor="operator",
            project_id=project_id,
            operator_id=operator_id,
            detail={"count": len(clean), "serials": clean},
        )
    return len(clean)


# ---------------------------------------------------------------------------
# The project config file (the desktop app's _config.xlsx)
# ---------------------------------------------------------------------------

_SETTINGS = {
    "riser model": "riser_model",
    "merit site id": "merit_site_id",
    "site id": "merit_site_id",
}
# The rest of the header: what heads the daily report.
_HEADER = {
    "project code": "project_code",
    "client": "client",
    "rig": "rig",
    "inspectors": "inspectors",
    "inspector": "inspectors",
}


@dataclass
class ConfigFile:
    """What a project config file says. Short numbers as written in it."""

    riser_model: str | None = None
    merit_site_id: str | None = None
    header: dict = field(default_factory=dict)
    serials: dict = field(default_factory=dict)


def read_config_file(content: bytes) -> ConfigFile:
    """The settings and joint dictionary in a config file, in the layout the
    desktop app used: label/value rows at the top, then a table headed
    "Short#" and "Serial Number"."""
    import openpyxl

    try:
        workbook = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except Exception as e:
        raise ValueError("That is not a readable Excel file.") from e
    rows = [tuple(r[:2]) for r in workbook.active.iter_rows(values_only=True)]
    workbook.close()

    config = ConfigFile()
    table = None
    for i, row in enumerate(rows):
        label, value = (str(v).strip() if v is not None else "" for v in (row + (None, None))[:2])
        if label.lower() in ("short#", "short #", "short") and "serial" in value.lower():
            table = i + 1
            break
        if not value:
            continue
        if label.lower() in _SETTINGS:
            setattr(config, _SETTINGS[label.lower()], value)
        elif label.lower() in _HEADER:
            config.header[_HEADER[label.lower()]] = value
    if table is None:
        raise ValueError('No joint dictionary in that file: expected a table headed "Short#".')
    for row in rows[table:]:
        short, serial = (str(v).strip() if v is not None else "" for v in (row + (None, None))[:2])
        if not short and not serial:
            break
        if short and serial:
            config.serials[short] = serial
    if not config.serials:
        raise ValueError("The joint dictionary in that file is empty.")
    return config


# The config file is the source of the joint dictionary. It is checked
# whenever the project is used, and fetched only when Drive reports a new
# version (ADR-0017).
CONFIG_SUFFIX = "_config.xlsx"


@dataclass
class ConfigSync:
    """What one check of the config file found, and changed."""

    file_name: str | None = None
    read: bool = False  # fetched and read this time, rather than unchanged
    serials_changed: list = field(default_factory=list)  # (short number, before, after)
    site_set: str | None = None
    error: str | None = None


def check_config(
    repo: Repository, drive, project_id: str, operator_id: str, force: bool = False
) -> ConfigSync:
    """Check the config file on behalf of someone looking at the project.

    Anyone who can see the project may cause this: it records what the file
    in Drive says, which every pass does anyway.
    """
    project, _ = checked_access(repo, project_id, operator_id, "viewer")
    return sync_config(repo, drive, project, force=force)


def sync_config(repo: Repository, drive, project, force: bool = False) -> ConfigSync:
    """Bring the project's serials into line with its config file in Drive.

    Pages call this as they open, so a check made less than ``FRESH_FOR``
    ago is not repeated; ``force`` checks regardless, and is what an upload
    and an explicit "read again" use. The file is downloaded only when Drive
    reports a new version, or the last check found a problem; otherwise the
    stored dictionary is applied as it is, which gives a joint whose folder
    appeared since its serial. The Merit site is taken from the file only by
    a project that has none.
    """
    result = ConfigSync()
    if drive is None or not project.drive_folder_id:
        return result
    with _one_check_at_a_time(project.id):
        stored = repo.get_project_config(project.id)
        now = datetime.now(UTC)
        if (
            not force
            and stored is not None
            and stored.checked_at is not None
            and now - stored.checked_at < FRESH_FOR
        ):
            result.file_name, result.error = stored.file_name, stored.error
            return result
        try:
            found = _find_config_file(drive, project.drive_folder_id)
        except ValueError as e:
            stored, found = replace(stored or ProjectConfig(project.id), error=str(e)), None
        except Exception as e:
            # Drive unreachable for a moment: nothing learned, so nothing
            # recorded, and the next page to open asks again.
            result.error = f"Drive could not be checked: {e}"
            return result
        else:
            if found is None and stored is not None and stored.drive_file_id:
                gone = f"{stored.file_name} is no longer in the project's Drive folder."
                stored = replace(stored, error=gone)
            elif found is not None and (
                stored is None
                or stored.error
                or stored.drive_file_id != found.id
                or stored.drive_version != found.version
            ):
                stored = _read(drive, project, found, stored, now)
                result.read = True
        stored = replace(stored or ProjectConfig(project.id), checked_at=now)
        repo.save_project_config(stored)
        result.file_name, result.error = stored.file_name, stored.error
        result.serials_changed = _apply_serials(repo, project, stored)
        result.site_set = _apply_site(repo, project, stored)
    return result


# Pages open often and the file changes rarely: once a minute is fresh enough
# for looking, and an upload always checks for itself (ADR-0017).
FRESH_FOR = timedelta(seconds=60)

_LOCKS: dict = {}
_LOCKS_GUARD = threading.Lock()


@contextmanager
def _one_check_at_a_time(project_id: str):
    """Two pages opening together make one check, not two that each record
    the same change. Within this process; across processes the worst case
    is a change recorded twice, never a wrong serial."""
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(project_id, threading.Lock())
    with lock:
        yield


def use_config_site(repo: Repository, project_id: str, operator_id: str) -> str:
    """Switch the project to the Merit site its config file names."""
    require_role(repo, project_id, operator_id, "admin")
    config = repo.get_project_config(project_id)
    if config is None or not config.merit_site_id:
        raise ValueError("The config file names no Merit site.")
    set_merit_site(repo, project_id, config.merit_site_id, operator_id)
    return config.merit_site_id


def _find_config_file(drive, folder_id: str):
    """The config file in the project folder, or None. Two is an error."""
    found = [
        f
        for f in drive.list_children(folder_id)
        if not f.is_folder
        and not f.trashed
        and f.name.lower().endswith(CONFIG_SUFFIX)
        and not f.name.startswith("~$")  # the lock file Excel leaves while it is open
    ]
    if len(found) > 1:
        names = ", ".join(sorted(f.name for f in found))
        raise ValueError(f"The project folder has several config files ({names}). Keep one.")
    return found[0] if found else None


def _read(drive, project, found, stored, now) -> ProjectConfig:
    """Fetch and read the file; if it cannot be used, keep the last good one."""
    where = {
        "drive_file_id": found.id,
        "file_name": found.name,
        "drive_version": found.version,
        "read_at": now,
    }
    try:
        config = read_config_file(drive.download(found.id))
        if config.riser_model:
            try:
                model = get_riser_model(config.riser_model).name
            except UnknownRiserModel:
                model = config.riser_model
            if model != project.riser_model:
                raise ValueError(
                    f"it is for a {model} project; this project is {project.riser_model}. "
                    f"Its serial numbers were not used."
                )
    except ValueError as e:
        return replace(stored or ProjectConfig(project.id), error=f"{found.name}: {e}", **where)
    return ProjectConfig(
        project.id,
        riser_model=config.riser_model,
        merit_site_id=config.merit_site_id,
        serials=config.serials,
        header=config.header,
        **where,
    )


def _apply_serials(repo: Repository, project, config: ProjectConfig) -> list:
    """Give each joint the serial the dictionary has for it.

    Joints are matched the way a painted number is (``same_joint``), and none
    are created: a joint arrives with its Drive folder, and gets its serial
    on the next check.
    """
    matched = _match(config.serials, repo.list_joints(project.id))
    changes = [(j, serial) for j, serial in matched.values() if j.serial_number != serial]
    if not changes:
        return []
    with repo.transaction():
        for joint, serial in changes:
            repo.set_joint_serial(joint.id, serial)
        repo.add_audit(
            event="project.serials_synced",
            actor="system",
            project_id=project.id,
            detail={
                "file": config.file_name,
                "drive_version": config.drive_version,
                "changes": [
                    {"joint": j.short_number, "from": j.serial_number, "to": s} for j, s in changes
                ],
            },
        )
    return [(j.short_number, j.serial_number, s) for j, s in changes]


def _match(serials: dict, joints: list) -> dict:
    """``{short number as written: (joint, serial)}`` for entries with a joint."""
    by_name = {j.short_number: j for j in joints}
    matched = {}
    for written, serial in serials.items():
        joint = by_name.get(written)
        if joint is None:
            candidates = [j for j in joints if same_joint(written, j.short_number)]
            joint = candidates[0] if len(candidates) == 1 else None
        if joint is not None:
            matched[written] = (joint, serial)
    return matched


def config_status(repo: Repository, project_id: str, operator_id: str) -> dict | None:
    """The config file as last read, for showing to a project admin."""
    project, _ = checked_access(repo, project_id, operator_id, "admin")
    config = repo.get_project_config(project_id)
    if config is None or config.drive_file_id is None:
        return None  # checked, but no file has ever been found
    matched = _match(config.serials, repo.list_joints(project_id))
    return {
        "config": config,
        "entries": len(config.serials),
        "matched": len(matched),
        "waiting": sorted(set(config.serials) - set(matched)),
        "site_differs": bool(
            config.merit_site_id
            and project.merit_site_id
            and config.merit_site_id != project.merit_site_id
        ),
    }


def _apply_site(repo: Repository, project, config: ProjectConfig) -> str | None:
    """The file's Merit site, for a project that has none. Never a switch."""
    current = repo.get_project(project.id)
    if config.error or not config.merit_site_id or current is None or current.merit_site_id:
        return None
    with repo.transaction():
        repo.set_project_merit_site(project.id, config.merit_site_id)
        repo.add_audit(
            event="project.merit_site_set",
            actor="system",
            project_id=project.id,
            detail={"site_id": config.merit_site_id, "previous": None, "file": config.file_name},
        )
    return config.merit_site_id


# ---------------------------------------------------------------------------
# Members and roles (project admins)
# ---------------------------------------------------------------------------


def members(repo: Repository, project_id: str, operator_id: str) -> list:
    """Everyone in the project and their role, admins first."""
    require_role(repo, project_id, operator_id, "admin")
    rows = repo.project_members(project_id)
    return sorted(rows, key=lambda m: (-ROLES.index(m["role"]), (m["email"] or "").lower()))


def assign_role(repo: Repository, project_id: str, operator_id: str, email: str, role: str) -> str:
    """Add someone to the project, or change their role. Returns their id.

    They must have signed in once: until then the system has no account to
    give the role to.
    """
    require_role(repo, project_id, operator_id, "admin")
    if role not in ROLES:
        raise ValueError(f"Unknown role {role!r}.")
    member_id = repo.operator_id_for_email((email or "").strip())
    if member_id is None:
        raise ValueError(
            f"No one has signed in as {email.strip()} yet. Ask them to sign in once, then add them."
        )
    previous = repo.member_role(project_id, member_id)
    if previous == role:
        return member_id
    if previous == "admin":
        _keep_an_admin(repo, project_id, member_id)
    record_role(repo, project_id, member_id, role, previous, operator_id, email, via="web")
    return member_id


def record_role(
    repo: Repository,
    project_id: str,
    member_id: str,
    role: str,
    previous: str | None,
    operator_id: str | None,
    email: str,
    via: str,
) -> None:
    """Write a membership. ``operator_id`` None: from the command line."""
    with repo.transaction():
        repo.add_member(project_id, member_id, role)
        repo.add_audit(
            event="project.member_added",
            actor="operator" if operator_id else "system",
            project_id=project_id,
            operator_id=operator_id,
            detail={
                "operator_id": member_id,
                "email": email,
                "role": role,
                "previous_role": previous,
                "via": via,
            },
        )


def remove_member(repo: Repository, project_id: str, operator_id: str, member_id: str) -> None:
    require_role(repo, project_id, operator_id, "admin")
    previous = repo.member_role(project_id, member_id)
    if previous is None:
        return
    if previous == "admin":
        _keep_an_admin(repo, project_id, member_id)
    with repo.transaction():
        repo.remove_member(project_id, member_id)
        repo.add_audit(
            event="project.member_removed",
            actor="operator",
            project_id=project_id,
            operator_id=operator_id,
            detail={"operator_id": member_id, "previous_role": previous},
        )


def _keep_an_admin(repo: Repository, project_id: str, leaving: str) -> None:
    """A project must keep an admin: otherwise nobody can manage it at all."""
    admins = [m for m in repo.project_members(project_id) if m["role"] == "admin"]
    if [m["operator_id"] for m in admins] == [leaving]:
        raise ValueError(
            "A project needs at least one project admin. Make someone else admin first."
        )
