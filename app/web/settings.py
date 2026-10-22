"""Project settings, the config file check, and New project, on the pages.

Every rule is in ``app.projects``; this arranges it and turns each refusal
into a sentence. The config file in the project's Drive folder is checked
whenever the project is used: here when Settings or the dashboard opens.
"""

from __future__ import annotations

from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from lib.riser_model import available_riser_models

from .. import projects
from ..access import ROLES, NotPermitted, Operator
from ..deps import get_drive, get_repository
from ..repository import Repository
from .pages import PageForbidden, page, require_page_role, same_origin, web_operator

router = APIRouter(include_in_schema=False)


def _back(project_id, notice=None, error=None, section=None):
    query = urlencode({k: v for k, v in (("notice", notice), ("error", error)) if v})
    url = f"/projects/{project_id}/settings" + (f"?{query}" if query else "")
    return RedirectResponse(url + (f"#{section}" if section else ""), status_code=303)


def _current_folder(drive, project):
    """The project's Drive folder as Drive has it now, or None if it cannot say."""
    if drive is None or project is None or not project.drive_folder_id:
        return None
    try:
        return drive.get_folder(project.drive_folder_id)
    except Exception:
        return None  # the page still opens; the dashboard says what failed


def _settings_page(request, repo, project_id, operator, role, drive=None, **extra):
    project = repo.get_project(project_id)
    return page(
        request,
        "settings.html",
        operator=operator,
        role=role,
        project=project,
        current_folder=_current_folder(drive, project),
        members=projects.members(repo, project_id, operator.id),
        config=projects.config_status(repo, project_id, operator.id),
        CONFIG_SUFFIX=projects.CONFIG_SUFFIX,
        ROLES=ROLES,
        AUTONOMY=projects.AUTONOMY,
        **extra,
    )


# ---------------------------------------------------------------------------
# The settings page
# ---------------------------------------------------------------------------


@router.get("/projects/{project_id}/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    project_id: str,
    notice: str | None = None,
    error: str | None = None,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
):
    role = require_page_role(repo, project_id, operator, "admin")
    # Settings show the file as it is now, not as the last check left it.
    checked = projects.check_config(repo, drive, project_id, operator.id)
    return _settings_page(
        request,
        repo,
        project_id,
        operator,
        role,
        drive=drive,
        notice=notice,
        error=error,
        checked=checked,
    )


@router.post("/projects/{project_id}/settings")
def save_settings(
    project_id: str,
    autonomy: str = Form(...),
    merit_site_id: str = Form(""),
    report_timezone: str = Form(""),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "admin")
    try:
        with repo.transaction():
            projects.set_autonomy(repo, project_id, autonomy, operator.id)
            if report_timezone:
                projects.set_timezone(repo, project_id, report_timezone, operator.id)
            if merit_site_id.strip():
                projects.set_merit_site(repo, project_id, merit_site_id, operator.id)
    except ValueError as e:
        return _back(project_id, error=str(e))
    return _back(project_id, notice="Settings saved.")


# ---------------------------------------------------------------------------
# The config file: checked when the project is used, read again on request
# ---------------------------------------------------------------------------


