"""Single test mode on the pages: upload, read, correct, see the sheets.

The rules are ``app.scratch``. It looks and works like a joint's review page
(the same photo strip, viewer, details and findings), with no joint behind
it. Nothing is kept between the steps on the server: each photo carries its
reading and its pictures in the form, and building the sheets sends it all
back. The sheets come back in the page itself, shown and ready to download.
"""

from __future__ import annotations

import base64
import json
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from lib import inspectors
from lib.vision import VisionExtractorError

from .. import scratch
from ..access import Operator
from ..deps import get_extractor, get_repository
from ..inspection.findings import preview_lines
from ..inspection.joint import PHOTO_TYPES, normalise_photo_type
from ..repository import Repository
from .pages import PageNotFound, page, require_page_role, same_origin, web_operator
from .xlsx_grid import xlsx_grid_html

router = APIRouter(include_in_schema=False)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DETAILS = ("joint_number", "rfid_present", "signature")


def _base(project_id: str) -> str:
    return f"/projects/{project_id}/test-mode"


def _page(request, repo, project_id, operator, status_code=200, photos=(), shown=0, **context):
    project = repo.get_project(project_id)
    if project is None:
        raise PageNotFound()
    context.setdefault("sheets", None)
    slots = _slots(project_id, list(photos))
    keys = [s["key"] for s in slots]
    return page(
        request,
        "test_mode.html",
        status_code=status_code,
        operator=operator,
        role=repo.member_role(project_id, operator.id),
        project=project,
        slots=slots,
        photo_count=len(photos),
        selected=str(shown) if str(shown) in keys else keys[0],
        inspectors=inspectors.list_active(),
        PHOTO_TYPES=PHOTO_TYPES,
        MAX_PHOTOS=scratch.MAX_PHOTOS,
        **context,
    )


def _photo(filename, photo_type, reading, lines, rows, picture, thumbnail) -> dict:
    """One photo as the page carries it between steps."""
    return {
        "filename": filename,
        "photo_type": normalise_photo_type(photo_type),
        "reading": reading,
        "lines": lines,
        "rows": rows,
        "picture": picture,
        "thumbnail": thumbnail,
    }


def _slots(project_id: str, photos: list) -> list:
    """The photos in the strip, as on a joint's page: each photo once, then a
    small empty slot for each type none of them is."""
    slots = []
    for i, p in enumerate(photos):
        reading, rows = p["reading"], p["rows"]
        warnings = list(reading.get("warnings") or [])
        n = len(warnings) + sum(len(r["warnings"]) for r in rows)
        label = p["photo_type"] or "Unknown"
        slots.append(
            {
                "key": str(i),
                "label": label,
                "state": "read",
                "mark": ("warn", str(n)) if n else ("ok", "✓"),
                "title": f"{p['filename']}: {n} warning{'s' if n != 1 else ''}"
                if n
                else p["filename"],
                "thumb": f"data:image/jpeg;base64,{p['thumbnail'] or p['picture']}"
                if p["picture"]
                else None,
                "full": f"data:image/jpeg;base64,{p['picture']}" if p["picture"] else None,
                "filename": p["filename"],
                "photo_type": p["photo_type"],
                "prefix": str(i),
                "details": reading,
                "rows": rows,
                "warnings": warnings,
                "preview_url": f"{_base(project_id)}/preview?type={quote(label)}",
                "photo": p,
            }
        )
    present = {p["photo_type"] for p in photos}
    for ptype in PHOTO_TYPES:
        if ptype not in present:
            slots.append(
                {
                    "key": f"missing-{ptype}",
                    "label": ptype,
                    "state": "missing",
                    "mark": None,
                    "title": f"No {ptype} photo",
                    "thumb": None,
                    "full": None,
                    "filename": None,
                    "prefix": None,
                    "rows": [],
                    "warnings": [],
                    "empty_text": f"No {ptype} photo read."
                    if photos
                    else "Choose this joint's photos and read them; they appear here.",
                }
            )
    return slots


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
    shown = [
        _photo(
            p.filename,
            p.photo_type,
            p.reading,
            [f.get("raw_text") or "" for f in p.reading.get("findings") or []],
            p.rows,
            base64.b64encode(p.picture).decode("ascii"),
            base64.b64encode(p.thumbnail).decode("ascii"),
        )
        for p in read
    ]
    label = next((p.reading.get("joint_number") for p in read if p.reading.get("joint_number")), "")
    return _page(request, repo, project_id, operator, photos=shown, label=label or "TEST")


@router.post("/projects/{project_id}/test-mode/preview")
def preview(
    project_id: str,
    type: str | None = None,
    lines: list[str] = Form(default=[]),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    """What the lines being typed would mean, as on a joint's page."""
    require_page_role(repo, project_id, operator, "editor")
    project = repo.get_project(project_id)
    if project is None:
        raise PageNotFound()
    return JSONResponse(preview_lines(lines, normalise_photo_type(type), project.riser_model, []))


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
    photos, edited = [], []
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
        photo_type = str(form.get(f"{i}::new_type") or "")
        lines = [line for value in form.getlist(f"{i}::lines") for line in str(value).splitlines()]
        details = {k: str(form.get(f"{i}::{k}") or "") for k in DETAILS if f"{i}::{k}" in form}
        edited.append(
            {"photo_type": photo_type, "reading": reading, "lines": lines, "details": details}
        )
        try:
            # Shown as the editor left it; a detail that is not right is
            # named when the sheets are built.
            reading = scratch.with_details(reading, details)
        except ValueError:
            pass
        rows = scratch.explain_lines(project.riser_model, photo_type, reading, lines)
        photos.append(
            _photo(
                str(form.get(f"{i}::filename") or ""),
                photo_type,
                reading,
                lines,
                rows,
                str(form.get(f"{i}::picture") or ""),
                str(form.get(f"{i}::thumbnail") or ""),
            )
        )
    label = str(form.get("label") or "TEST")
    shown = str(form.get("shown") or "0")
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
            photos=photos,
            shown=shown,
            label=label,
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
        photos=photos,
        shown=shown,
        label=label,
        sheets=sheets,
        archive=archive,
        notes=built.notes,
    )
