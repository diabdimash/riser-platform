"""The dashboard's bulk actions, for the joints a person ticked.

One address per action, each asking only for what it needs. Reading and
rebuilding run in the background like Process now, and the dashboard shows
how they are going. Approving and uploading run at once and say what was
done, and what was skipped and why.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from .. import merit
from ..access import Operator
from ..deps import get_drive, get_extractor, get_merit, get_repository
from ..repository import Repository
from ..worker import processing
from ..worker.run import run_joints
from .pages import require_page_role, same_origin, web_operator

router = APIRouter(include_in_schema=False)


def _back(project_id: str, notice: str | None = None, error: str | None = None):
    query = urlencode({k: v for k, v in (("notice", notice), ("error", error)) if v})
    return RedirectResponse(
        f"/projects/{project_id}" + (f"?{query}" if query else ""), status_code=303
    )


def _listed(pairs: list) -> str:
    return "; ".join(f"{short}: {why}" for short, why in pairs)


async def _ticked(request: Request) -> list:
    form = await request.form()
    return [str(s) for s in form.getlist("joints") if str(s).strip()]


@router.post("/projects/{project_id}/bulk/read")
async def bulk_read(
    request: Request,
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    extractor=Depends(get_extractor),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    project = repo.get_project(project_id)
    if project is not None and project.completed_at is not None:
        return _back(
            project_id, error="This project is completed. Reopen it in Settings to read photos."
        )
    return _start(repo, drive, extractor, project_id, operator, await _ticked(request), read=True)


@router.post("/projects/{project_id}/bulk/rebuild")
async def bulk_rebuild(
    request: Request,
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    return _start(repo, drive, None, project_id, operator, await _ticked(request), read=False)


@router.post("/projects/{project_id}/bulk/approve")
async def bulk_approve(
    request: Request,
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "reviewer")
    shorts = await _ticked(request)
    if not shorts:
        return _back(project_id, error="Tick the joints to approve first.")
    result = merit.approve_joints(repo, project_id, shorts, operator.id)
    notice = f"Approved {len(result['approved'])} joint(s)."
    if result["skipped"]:
        notice += " Skipped " + _listed(result["skipped"]) + "."
    return _back(project_id, notice=notice)


@router.post("/projects/{project_id}/bulk/upload")
async def bulk_upload(
    request: Request,
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    merit_client=Depends(get_merit),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "reviewer")
    if merit_client is None:
        return _back(
            project_id, error="Merit is not set up on this server, so nothing was uploaded."
        )
    shorts = await _ticked(request)
    if not shorts:
        return _back(project_id, error="Tick the joints to upload first.")
    result = merit.upload_joints(repo, drive, merit_client, project_id, shorts, operator.id)
    notice = f"Uploaded {len(result['uploaded'])} joint(s) to Merit."
    if result["skipped"]:
        notice += " Skipped " + _listed(result["skipped"]) + "."
    failed = ("Failed: " + _listed(result["failed"])) if result["failed"] else None
    return _back(project_id, notice=notice, error=failed)


def _start(repo, drive, extractor, project_id, operator, shorts, read: bool):
    if not shorts:
        return _back(project_id, error="Tick the joints to act on first.")
    what = "Reading new photos of" if read else "Rebuilding the sheets of"
    label = f"{what} {len(shorts)} joint{'s' if len(shorts) != 1 else ''}"

    def runner(repo, drive, extractor, project_id, max_extractions=None, merit=None):
        return run_joints(
            repo,
            drive,
            extractor,
            project_id,
            shorts,
            operator.id,
            read=read,
            max_extractions=max_extractions,
        )

    try:
        processing.start(
            repo,
            drive,
            extractor,
            project_id,
            operator.id,
            runner=runner,
            label=label,
            detail={"joints": shorts},
        )
    except processing.AlreadyRunning:
        return _back(
            project_id, error="Something is already running on this project; try when it finishes."
        )
    return _back(project_id, notice=f"{label}: started. The table updates as it goes.")
