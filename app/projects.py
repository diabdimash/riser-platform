"""Projects: creating them, their settings, their members, and the config file.

A project is one rig's inspection: a Drive folder of joint folders, a riser
model, an autonomy setting, a Merit site, and the joint dictionary that maps
each short number to its serial. Project admins change settings and members;
only system admins create projects (ADR-0014). Every change is audited.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

from lib.riser_model import UnknownRiserModel, get_riser_model

from .access import ROLES, NotPermitted, checked_access, require_role
from .inspection.joint import same_joint
from .repository import Repository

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
    return record_project(repo, name, riser_model, folder_id, autonomy, operator_id, via="web")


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

_HEADER = {
    "project code": "project_code",
    "riser model": "riser_model",
    "merit site id": "merit_site_id",
    "site id": "merit_site_id",
}


@dataclass
class ConfigFile:
    """What a project config file says. Short numbers as written in it."""

    project_code: str | None = None
    riser_model: str | None = None
    merit_site_id: str | None = None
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
        key = _HEADER.get(label.lower())
        if key and value:
            setattr(config, key, value)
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


@dataclass
class ImportPlan:
    """What importing a config file would change. Nothing is written yet."""

    serials: dict  # this project's short number -> serial, as it will be saved
    new_joints: list  # short numbers with no joint yet: added, ready for their photos
    changed: list  # (short number, serial now, serial in the file)
    unchanged: int
    merit_site_id: str | None  # from the file, when it differs from the project's
    model_mismatch: str | None  # the file's riser model, when it is not the project's


def plan_import(
    repo: Repository, project_id: str, operator_id: str, config: ConfigFile
) -> ImportPlan:
    """Match the file's short numbers to this project's joints.

    A short number is matched the way a painted number is (``same_joint``):
    "PAR 117" in a file is joint PAR-117, so a difference in spelling cannot
    create a second joint beside the one Drive already has.
    """
    project, _ = checked_access(repo, project_id, operator_id, "admin")
    joints = {j.short_number: j for j in repo.list_joints(project_id)}
    serials, new_joints, changed, unchanged = {}, [], [], 0
    for written, serial in config.serials.items():
        short = written if written in joints else None
        if short is None:
            matches = [s for s in joints if same_joint(written, s)]
            short = matches[0] if len(matches) == 1 else None
        if short is None:
            serials[written] = serial
            new_joints.append(written)
            continue
        serials[short] = serial
        now = joints[short].serial_number
        if now == serial:
            unchanged += 1
        else:
            changed.append((short, now, serial))
    model = None
    if config.riser_model:
        try:
            model = get_riser_model(config.riser_model).name
        except UnknownRiserModel:
            model = config.riser_model
    site = config.merit_site_id
    return ImportPlan(
        serials=serials,
        new_joints=new_joints,
        changed=changed,
        unchanged=unchanged,
        merit_site_id=site if site and site != project.merit_site_id else None,
        model_mismatch=model if model and model != project.riser_model else None,
    )


def import_config(
    repo: Repository,
    project_id: str,
    operator_id: str,
    serials: dict,
    merit_site_id: str | None = None,
) -> int:
    """Save an import an admin has looked at: the serials, and the Merit site
    if they chose to take it from the file. All of it or none of it."""
    with repo.transaction():
        count = set_serials(repo, project_id, serials, operator_id)
        if merit_site_id:
            set_merit_site(repo, project_id, merit_site_id, operator_id)
    return count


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
