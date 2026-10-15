"""The joint review page: photos, findings, corrections, sheets, history.

The main work surface, after the old application's Review tab: look at the
photos, check what was read off them, correct it, see the sheets that come
out. Every rule is the service layer's; this module only arranges it.
"""

from __future__ import annotations

import re
from typing import Optional
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from .. import service
from ..auth import Operator
from ..deps import get_drive, get_repository
from ..repository import Repository
from . import images
from .pages import (PageNotFound, _member, natural_key, page, same_origin,
                    templates, web_operator)
from .xlsx_grid import xlsx_grid_html

router = APIRouter(include_in_schema=False)

ANGLES = ("BOX", "PIN", "RH BOX", "RH PIN")
SHEETS = ("BOX", "PIN", "MAIN_TUBE")
XLSX_MIME = ("application/vnd.openxmlformats-officedocument"
             ".spreadsheetml.sheet")


def joint_url(project_id: str, short_number: str, **query) -> str:
    url = f"/projects/{project_id}/joints/{quote(short_number, safe='')}"
    query = {k: v for k, v in query.items() if v}
    return f"{url}?{urlencode(query)}" if query else url


# Pages link to joints from several templates.
templates.env.globals["joint_url"] = joint_url


def _find_joint(repo, project_id, short_number):
    joint = repo.find_joint(project_id, short_number)
    if joint is None:
        raise PageNotFound()
    return joint


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

@router.get("/projects/{project_id}/joints/{short_number}", response_class=HTMLResponse)
def joint_page(request: Request, project_id: str, short_number: str,
               angle: Optional[str] = None, tab: str = "review",
               notice: Optional[str] = None, error: Optional[str] = None,
               operator: Operator = Depends(web_operator),
               repo: Repository = Depends(get_repository)):
    role = _member(repo, project_id, operator, "viewer")
    try:
        data = service.joint_review(repo, project_id, short_number, operator.id)
    except service.JointNotFound:
        raise PageNotFound()

    history = None
    if tab == "history":
        history = service.joint_history(repo, project_id, short_number, operator.id)

    read = [a["type"] for a in data["angles"] if a["extraction"]]
    selected = service.normalise_photo_type(angle) or (read[0] if read else "BOX")
    rail = sorted(data["queue"], key=lambda r: natural_key(r["short_number"]))
    return page(request, "joint.html", operator=operator, role=role,
                can_edit=service.role_allows(role, "editor"),
                project=data["project"], joint=data["joint"], row=data["row"],
                angles=data["angles"], unplaced=data["unplaced"],
                sheets=data["sheets"], claim=data["claim"], rail=rail,
                selected=selected, tab=tab if tab == "history" else "review",
                history=history, notice=notice, error=error,
                joint_url=joint_url, SHEETS=SHEETS)


# ---------------------------------------------------------------------------
# Photos and sheets
# ---------------------------------------------------------------------------

@router.get("/projects/{project_id}/photos/{photo_id}")
def photo(request: Request, project_id: str, photo_id: str, size: str = "thumb",
          operator: Operator = Depends(web_operator),
          repo: Repository = Depends(get_repository), drive=Depends(get_drive)):
    _member(repo, project_id, operator, "viewer")
    found = repo.get_photo(photo_id)
    joint = repo.get_joint(found.joint_id) if found else None
    # A photo is only ever shown inside its own project: an id from another
    # project answers exactly like an id that does not exist.
    if (joint is None or joint.project_id != project_id
            or not found.drive_file_id or size not in images.SIZES):
        raise PageNotFound()

    version = repo.get_photo_drive_version(found.id)
    etag = f'"{version}-{size}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304)
    return Response(images.photo_bytes(drive, found, version, size),
                    media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400",
                             "ETag": etag})


def _current_sheet(repo, project_id, short_number, sheet_type):
    joint = _find_joint(repo, project_id, short_number)
    sheet = service.current_sheets(repo, joint.id).get(sheet_type)
    if sheet is None or not sheet.drive_file_id:
        raise PageNotFound()
    return sheet


@router.get("/projects/{project_id}/joints/{short_number}/sheets/{sheet_type}",
            response_class=HTMLResponse)
def sheet_preview(request: Request, project_id: str, short_number: str,
                  sheet_type: str, operator: Operator = Depends(web_operator),
                  repo: Repository = Depends(get_repository),
                  drive=Depends(get_drive)):
    _member(repo, project_id, operator, "viewer")
    sheet = _current_sheet(repo, project_id, short_number, sheet_type)
    content, intact = images.sheet_bytes(drive, sheet)
    return page(request, "_sheet_preview.html", sheet=sheet, intact=intact,
                grid=xlsx_grid_html(content),
                download=f"{joint_url(project_id, short_number)}/sheets/{sheet_type}/download")


