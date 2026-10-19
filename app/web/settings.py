"""Project settings and New project, on the pages.

Every rule is in ``app.projects``; this arranges it and turns each refusal
into a sentence. The joint dictionary is imported in two steps: the file is
read and what it would change is shown, and nothing is saved until the
admin confirms exactly that.
"""

from __future__ import annotations

from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from lib.riser_model import available_riser_models

from .. import projects
from ..access import ROLES, NotPermitted, Operator
from ..deps import get_drive, get_repository
from ..repository import Repository
from .pages import PageForbidden, page, require_page_role, same_origin, web_operator

router = APIRouter(include_in_schema=False)

# A config file is a page of settings and a table: never this big.
MAX_CONFIG_BYTES = 2_000_000
SERIAL_FIELD = "serial::"


def _back(project_id, notice=None, error=None, section=None):
    query = urlencode({k: v for k, v in (("notice", notice), ("error", error)) if v})
    url = f"/projects/{project_id}/settings" + (f"?{query}" if query else "")
    return RedirectResponse(url + (f"#{section}" if section else ""), status_code=303)


def _settings_page(request, repo, project_id, operator, role, **extra):
    return page(
        request,
        "settings.html",
        operator=operator,
        role=role,
        project=repo.get_project(project_id),
        members=projects.members(repo, project_id, operator.id),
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
):
    role = require_page_role(repo, project_id, operator, "admin")
    return _settings_page(request, repo, project_id, operator, role, notice=notice, error=error)


@router.post("/projects/{project_id}/settings")
def save_settings(
    project_id: str,
    autonomy: str = Form(...),
    merit_site_id: str = Form(""),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "admin")
    try:
        with repo.transaction():
            projects.set_autonomy(repo, project_id, autonomy, operator.id)
            if merit_site_id.strip():
                projects.set_merit_site(repo, project_id, merit_site_id, operator.id)
    except ValueError as e:
        return _back(project_id, error=str(e))
    return _back(project_id, notice="Settings saved.")


# ---------------------------------------------------------------------------
# The joint dictionary: read the file, show what it would change, then save
# ---------------------------------------------------------------------------


@router.post("/projects/{project_id}/settings/dictionary", response_class=HTMLResponse)
async def read_dictionary(
    request: Request,
    project_id: str,
    file: UploadFile = File(...),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    role = require_page_role(repo, project_id, operator, "admin")
    content = await file.read(MAX_CONFIG_BYTES + 1)
    try:
        if len(content) > MAX_CONFIG_BYTES:
            raise ValueError("That file is too large to be a project config file.")
        plan = projects.plan_import(
            repo, project_id, operator.id, projects.read_config_file(content)
        )
    except ValueError as e:
        return _back(project_id, error=str(e), section="dictionary")
    return _settings_page(
        request,
        repo,
        project_id,
        operator,
        role,
        plan=plan,
        filename=file.filename,
        SERIAL_FIELD=SERIAL_FIELD,
    )


@router.post("/projects/{project_id}/settings/dictionary/import")
async def import_dictionary(
    request: Request,
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "admin")
    form = await request.form()
    serials = {
        str(k)[len(SERIAL_FIELD) :]: str(v)
        for k, v in form.multi_items()
        if str(k).startswith(SERIAL_FIELD)
    }
    site = str(form.get("merit_site_id") or "") if form.get("take_site") else None
    try:
        count = projects.import_config(repo, project_id, operator.id, serials, site)
    except ValueError as e:
        return _back(project_id, error=str(e), section="dictionary")
    notice = f"Serial numbers saved for {count} joint{'s' if count != 1 else ''}."
    if site:
        notice += " Merit site set from the file."
    return _back(project_id, notice=notice, section="dictionary")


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
