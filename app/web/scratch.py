"""Single test mode on the pages: upload, read, correct, download.

The rules are ``app.scratch``. Nothing is kept between the steps on the
server: each card on the page carries its photo's reading (and a small
picture) in the form, and building the sheets sends it all back.
"""

from __future__ import annotations

import base64
import json

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from lib.vision import VisionExtractorError

from .. import scratch
from ..access import Operator
from ..deps import get_extractor, get_repository
from ..inspection.joint import PHOTO_TYPES
from ..repository import Repository
from .pages import page, require_page_role, same_origin, web_operator

router = APIRouter(include_in_schema=False)


def _page(request, repo, project_id, operator, status_code=200, **context):
    return page(
        request,
        "test_mode.html",
        status_code=status_code,
        operator=operator,
        role=repo.member_role(project_id, operator.id),
        project=repo.get_project(project_id),
        PHOTO_TYPES=PHOTO_TYPES,
        MAX_PHOTOS=scratch.MAX_PHOTOS,
        **context,
    )


def _card(filename, photo_type, reading, rows, thumbnail_b64) -> dict:
    """What the page shows of one photo, and sends back."""
    return {
        "filename": filename,
        "photo_type": photo_type,
        "reading": json.dumps(reading),
        "lines": "\n".join(f.get("raw_text") or "" for f in reading.get("findings") or []),
        "rows": rows,
        "warnings": reading.get("warnings") or [],
        "thumb": thumbnail_b64,
    }


@router.get("/projects/{project_id}/test-mode", response_class=HTMLResponse)
def test_mode(
    request: Request,
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
):
    require_page_role(repo, project_id, operator, "editor")
    return _page(request, repo, project_id, operator, cards=[])


@router.post("/projects/{project_id}/test-mode/read", response_class=HTMLResponse)
async def read(
    request: Request,
    project_id: str,
    photos: list[UploadFile] = File(...),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    extractor=Depends(get_extractor),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    uploads = [(p.filename or "photo", await p.read()) for p in photos if p.filename]
    try:
        read = await run_in_threadpool(
            scratch.read_photos, repo, extractor, project_id, operator.id, uploads
        )
    except ValueError as e:
        return _page(request, repo, project_id, operator, 422, cards=[], error=str(e))
    except VisionExtractorError as e:
        message = f"The vision model could not read a photo: {e}"
        return _page(request, repo, project_id, operator, 502, cards=[], error=message)
    cards = [
        _card(
            p.filename,
            p.photo_type,
            p.reading,
            p.rows,
            base64.b64encode(p.thumbnail).decode("ascii"),
        )
        for p in read
    ]
    label = next((p.reading.get("joint_number") for p in read if p.reading.get("joint_number")), "")
    return _page(request, repo, project_id, operator, cards=cards, label=label or "TEST")


@router.post("/projects/{project_id}/test-mode/sheets")
async def sheets(
    request: Request,
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    form = await request.form()
    cards, edited = [], []
    try:
        count = int(str(form.get("count") or 0))
    except ValueError:
        count = 0
    for i in range(min(count, scratch.MAX_PHOTOS)):
        try:
            reading = json.loads(str(form.get(f"{i}::reading") or "{}"))
        except ValueError:
            reading = {}
        photo_type = str(form.get(f"{i}::type") or "")
        lines = str(form.get(f"{i}::lines") or "").splitlines()
        edited.append({"photo_type": photo_type, "reading": reading, "lines": lines})
        cards.append(
            {
                **_card(str(form.get(f"{i}::filename") or ""), photo_type, reading, [], ""),
                "lines": "\n".join(lines),
                "thumb": str(form.get(f"{i}::thumb") or ""),
            }
        )
    label = str(form.get("label") or "TEST")
    try:
        data = scratch.build_sheets(repo, project_id, operator.id, edited, label)
    except ValueError as e:
        # The page again, as the editor left it, to fix what is wrong.
        return _page(
            request, repo, project_id, operator, 422, cards=cards, label=label, error=str(e)
        )
    return Response(
        data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="test_{label}.zip"'},
    )
