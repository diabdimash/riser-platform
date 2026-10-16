"""The joint review page: photos, their details and findings, sheets, history.

The main work surface. Every rule is the service layer's; this module only
arranges it and turns each refusal into a sentence the operator can act on.
Every action is a plain form the server checks in full, so the page works —
and refuses correctly — even if its script fails to load.
"""

from __future__ import annotations

import re
from typing import Optional
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from lib.vision import VisionExtractorError

from .. import service
from ..auth import Operator
from ..deps import get_drive, get_extractor, get_repository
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


def same_joint(painted: str, folder: str) -> bool:
    """Whether the number painted on the steel names the folder's joint.

    Spaces, dashes and case are how people write, not what they mean:
    "PAR 117" on the photo is joint PAR-117. A letter suffix is a different
    joint (PAR-101 is not PAR-101B), and a bare number matches the folder's
    number ("117" for PAR-117), which is how inspectors often paint it.
    """
    def norm(text):
        return re.sub(r"[^A-Z0-9]", "", (text or "").upper())
    a, b = norm(painted), norm(folder)
    if a == b:
        return True
    digits = re.sub(r"^[A-Z]+", "", b)
    return a.isdigit() and a == digits


# Pages link to joints from several templates.
templates.env.globals["joint_url"] = joint_url
templates.env.globals["same_joint"] = same_joint


def _find_joint(repo, project_id, short_number):
    joint = repo.find_joint(project_id, short_number)
    if joint is None:
        raise PageNotFound()
    return joint


def _back(project_id, short_number, shown_type=None, notice=None, error=None, tab=None):
    return RedirectResponse(joint_url(project_id, short_number, type=shown_type, tab=tab,
                                      notice=notice, error=error), status_code=303)


def _rebuilt(generation) -> str:
    if generation is None:
        return "Sheets are built once all four photo types are read."
    if generation.written:
        return "Sheets rebuilt."
    return "The sheets could not be rebuilt: " + "; ".join(generation.errors)


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