@router.get("/projects/{project_id}/joints/{short_number}/sheets/{sheet_type}/download")
def sheet_download(project_id: str, short_number: str, sheet_type: str,
                   operator: Operator = Depends(web_operator),
                   repo: Repository = Depends(get_repository),
                   drive=Depends(get_drive)):
    _member(repo, project_id, operator, "viewer")
    sheet = _current_sheet(repo, project_id, short_number, sheet_type)
    content, _ = images.sheet_bytes(drive, sheet)
    filename = re.sub(r"[^A-Za-z0-9._-]", "_", f"{sheet_type}_{short_number}.xlsx")
    return Response(content, media_type=XLSX_MIME,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ---------------------------------------------------------------------------
# Corrections
# ---------------------------------------------------------------------------

@router.post("/projects/{project_id}/joints/{short_number}/findings/{photo_type}")
def save_corrections(project_id: str, short_number: str, photo_type: str,
                     lines: list[str] = Form(default=[]),
                     expected: str = Form(...),
                     operator: Operator = Depends(web_operator),
                     repo: Repository = Depends(get_repository),
                     drive=Depends(get_drive), _=Depends(same_origin)):
    _member(repo, project_id, operator, "editor")
    angle = service.normalise_photo_type(photo_type)
    try:
        record, generation = service.correct_findings(
            repo, project_id, short_number, photo_type, lines, expected,
            operator.id, drive=drive)
    except service.JointNotFound:
        raise PageNotFound()
    except (service.StaleEdit, ValueError) as e:
        return RedirectResponse(joint_url(project_id, short_number, angle=angle,
                                          error=str(e)), status_code=303)

    if record is None:
        notice = "Nothing changed, so nothing was saved."
    elif generation is not None and generation.written:
        notice = f"Saved {angle} as version {record.version}. Sheets rebuilt."
    elif generation is not None:
        notice = (f"Saved {angle} as version {record.version}, but the sheets "
                  f"could not be rebuilt: {'; '.join(generation.errors)}")
    else:
        notice = (f"Saved {angle} as version {record.version}. Sheets are built "
                  f"once all four angles are read.")
    return RedirectResponse(joint_url(project_id, short_number, angle=angle,
                                      notice=notice), status_code=303)


@router.post("/projects/{project_id}/joints/{short_number}/findings/{photo_type}/preview")
def preview_corrections(project_id: str, short_number: str, photo_type: str,
                        lines: list[str] = Form(default=[]),
                        operator: Operator = Depends(web_operator),
                        repo: Repository = Depends(get_repository),
                        _=Depends(same_origin)):
    """What the lines being typed would mean. Changes nothing."""
    _member(repo, project_id, operator, "editor")
    project = repo.get_project(project_id)
    joint = _find_joint(repo, project_id, short_number)
    angle = service.normalise_photo_type(photo_type)
    current = repo.latest_extractions(joint.id).get(angle)
    existing = (current.findings.get("findings") or []) if current else []
    return JSONResponse(service.preview_lines(lines, angle, project.riser_model,
                                              existing))


# ---------------------------------------------------------------------------
# Claims
# ---------------------------------------------------------------------------

@router.post("/projects/{project_id}/joints/{short_number}/claim")
def claim(project_id: str, short_number: str,
          operator: Operator = Depends(web_operator),
          repo: Repository = Depends(get_repository), _=Depends(same_origin)):
    _member(repo, project_id, operator, "editor")
    _find_joint(repo, project_id, short_number)
    result = service.claim_joint(repo, project_id, short_number, operator.id)
    notice = ("You are working on this joint." if result["granted"]
              else "Someone else is already working on this joint.")
    return RedirectResponse(joint_url(project_id, short_number, notice=notice),
                            status_code=303)


@router.post("/projects/{project_id}/joints/{short_number}/release")
def release(project_id: str, short_number: str,
            operator: Operator = Depends(web_operator),
            repo: Repository = Depends(get_repository), _=Depends(same_origin)):
    _member(repo, project_id, operator, "editor")
    _find_joint(repo, project_id, short_number)
    service.release_joint(repo, project_id, short_number, operator.id)
    return RedirectResponse(joint_url(project_id, short_number,
                                      notice="Released."), status_code=303)