@router.post("/projects/{project_id}/config-check", response_class=HTMLResponse)
def config_check(
    request: Request,
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    """Asked by the dashboard as it opens; answers with what to tell them, if anything."""
    role = require_page_role(repo, project_id, operator, "viewer")
    checked = projects.check_config(repo, drive, project_id, operator.id)
    config = repo.get_project_config(project_id)
    project = repo.get_project(project_id)
    return page(
        request,
        "_config_check.html",
        checked=checked,
        project=project,
        is_admin=role == "admin",
        missing=(config is None or config.drive_file_id is None) and not checked.error,
        site_differs=bool(
            config
            and config.merit_site_id
            and project
            and project.merit_site_id
            and config.merit_site_id != project.merit_site_id
        ),
        CONFIG_SUFFIX=projects.CONFIG_SUFFIX,
    )


@router.post("/projects/{project_id}/settings/config")
def read_config_again(
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "admin")
    checked = projects.check_config(repo, drive, project_id, operator.id, force=True)
    if checked.error:
        return _back(project_id, error=checked.error, section="config")
    if not checked.file_name:
        return _back(
            project_id,
            error=f"No file ending in {projects.CONFIG_SUFFIX} in the project's Drive folder.",
            section="config",
        )
    changed = len(checked.serials_changed)
    notice = f"{checked.file_name} read. " + (
        f"Serial numbers updated for {changed} joint{'s' if changed != 1 else ''}."
        if changed
        else "Every serial number already matched it."
    )
    return _back(project_id, notice=notice, section="config")


@router.post("/projects/{project_id}/settings/config/site")
def use_config_site(
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "admin")
    try:
        site = projects.use_config_site(repo, project_id, operator.id)
    except ValueError as e:
        return _back(project_id, error=str(e), section="config")
    return _back(project_id, notice=f"Merit site set to {site}, as the config file says.")


# ---------------------------------------------------------------------------
# The Drive folder: checked and previewed first, switched on confirmation
# ---------------------------------------------------------------------------


@router.post("/projects/{project_id}/settings/drive-folder/check", response_class=HTMLResponse)
def check_drive_folder(
    request: Request,
    project_id: str,
    folder: str = Form(""),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    """Answers with the settings page and what switching would do. Changes nothing."""
    role = require_page_role(repo, project_id, operator, "admin")
    try:
        preview = projects.preview_folder(repo, drive, project_id, folder, operator.id)
    except ValueError as e:
        return _settings_page(
            request,
            repo,
            project_id,
            operator,
            role,
            drive=drive,
            folder_error=str(e),
            folder=folder,
        )
    return _settings_page(
        request, repo, project_id, operator, role, drive=drive, folder_preview=preview
    )


@router.post("/projects/{project_id}/settings/drive-folder")
def switch_drive_folder(
    project_id: str,
    folder: str = Form(...),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "admin")
    try:
        found = projects.switch_folder(repo, drive, project_id, folder, operator.id)
    except ValueError as e:
        return _back(project_id, error=str(e), section="drive-folder")
    return _back(
        project_id,
        notice=f"The project now uses the Drive folder {found.name}. "
        "The next automatic pass reads the whole folder.",
        section="drive-folder",
    )


@router.post("/projects/{project_id}/settings/complete")
def complete(
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "admin")
    projects.complete_project(repo, project_id, operator.id)
    return _back(
        project_id,
        notice="Project completed. It stays here to read; the automatic pass no longer runs on it.",
        section="lifecycle",
    )


@router.post("/projects/{project_id}/settings/reopen")
def reopen(
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "admin")
    projects.reopen_project(repo, project_id, operator.id)
    return _back(project_id, notice="Project reopened. The automatic pass picks it up again.")


# ---------------------------------------------------------------------------
# Members and roles
# ---------------------------------------------------------------------------


@router.post("/projects/{project_id}/settings/members")
def set_member(
    project_id: str,
    email: str = Form(...),
    role: str = Form(...),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "admin")
    try:
        projects.assign_role(repo, project_id, operator.id, email, role)
    except ValueError as e:
        return _back(project_id, error=str(e), section="members")
    return _back(project_id, notice=f"{email.strip()} is now {role}.", section="members")


@router.post("/projects/{project_id}/settings/members/remove")
def remove_member(
    project_id: str,
    member_id: str = Form(...),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "admin")
    try:
        projects.remove_member(repo, project_id, operator.id, member_id)
    except ValueError as e:
        return _back(project_id, error=str(e), section="members")
    return _back(project_id, notice="Removed from the project.", section="members")


# ---------------------------------------------------------------------------
# New project (system admins). Registered before the project pages, whose
# /projects/{project_id} would otherwise take "new" for a project id.
# ---------------------------------------------------------------------------


def _require_system_admin(repo, operator) -> None:
    if not repo.is_system_admin(operator.id):
        raise PageForbidden("Only a system admin can create projects.")


@router.get("/projects/new", response_class=HTMLResponse)
def new_project_page(
    request: Request,
    error: str | None = None,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
):
    _require_system_admin(repo, operator)
    return page(
        request,
        "new_project.html",
        operator=operator,
        models=available_riser_models(),
        AUTONOMY=projects.AUTONOMY,
        error=error,
        form={},
    )


@router.post("/projects/new", response_class=HTMLResponse)
def create_project(
    request: Request,
    name: str = Form(""),
    riser_model: str = Form(""),
    folder: str = Form(""),
    autonomy: str = Form("assisted"),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    _require_system_admin(repo, operator)
    try:
        project = projects.create_project(
            repo, drive, operator.id, name, riser_model, folder, autonomy
        )
    except (ValueError, NotPermitted) as e:
        # The form again, as typed: a long Drive link is not retyped gladly.
        return page(
            request,
            "new_project.html",
            status_code=422,
            operator=operator,
            models=available_riser_models(),
            AUTONOMY=projects.AUTONOMY,
            error=str(e),
            form={"name": name, "riser_model": riser_model, "folder": folder, "autonomy": autonomy},
        )
    return RedirectResponse(
        f"/projects/{project.id}/settings?notice="
        + quote("Project created. Import the joint dictionary, then add the team."),
        status_code=303,
    )
