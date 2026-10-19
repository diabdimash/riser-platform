"""Single test mode on the pages: upload, read, correct, see the sheets.

The rules are ``app.scratch``. Nothing is kept between the steps on the
server: each photo on the page carries its reading (and its picture) in the
form, and building the sheets sends it all back. The sheets come back in the
page itself, shown and ready to download, so there is nothing to fetch later.
"""

from __future__ import annotations

import base64
import json
import re

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool

from lib.vision import VisionExtractorError

from .. import scratch
from ..access import Operator
from ..deps import get_extractor, get_repository
from ..inspection.joint import PHOTO_TYPES
from ..repository import Repository
from .pages import PageNotFound, page, require_page_role, same_origin, web_operator
from .xlsx_grid import xlsx_grid_html

router = APIRouter(include_in_schema=False)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _page(request, repo, project_id, operator, status_code=200, **context):
    context.setdefault("cards", [])
    context.setdefault("sheets", None)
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


def _card(filename, photo_type, reading, lines, rows, picture_b64) -> dict:
    """What the page shows of one photo, and sends back."""
    return {
        "filename": filename,
        "photo_type": photo_type,
        "reading": json.dumps(reading),
        "details": reading,
        "lines": "\n".join(lines),
        "rows": rows,
        "warnings": reading.get("warnings") or [],
        "picture": picture_b64,
    }


@router.get("/projects/{project_id}/test-mode", response_class=HTMLResponse)
def test_mode(
    request: Request,
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
):
    require_page_role(repo, project_id, operator, "editor")
    return _page(request, repo, project_id, operator)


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
        return _page(request, repo, project_id, operator, 422, error=str(e))
    except VisionExtractorError as e:
        message = f"The vision model could not read a photo: {e}"
        return _page(request, repo, project_id, operator, 502, error=message)
    cards = [
        _card(
            p.filename,
            p.photo_type,
            p.reading,
            [f.get("raw_text") or "" for f in p.reading.get("findings") or []],
            p.rows,
            base64.b64encode(p.picture).decode("ascii"),
        )
        for p in read
    ]
    label = next((p.reading.get("joint_number") for p in read if p.reading.get("joint_number")), "")
    return _page(request, repo, project_id, operator, cards=cards, label=label or "TEST")


@router.post("/projects/{project_id}/test-mode/sheets", response_class=HTMLResponse)
async def sheets(
    request: Request,
    project_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    project = repo.get_project(project_id)
    if project is None:  # removed between the role check and now
        raise PageNotFound()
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
        if not isinstance(reading, dict):
            reading = {}
        photo_type = str(form.get(f"{i}::type") or "")
        lines = str(form.get(f"{i}::lines") or "").splitlines()
        edited.append({"photo_type": photo_type, "reading": reading, "lines": lines})
        rows = scratch.explain_lines(project.riser_model, photo_type, reading, lines)
        filename = str(form.get(f"{i}::filename") or "")
        picture = str(form.get(f"{i}::picture") or "")
        cards.append(_card(filename, photo_type, reading, lines, rows, picture))
    label = str(form.get("label") or "TEST")
    shown = int(str(form.get("shown") or 0)) if str(form.get("shown") or "").isdigit() else 0
    try:
        built = scratch.build_sheets(repo, project_id, operator.id, edited, label)
    except ValueError as e:
        # The page again, as the editor left it, to fix what is wrong.
        return _page(
            request,
            repo,
            project_id,
            operator,
            422,
            cards=cards,
            label=label,
            shown=shown,
            error=str(e),
        )
    sheets = [
        {
            "type": sheet_type,
            "filename": filename,
            "grid": xlsx_grid_html(content),
            "href": f"data:{XLSX};base64," + base64.b64encode(content).decode("ascii"),
        }
        for sheet_type, filename, content in built.files
    ]
    archive = {
        "filename": "test_" + (re.sub(r"[^A-Za-z0-9._-]", "_", label.strip()) or "TEST") + ".zip",
        "href": "data:application/zip;base64," + base64.b64encode(built.zip()).decode("ascii"),
    }
    return _page(
        request,
        repo,
        project_id,
        operator,
        cards=cards,
        label=label,
        shown=shown,
        sheets=sheets,
        archive=archive,
        notes=built.notes,
    )
