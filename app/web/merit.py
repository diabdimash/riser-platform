"""The gate, on the pages: Approve, Upload now, and the Merit uploads screen.

Every rule is in ``app.merit``; this turns its refusals into sentences. Merit
is unset everywhere but production (it has no sandbox), so these pages also
say plainly when uploading is not possible here.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from lib.merit.client import MeritAPIError

from .. import merit
from ..access import Operator, role_allows
from ..deps import get_drive, get_merit, get_repository
from ..inspection.joint import INSPECTION_SHEETS
from ..repository import Repository
from .pages import (
    PageNotFound,
    joint_url,
    natural_key,
    page,
    require_page_role,
    same_origin,
    web_operator,
)

router = APIRouter(include_in_schema=False)

NOT_CONFIGURED = "Merit is not set up on this server, so nothing can be uploaded from here."


def uploads_url(project_id: str) -> str:
    return f"/projects/{project_id}/uploads"


def _back(project_id, short_number, to, notice=None, error=None):
    """To the uploads screen if the action came from there, else the joint."""
    if to == "uploads":
        query = urlencode({k: v for k, v in {"notice": notice, "error": error}.items() if v})
        return RedirectResponse(
            uploads_url(project_id) + (f"?{query}" if query else ""), status_code=303
        )
    return RedirectResponse(
        joint_url(project_id, short_number, notice=notice, error=error), status_code=303
    )


@router.post("/projects/{project_id}/joints/{short_number}/approve")
async def approve(
    request: Request,
    project_id: str,
    short_number: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    """Approve the sheets exactly as the page showed them (their hashes)."""
    require_page_role(repo, project_id, operator, "reviewer")
    form = await request.form()
    reviewed = {t: form.get(f"hash_{t}") for t in INSPECTION_SHEETS}
    try:
        merit.approve_joint(repo, project_id, short_number, operator.id, reviewed)
    except merit.ApprovalRefused as e:
        return _back(project_id, short_number, "joint", error=str(e))
    return _back(project_id, short_number, "joint", notice="Approved. Ready to upload to Merit.")


@router.post("/projects/{project_id}/joints/{short_number}/upload")
def upload(
    project_id: str,
    short_number: str,
    force: bool = Form(False),
    to: str = Form("joint"),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    merit_client=Depends(get_merit),
    _=Depends(same_origin),
):
    """Send the approved sheets to Merit now, rather than on the next pass."""
    require_page_role(repo, project_id, operator, "reviewer")
    if repo.find_joint(project_id, short_number) is None:
        raise PageNotFound()
    if merit_client is None:
        return _back(project_id, short_number, to, error=NOT_CONFIGURED)
    try:
        record = merit.upload_joint(
            repo, drive, merit_client, project_id, short_number, operator.id, force=force
        )
    except merit.UploadRefused as e:
        return _back(project_id, short_number, to, error=f"Not uploaded: {e}")
    except merit.UploadFailed as e:
        left = (
            f" Merit inspection {e.inspection_id} was created and may need removing in Merit."
            if e.inspection_id
            else " Nothing was created in Merit."
        )
        return _back(project_id, short_number, to, error=f"The upload failed: {e}.{left}")
    except (MeritAPIError, merit.MeritUnavailable) as e:
        return _back(
            project_id,
            short_number,
            to,
            error=f"Merit could not be reached: {e}. Nothing was sent.",
        )
    return _back(
        project_id,
        short_number,
        to,
        notice=f"{short_number} uploaded to Merit as inspection {record.inspection_id}.",
    )


@router.get("/projects/{project_id}/uploads", response_class=HTMLResponse)
def uploads_page(
    request: Request,
    project_id: str,
    notice: str | None = None,
    error: str | None = None,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    merit_client=Depends(get_merit),
):
    role = require_page_role(repo, project_id, operator, "viewer")
    groups = merit.uploads_overview(repo, project_id, operator.id)
    for items in groups.values():
        items.sort(key=lambda i: natural_key(i["row"]["short_number"]))
    people = {i["attempt"].uploaded_by for items in groups.values() for i in items if i["attempt"]}
    return page(
        request,
        "uploads.html",
        operator=operator,
        project=repo.get_project(project_id),
        role=role,
        groups=groups,
        emails=repo.emails_for([p for p in people if p]),
        can_upload=role_allows(role, "reviewer") and merit_client is not None,
        merit_configured=merit_client is not None,
        notice=notice,
        error=error,
    )