@router.get("/projects/{project_id}/joints/{short_number}", response_class=HTMLResponse)
def joint_page(request: Request, project_id: str, short_number: str,
               shown: Optional[str] = Query(None, alias="type"), tab: str = "review",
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
        people = {v.get("operator_id") for v in history["findings_versions"]}
        people |= {e.get("operator_id") for e in history["events"]}
        people |= {u.get("uploaded_by") for u in history["merit_uploads"]}
        history["emails"] = repo.emails_for([p for p in people if p])
        current = {a["extraction"].id for a in data["angles"] if a["extraction"]}
        ids = {e.id: e for e in repo.extraction_history(data["joint"].id)}
        for v in history["findings_versions"]:
            match = next((e for e in ids.values() if e.photo_id == v["photo_id"]
                          and e.version == v["version"]), None)
            v["id"] = match.id if match else None
            v["current"] = v["id"] in current

    rail = sorted(data["queue"], key=lambda r: natural_key(r["short_number"]))
    names = [r["short_number"] for r in rail]
    here = names.index(short_number)
    read = [a["type"] for a in data["angles"] if a["extraction"]]
    selected = service.normalise_photo_type(shown) or (read[0] if read else "BOX")
    claim = data["claim"]
    claimed_by = None
    if claim:
        claimed_by = ("you" if claim["operator_id"] == operator.id
                      else repo.emails_for([claim["operator_id"]]).get(
                          claim["operator_id"], "someone else"))
    can_edit = service.role_allows(role, "editor") and not data["locked"]
    return page(request, "joint.html", operator=operator, role=role,
                can_edit=can_edit, locked=data["locked"],
                project=data["project"], joint=data["joint"], row=data["row"],
                angles=data["angles"], unplaced=data["unplaced"],
                sheets=data["sheets"], sheets_stale=data["sheets_stale"],
                claim=claim, claimed_by=claimed_by, next_step=data["next_step"],
                inspectors=data["inspectors"], rail=rail, selected=selected,
                prev_joint=names[here - 1] if here > 0 else None,
                next_joint=names[here + 1] if here + 1 < len(names) else None,
                position=here + 1, joint_count=len(names),
                tab=tab if tab == "history" else "review", history=history,
                notice=notice, error=error, joint_url=joint_url,
                SHEETS=SHEETS, ANGLES=ANGLES)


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
    try:
        content = images.photo_bytes(drive, found, version, size)
    except Exception:
        # Drive unreachable, or the file is gone: say so in the image slot
        # rather than leaving a broken-image icon.
        return Response(images.unavailable_svg(), media_type="image/svg+xml",
                        headers={"Cache-Control": "no-store"})
    return Response(content, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400", "ETag": etag})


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
    try:
        grid, intact = images.sheet_grid(drive, sheet, xlsx_grid_html)
    except Exception:
        return HTMLResponse('<p class="alert">The sheet could not be fetched from '
                            'Drive just now. Try again in a moment.</p>')
    return page(request, "_sheet_preview.html", sheet=sheet, intact=intact,
                grid=grid,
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
# Changing the record
# ---------------------------------------------------------------------------

# Field names on the joint form carry the photo type they belong to:
# "BOX::lines", "RH PIN::expected" and so on.
FIELD_SEP = "::"
DETAIL_FIELDS = (("photo_type", "new_type"), ("joint_number", "joint_number"),
                 ("rfid_present", "rfid_present"), ("signature", "signature"))


@router.post("/projects/{project_id}/joints/{short_number}/save")
async def save_joint(request: Request, project_id: str, short_number: str,
                     operator: Operator = Depends(web_operator),
                     repo: Repository = Depends(get_repository),
                     drive=Depends(get_drive), _=Depends(same_origin)):
    """One save for the whole joint: every photo that changed, or none."""
    _member(repo, project_id, operator, "editor")
    form = await request.form()
    edits = {}
    for ptype in ANGLES:
        expected = form.get(f"{ptype}{FIELD_SEP}expected")
        if expected is None:
            continue                       # this type had no form on the page
        edits[ptype] = {
            "expected": expected,
            "lines": form.getlist(f"{ptype}{FIELD_SEP}lines"),
            "details": {key: form.get(f"{ptype}{FIELD_SEP}{field}")
                        for key, field in DETAIL_FIELDS
                        if form.get(f"{ptype}{FIELD_SEP}{field}") is not None},
        }
    shown = form.get("shown_type")
    if not edits:
        return _back(project_id, short_number, shown, error="There was nothing to save.")

    from starlette.concurrency import run_in_threadpool
    try:
        result = await run_in_threadpool(service.correct_joint, repo, project_id,
                                         short_number, edits, operator.id, drive=drive)
    except service.JointNotFound:
        raise PageNotFound()
    except (service.StaleEdit, service.JointLocked, ValueError) as e:
        return _back(project_id, short_number, shown, error=str(e))

    # The edit is done: let others see the joint is free again.
    await run_in_threadpool(service.release_joint, repo, project_id,
                            short_number, operator.id)
    saved = result["saved"]
    if not saved:
        return _back(project_id, short_number, shown,
                     notice="Nothing had changed, so nothing was saved.")
    parts = []
    for item in saved:
        if item["new_type"] != item["type"]:
            parts.append(f"{item['type']} is now {item['new_type']} (version {item['version']})")
        else:
            parts.append(f"{item['type']} (version {item['version']})")
    notice = "Saved " + ", ".join(parts) + ". " + _rebuilt(result["generation"])
    if result["displaced"]:
        notice += " A photo that already had that type is now under Other photos — check its type."
    moved_to = next((i["new_type"] for i in saved if i["type"] == shown), shown)
    return _back(project_id, short_number, moved_to, notice=notice)


@router.post("/projects/{project_id}/joints/{short_number}/findings/{photo_type}/preview")
def preview_findings(project_id: str, short_number: str, photo_type: str,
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


@router.post("/projects/{project_id}/joints/{short_number}/photos/{photo_id}/reread")
def reread(project_id: str, short_number: str, photo_id: str,
           rotation: int = Form(0), shown_type: Optional[str] = Form(None),
           operator: Operator = Depends(web_operator),
           repo: Repository = Depends(get_repository),
           drive=Depends(get_drive), extractor=Depends(get_extractor),
           _=Depends(same_origin)):
    _member(repo, project_id, operator, "editor")
    try:
        result = service.reread_photo(repo, drive, extractor, project_id,
                                      short_number, photo_id, operator.id,
                                      rotation=rotation)
    except service.JointNotFound:
        raise PageNotFound()
    except (service.JointLocked, ValueError) as e:
        return _back(project_id, short_number, shown_type, error=str(e))
    except VisionExtractorError as e:
        return _back(project_id, short_number, shown_type,
                     error=f"The vision model could not read the photo: {e}")
    record = result["record"]
    landed = service.normalise_photo_type(record.photo_type)
    where = f"as {landed}" if landed else "but its type could not be told; set it under Other photos"
    return _back(project_id, short_number, landed or shown_type,
                 notice=f"Photo read again {where} (version {record.version}). "
                        + _rebuilt(result["generation"]))


@router.post("/projects/{project_id}/joints/{short_number}/photos/{photo_id}/type")
def set_type(project_id: str, short_number: str, photo_id: str,
             photo_type: str = Form(...),
              operator: Operator = Depends(web_operator),
              repo: Repository = Depends(get_repository),
              drive=Depends(get_drive), _=Depends(same_origin)):
    _member(repo, project_id, operator, "editor")
    try:
        result = service.assign_angle(repo, project_id, short_number, photo_id,
                                      photo_type, operator.id, drive=drive)
    except service.JointNotFound:
        raise PageNotFound()
    except (service.JointLocked, ValueError) as e:
        return _back(project_id, short_number, error=str(e))
    landed = service.normalise_photo_type(result["record"].photo_type)
    notice = f"Photo set as {landed}. {_rebuilt(result['generation'])}"
    if result["displaced"]:
        notice += f" The photo that was {landed} is now under Other photos."
    return _back(project_id, short_number, landed, notice=notice)


@router.post("/projects/{project_id}/joints/{short_number}/rebuild")
def rebuild(project_id: str, short_number: str, shown_type: Optional[str] = Form(None),
            operator: Operator = Depends(web_operator),
            repo: Repository = Depends(get_repository),
            drive=Depends(get_drive), _=Depends(same_origin)):
    _member(repo, project_id, operator, "editor")
    try:
        generation = service.rebuild_sheets(repo, project_id, short_number,
                                            operator.id, drive=drive)
    except service.JointNotFound:
        raise PageNotFound()
    except (service.JointLocked, ValueError) as e:
        return _back(project_id, short_number, shown_type, error=str(e))
    return _back(project_id, short_number, shown_type, notice=_rebuilt(generation))


@router.post("/projects/{project_id}/joints/{short_number}/restore/{extraction_id}")
def restore(project_id: str, short_number: str, extraction_id: str,
            operator: Operator = Depends(web_operator),
            repo: Repository = Depends(get_repository),
            drive=Depends(get_drive), _=Depends(same_origin)):
    _member(repo, project_id, operator, "editor")
    try:
        result = service.restore_version(repo, project_id, short_number,
                                         extraction_id, operator.id, drive=drive)
    except service.JointNotFound:
        raise PageNotFound()
    except (service.JointLocked, ValueError) as e:
        return _back(project_id, short_number, tab="history", error=str(e))
    if result["record"] is None:
        return _back(project_id, short_number, tab="history",
                     notice="That version is already the current one.")
    return _back(project_id, short_number, tab="history",
                 notice=f"Restored as version {result['record'].version}. "
                        + _rebuilt(result["generation"]))


# ---------------------------------------------------------------------------
# Drive, checked when the page opens
# ---------------------------------------------------------------------------

@router.post("/projects/{project_id}/joints/{short_number}/drive-check")
def drive_check(project_id: str, short_number: str,
                operator: Operator = Depends(web_operator),
                repo: Repository = Depends(get_repository),
                drive=Depends(get_drive), _=Depends(same_origin)):
    """Asked by the page as soon as it opens. Records what Drive holds now."""
    _member(repo, project_id, operator, "viewer")
    try:
        found = service.check_joint_drive(repo, drive, project_id, short_number,
                                          operator.id)
    except service.JointNotFound:
        raise PageNotFound()
    except Exception as e:
        return JSONResponse({"ok": False, "error": f"Drive could not be checked: {e}"})
    return JSONResponse({"ok": True, "found_folder": found.found_folder,
                         "changed": found.changed,
                         "discovered": found.photos_discovered,
                         "replaced": found.photos_replaced,
                         "removed": found.photos_removed,
                         "unread": found.unread})


@router.post("/projects/{project_id}/joints/{short_number}/read-new")
def read_new(project_id: str, short_number: str,
             shown_type: Optional[str] = Form(None),
             operator: Operator = Depends(web_operator),
             repo: Repository = Depends(get_repository),
             drive=Depends(get_drive), extractor=Depends(get_extractor),
             _=Depends(same_origin)):
    _member(repo, project_id, operator, "editor")
    try:
        result = service.read_new_photos(repo, drive, extractor, project_id,
                                         short_number, operator.id)
    except service.JointNotFound:
        raise PageNotFound()
    except (service.JointLocked, ValueError) as e:
        return _back(project_id, short_number, shown_type, error=str(e))
    if not result["read"] and not result["failed"]:
        return _back(project_id, short_number, shown_type,
                     notice="Every photo was already read.")
    notice = f"Read {len(result['read'])} photo(s). " + _rebuilt(result["generation"])
    if result["failed"]:
        return _back(project_id, short_number, shown_type, notice=notice,
                     error="Could not read: " + "; ".join(result["failed"]))
    return _back(project_id, short_number, shown_type, notice=notice)


# ---------------------------------------------------------------------------
# Claims: taken by the page itself on the first edit, released on save,
# discard or leaving. The page calls these in the background; called as a
# plain form they answer with a redirect like everything else.
# ---------------------------------------------------------------------------

def _from_script(request: Request) -> bool:
    return request.headers.get("x-requested-with") == "fetch"


@router.post("/projects/{project_id}/joints/{short_number}/claim")
def claim(request: Request, project_id: str, short_number: str,
          operator: Operator = Depends(web_operator),
          repo: Repository = Depends(get_repository), _=Depends(same_origin)):
    _member(repo, project_id, operator, "editor")
    _find_joint(repo, project_id, short_number)
    try:
        result = service.claim_joint(repo, project_id, short_number, operator.id)
    except service.JointLocked as e:
        return JSONResponse({"granted": False, "error": str(e)})
    holder = result["claim"]["operator_id"]
    if _from_script(request):
        return JSONResponse({
            "granted": result["granted"],
            "held_by": None if result["granted"] else
            repo.emails_for([holder]).get(holder, "someone else")})
    notice = ("You are working on this joint." if result["granted"]
              else "Someone else is already working on this joint.")
    return _back(project_id, short_number, notice=notice)


@router.post("/projects/{project_id}/joints/{short_number}/release")
def release(request: Request, project_id: str, short_number: str,
            operator: Operator = Depends(web_operator),
            repo: Repository = Depends(get_repository), _=Depends(same_origin)):
    _member(repo, project_id, operator, "editor")
    _find_joint(repo, project_id, short_number)
    service.release_joint(repo, project_id, short_number, operator.id)
    if _from_script(request):
        return Response(status_code=204)
    return _back(project_id, short_number, notice="Released.")
