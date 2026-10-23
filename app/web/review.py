"""The joint review page: photos, their details and findings, sheets, history.

The main work surface. Every rule is the core's; this module only
arranges it and turns each refusal into a sentence the operator can act on.
Every action is a plain form the server checks in full, so the page works —
and refuses correctly — even if its script fails to load.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from lib.vision import VisionExtractorError

from .. import merit, notices, projects
from ..access import Operator, role_allows
from ..deps import get_drive, get_extractor, get_merit, get_repository
from ..drive_sync import check_joint_drive
from ..inspection.choice import choose_photo
from ..inspection.corrections import (
    assign_type,
    correct_joint,
    keep_findings,
    restore_version,
)
from ..inspection.extraction import read_all_photos, read_new_photos, reread_photo
from ..inspection.findings import preview_lines
from ..inspection.joint import (
    INSPECTION_SHEETS,
    PHOTO_TYPES,
    JointLocked,
    JointNotFound,
    JointRecord,
    StaleEdit,
    natural_key,
    normalise_photo_type,
)
from ..inspection.review import claim_joint, joint_review, release_joint
from ..inspection.sheets import rebuild_sheets
from ..inspection.timeline import joint_timeline, short_time
from ..repository import Repository
from . import images
from .pages import (
    PageNotFound,
    joint_url,
    page,
    require_page_role,
    same_origin,
    web_operator,
)
from .sheet_view import sheet_view_html
from .xlsx_grid import xlsx_grid_html

router = APIRouter(include_in_schema=False)

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _find_joint(repo, project_id, short_number):
    joint = repo.find_joint(project_id, short_number)
    if joint is None:
        raise PageNotFound()
    return joint


def _back(project_id, short_number, shown_type=None, notice=None, error=None, tab=None):
    return RedirectResponse(
        joint_url(project_id, short_number, type=shown_type, tab=tab, notice=notice, error=error),
        status_code=303,
    )


def next_step(row: dict) -> str:
    """One sentence on what this joint is waiting for."""
    status = row["status"]
    if status == "uploaded":
        return "Uploaded to Merit. The record is locked."
    if status == "upload_failed":
        return "The Merit upload failed. See History for what is in Merit."
    if status == "upload_pending":
        return "An upload is in progress, or never reported back."
    if status == "photo_replaced":
        return (
            "A photo was replaced in Drive after it was read. Its findings are from the "
            "photo that was there before: read it again, or keep them, then approve."
        )
    if status == "approved":
        return "Approved. It will be uploaded to Merit."
    if status == "sheets_ready":
        if row["warning_count"]:
            return (
                f"Check the {row['warning_count']} warning(s) against the "
                f"photos, correct anything wrong, then approve."
            )
        return "No warnings. Check the sheets, then approve."
    missing = [t for t in PHOTO_TYPES if t not in row["photo_types"]]
    if status in ("read", "reading") and row["photos_read"] == row["photos"]:
        return (
            "Every photo is read, but none is marked "
            + ", ".join(missing)
            + ". Check each photo's type."
        )
    if status in ("found", "reading"):
        return "Photos waiting to be read: on the next automatic pass, or Process now."
    return "No photos in this joint's Drive folder yet."


def _rebuilt(generation) -> str:
    if generation is None:
        return "Sheets are built once all four photo types are read."
    if generation.written:
        return "Sheets rebuilt."
    return "The sheets could not be rebuilt: " + "; ".join(generation.errors)


# Words that say which detail of a photo a warning is about.
FIELD_WORDS = (
    ("signature", ("inspector", "signature", "initials")),
    ("rfid_present", ("rfid",)),
    ("joint_number", ("joint number", "joint #", "joint no")),
)
# "B finding contains ...": the component a warning names by its code.
FINDING_CODE = re.compile(r"\b([A-Z]{1,3}\d?)\s+finding\b")


def place_warnings(warnings: list, rows: list) -> tuple:
    """A photo's own warnings, each put where it belongs.

    ``(general, by_field, by_row)``: the ones about a detail (inspector,
    RFID, joint number) go under that field, the ones naming a finding under
    that finding, and only the rest are about the photo as a whole. Where a
    warning is shown changes nothing about it: it still counts.
    """
    general: list = []
    by_field: dict = {}
    by_row: dict = {}
    for warning in warnings:
        text = str(warning)
        lowered = text.lower()
        field = next((f for f, words in FIELD_WORDS if any(w in lowered for w in words)), None)
        if field:
            by_field.setdefault(field, []).append(text)
            continue
        row = _finding_named(text, rows)
        if row is not None:
            by_row.setdefault(row, []).append(text)
        else:
            general.append(text)
    return general, by_field, by_row


def _finding_named(text: str, rows: list):
    """The index of the finding a warning names, if it names one."""
    codes = set(FINDING_CODE.findall(text))
    for i, row in enumerate(rows):
        raw = (row.get("raw_text") or "").strip()
        prefix = raw.split("-")[0].strip()
        if codes & {row.get("component") or "", prefix}:
            return i
        if raw and raw in text:
            return i
    lowered = text.lower()
    for i, row in enumerate(rows):
        name = (row.get("component_name") or "").lower()
        if len(name) > 3 and name in lowered:
            return i
    return None


def with_placed_warnings(slot: dict) -> dict:
    """The slot with its photo warnings put under the fields and findings
    they are about; ``warnings`` keeps only the general ones."""
    general, by_field, by_row = place_warnings(slot["warnings"], slot["rows"])
    rows = [{**row, "photo_warnings": by_row.get(i, [])} for i, row in enumerate(slot["rows"])]
    return {**slot, "warnings": general, "field_warnings": by_field, "rows": rows}


def _caption(a: dict) -> tuple:
    """A read photo's word in the strip: its most pressing fact."""

    def plural(n, word):
        return f"{n} {word}{'s' if n != 1 else ''}"

    if (a.get("change") or {}).get("kind") == "replaced":
        return ("replaced", "replaced in Drive")
    if a["warning_count"]:
        return ("warn", plural(a["warning_count"], "warning"))
    if a["extraction"].source == "operator":
        return ("edit", "corrected")
    return ("ok", plural(len(a["rows"]), "finding"))


def photo_slots(project_id: str, base: str, types: list, unplaced: list) -> list:
    """Every photo in the joint's folder once, for the strip above the viewer.

    The photos found under one of the four types first, in type order. Then
    each photo not shown under a type: its type not known yet, or a second
    photo of a type already taken. A type with no photo has no slot: the
    joint's next step says what is missing.
    """

    def src(photo, size):
        if not photo.drive_file_id:
            return None
        return f"/projects/{project_id}/photos/{photo.id}?size={size}&v={photo.drive_version or ''}"

    slots: list[dict] = []
    for a in types:
        photo, rec, ptype = a["photo"], a["extraction"], a["type"]
        if photo is None:
            continue
        change = a.get("change") or None
        state, caption = ("unread", ("off", "not read")) if rec is None else ("read", _caption(a))
        slots.append(
            {
                "key": ptype,
                "label": ptype,
                "state": state,
                "caption": caption,
                "thumb": src(photo, "thumb"),
                "full": src(photo, "full"),
                "filename": photo.filename,
                "photo": photo,
                "photo_type": ptype,
                "prefix": ptype if rec else None,
                "extraction": rec,
                "details": rec.findings if rec else None,
                "rows": a["rows"],
                "warnings": a["warnings"],
                "change": change,
                "preview_url": f"{base}/findings/{quote(ptype)}/preview",
            }
        )
        slots[-1] = with_placed_warnings(slots[-1])
    for u in unplaced:
        photo = u["photo"]
        if not u["read"]:
            caption = ("off", "not read")
        elif photo.set_aside:
            caption = ("off", "set aside")
        elif photo.type:
            caption = ("off", f"second {photo.type}")
        else:
            caption = ("off", "type unknown")
        slots.append(
            {
                "key": f"photo-{photo.id}",
                "label": photo.type or "Unknown",
                "state": "other",
                "caption": caption,
                "thumb": src(photo, "thumb"),
                "full": src(photo, "full"),
                "filename": photo.filename,
                "photo": photo,
                "photo_type": photo.type,
                "prefix": None,
                "read": u["read"],
                "rows": [],
                "warnings": [],
            }
        )
    return slots


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------


_LEVELS = ("crit", "warn", "info")


def _item(level, lead, text="", detail="", action=None) -> dict:
    """One line of the joint page's attention panel. ``action`` names what
    the line's button does; the template draws it."""
    return {"level": level, "lead": lead, "text": text, "detail": detail, "action": action}


def _attention(data, gate, role, can_edit, rename_waiting, rename_done, fresh, when) -> list:
    """Everything the joint page has to say, in one list, most urgent first.

    crit: the joint cannot be trusted as it stands (folder gone, Merit
    refused). warn: a person has something to do. info: what happened.
    """
    record, joint = data["record"], data["joint"]
    items = [
        *_folder_items(joint, role),
        *_photo_items(data, record, gate, can_edit),
        *_rename_items(joint, rename_waiting, rename_done),
        *_sheet_items(joint, record, can_edit),
        *_visit_items(joint, fresh, when, rename_waiting),
        *_access_items(data["locked"], role, can_edit),
    ]
    return sorted(items, key=lambda i: _LEVELS.index(i["level"]))


def _folder_items(joint, role) -> list:
    if not joint.folder_missing:
        return []
    return [
        _item(
            "crit",
            "Folder gone from Drive.",
            "Deleted, in the trash, or moved out of the project.",
            "Photos, findings and sheets are kept. Restore the folder in Drive and the joint "
            "picks it up again.",
            "remove" if role == "admin" else None,
        )
    ]


def _photo_items(data, record, gate, can_edit) -> list:
    items = []
    for ptype in record.duplicate_types:
        names = [p.filename for p in record.photos.values() if p.type == ptype and not p.set_aside]
        items.append(
            _item(
                "warn",
                f"Two photos read as {ptype}.",
                "Choose the one that counts.",
                " · ".join(names) + ". The sheets they feed wait.",
                "choose" if can_edit else None,
            )
        )
    if gate["replaced"]:
        types = record.replaced_types
        rebuilt = (
            f"Built from the earlier {' and '.join(types)} photo{'s' if len(types) > 1 else ''}: "
            "the sheets are rebuilt by themselves once read again or the findings are kept."
        )
        items.append(
            _item(
                "warn",
                "Photo replaced in Drive.",
                gate["replaced"],
                rebuilt if record.sheets else "",
            )
        )
    types = set(record.latest)
    for side, pair in (("box", ("BOX", "RH BOX")), ("pin", ("PIN", "RH PIN"))):
        present = [t for t in pair if t in types]
        if len(present) == 1:
            missing = next(t for t in pair if t not in types)
            items.append(
                _item(
                    "warn",
                    "Half a side read.",
                    f"{present[0]} is read but {missing} is not: a photo is missing or was misread.",
                    f"The {side} side's sheet waits for both.",
                )
            )
    untyped = sum(1 for u in data["unplaced"] if u["read"] and not u["photo"].type)
    if untyped:
        items.append(
            _item(
                "warn",
                "Photo type not found.",
                f"{untyped} photo{'s' if untyped != 1 else ''} read without a type.",
                "Open it in the strip and set its type.",
            )
        )
    return items


def _rename_items(joint, rename_waiting, rename_done) -> list:
    items = []
    short = joint.short_number
    if rename_waiting:
        to, reason = rename_waiting["to"], rename_waiting["reason"]
        if reason == "in_merit":
            serial = f" (serial {joint.serial_number})" if joint.serial_number else ""
            text = f"The folder is {to} in Drive; the joint keeps {short}, already in Merit."
            detail = (
                f"Nothing here changes what was sent{serial}. If the number was wrong, correct it "
                f"in Merit, then rename the folder back to {short}, or ask the office how to proceed."
            )
        elif reason == "taken":
            text = f"The folder is {to} in Drive, but {to} is another joint."
            detail = f"The joint keeps {short}. Rename one of the two folders so they differ."
        else:
            text = f"The folder is {to} in Drive; the joint keeps {short} until a person decides."
            detail = f"Rename the folder back to {short} if the number was right."
        items.append(_item("warn", "Rename waiting.", text, detail))
    if rename_done:
        if rename_done["serial_cleared"]:
            items.append(
                _item(
                    "warn",
                    "No serial number.",
                    f"The config file has none for {short}.",
                    "Add it to the config file before uploading to Merit.",
                )
            )
        to, frm = rename_done["serial_to"], rename_done["serial_from"]
        serial = f"Serial {frm or 'none'} → {to}, from the config file." if to and to != frm else ""
        items.append(_item("info", f"Renamed from {rename_done['from']} in Drive.", serial))
    return items


def _sheet_items(joint, record, can_edit) -> list:
    if not record.sheets_stale:
        return []
    old = next(
        (
            s.short_number
            for s in record.sheets.values()
            if s.short_number not in (None, joint.short_number)
        ),
        None,
    )
    rebuild = "rebuild" if can_edit and record.buildable_sheets else None
    if old:
        return [
            _item("warn", "Sheets show the old number.", f"They still show {old}.", "", rebuild)
        ]
    return [_item("warn", "Sheets out of date.", "Built from earlier findings.", "", rebuild)]


def _visit_items(joint, fresh, when, rename_waiting) -> list:
    # What a line of its own already says is not said again here.
    said = set()
    if joint.folder_missing:
        said.add("joint.folder_gone")
    if rename_waiting:
        said.add("joint.rename_held")
    news = [n for n in (fresh or {}).get("items") or [] if n["event"] not in said]
    if not news:
        return []
    fresh = {**fresh, "items": news}
    since = (
        f"Since you last opened {joint.short_number} ({when(fresh['seen_at'])}):"
        if fresh["seen_at"]
        else "Since you joined the project:"
    )
    level = "crit" if any(n["warn"] for n in fresh["items"]) else "info"
    text = "; ".join(n["sentence"] for n in fresh["items"]) + "."
    return [_item(level, since, text, "", "history")]


def _access_items(locked, role, can_edit) -> list:
    if locked:
        return [_item("info", "Uploaded to Merit.", "The record is locked and can only be viewed.")]
    if not can_edit and not role_allows(role, "editor"):
        return [
            _item("info", "View access.", "Ask a project admin for editor access to make changes.")
        ]
    return []


def _rename_notes(repo, joint, record) -> tuple:
    """``(waiting, done)``: what the joint page says about a folder rename.

    ``waiting``: the folder has another name in Drive and the joint did not
    follow (in Merit, or the number is another joint's). ``done``: a rename
    that went through and still asks something of a person: sheets that
    print the old number, or a serial the config file did not give.
    """
    audit = repo.audit_for(joint.id)
    waiting = None
    if joint.drive_folder_name and joint.drive_folder_name != joint.short_number:
        held = next(
            (
                e
                for e in reversed(audit)
                if e["event"] == "joint.rename_held"
                and (e["detail"] or {}).get("to") == joint.drive_folder_name
            ),
            None,
        )
        waiting = {
            "to": joint.drive_folder_name,
            "reason": ((held or {}).get("detail") or {}).get("reason"),
        }
    done = None
    renamed = next(
        (
            e
            for e in reversed(audit)
            if e["event"] == "joint.renamed" and (e["detail"] or {}).get("to") == joint.short_number
        ),
        None,
    )
    if renamed:
        d = renamed["detail"] or {}
        cleared = joint.serial_number is None and "serial_to" in d and d["serial_to"] is None
        if record.sheets_for_old_number or cleared:
            done = {
                "from": d.get("from"),
                "serial_from": d.get("serial_from"),
                "serial_to": d.get("serial_to"),
                "serial_cleared": cleared,
                "old_sheets": record.sheets_for_old_number,
            }
    return waiting, done


@router.get("/projects/{project_id}/joints/{short_number}", response_class=HTMLResponse)
def joint_page(
    request: Request,
    project_id: str,
    short_number: str,
    shown: str | None = Query(None, alias="type"),
    tab: str = "review",
    notice: str | None = None,
    error: str | None = None,
    new_since: str | None = None,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    merit_client=Depends(get_merit),
):
    role = require_page_role(repo, project_id, operator, "viewer")
    try:
        data = joint_review(repo, project_id, short_number, operator.id)
    except JointNotFound:
        # A link or bookmark from before the joint's folder was renamed.
        renamed = repo.joint_renamed_from(project_id, short_number)
        joint = repo.get_joint(renamed) if renamed else None
        if joint is None or joint.project_id != project_id:
            raise PageNotFound() from None
        query = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(joint_url(project_id, joint.short_number) + query, status_code=303)

    history = (
        joint_timeline(repo, project_id, short_number, operator.id) if tab == "history" else None
    )
    # Read only: building this page may be ahead of a click (prerendering).
    # The page says it was seen once it is actually shown, as of this moment.
    fresh = notices.for_joint(repo, operator.id, project_id, data["joint"].id)
    shown_at = datetime.now(UTC).isoformat()
    rename_waiting, rename_done = _rename_notes(repo, data["joint"], data["record"])
    old_sheet_number = next(
        (
            s.short_number
            for s in data["record"].sheets.values()
            if s.short_number not in (None, data["joint"].short_number)
        ),
        None,
    )
    new_moments = fresh["moments"]
    if new_since and history is not None:
        try:
            since = datetime.fromisoformat(new_since)
        except ValueError:
            since = None
        if since is not None:
            since = since if since.tzinfo else since.replace(tzinfo=UTC)
            changes = notices.changed_since(repo, operator.id, project_id, data["joint"].id, since)
            new_moments = new_moments | {e["occurred_at"] for e in changes}

    rail = sorted(data["queue"], key=lambda r: natural_key(r["short_number"]))
    names = [r["short_number"] for r in rail]
    here = names.index(short_number)
    base = joint_url(project_id, short_number)
    slots = photo_slots(project_id, base, data["types"], data["unplaced"])
    read = [t["type"] for t in data["types"] if t["extraction"]]
    keys = {s["key"] for s in slots}
    wanted = shown if shown in keys else normalise_photo_type(shown)
    fallback = read[0] if read else (slots[0]["key"] if slots else None)
    selected = wanted if wanted in keys else fallback
    claim = data["claim"]
    claimed_by = None
    if claim:
        claimed_by = (
            "you" if claim["operator_id"] == operator.id else claim["email"] or "someone else"
        )
    can_edit = role_allows(role, "editor") and not data["locked"]
    gate = merit.gate_status(data["record"], data["project"])
    people = {gate["approved_by"]} | {
        u.uploaded_by for u in (gate["attempt"], gate["uploaded"]) if u
    }
    notes = [s["change"] for s in slots if s.get("change")]
    people |= {n.get("by") or n.get("corrected_by") for n in notes}
    people.discard(None)
    zone = data["project"].report_timezone

    def when(at):
        return short_time(at, zone) if at else ""

    attention = _attention(data, gate, role, can_edit, rename_waiting, rename_done, fresh, when)
    return page(
        request,
        "joint.html",
        operator=operator,
        role=role,
        can_edit=can_edit,
        attention=attention,
        duplicate_types=data["record"].duplicate_types,
        locked=data["locked"],
        project=data["project"],
        joint=data["joint"],
        row=data["row"],
        slots=slots,
        sheets=data["sheets"],
        sheets_stale=data["sheets_stale"],
        replaced_types=data["record"].replaced_types,
        claim=claim,
        claimed_by=claimed_by,
        gate=gate,
        people=repo.emails_for(list(people)) if people else {},
        when=when,
        can_approve=role_allows(role, "reviewer"),
        merit_configured=merit_client is not None,
        next_step=next_step(data["row"]),
        inspectors=data["inspectors"],
        rail=rail,
        selected=selected,
        prev_joint=names[here - 1] if here > 0 else None,
        next_joint=names[here + 1] if here + 1 < len(names) else None,
        position=here + 1,
        joint_count=len(names),
        tab=tab if tab == "history" else "review",
        history=history,
        fresh=fresh,
        shown_at=shown_at,
        new_moments=new_moments,
        rename_waiting=rename_waiting,
        rename_done=rename_done,
        old_sheet_number=old_sheet_number,
        notice=notice,
        error=error,
        joint_url=joint_url,
        SHEETS=INSPECTION_SHEETS,
    )


# ---------------------------------------------------------------------------
# Photos and sheets
# ---------------------------------------------------------------------------


@router.get("/projects/{project_id}/photos/{photo_id}")
def photo(
    request: Request,
    project_id: str,
    photo_id: str,
    size: str = "thumb",
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
):
    require_page_role(repo, project_id, operator, "viewer")
    found = repo.get_photo(photo_id)
    joint = repo.get_joint(found.joint_id) if found else None
    # A photo is only ever shown inside its own project: an id from another
    # project answers exactly like an id that does not exist.
    if (
        found is None
        or joint is None
        or joint.project_id != project_id
        or not found.drive_file_id
        or size not in images.SIZES
    ):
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
        return Response(
            images.unavailable_svg(),
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-store"},
        )
    return Response(
        content,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=86400", "ETag": etag},
    )


def _current_sheet(repo, project_id, short_number, sheet_type):
    joint = _find_joint(repo, project_id, short_number)
    sheet = JointRecord(repo, joint).sheets.get(sheet_type)
    if sheet is None or not sheet.drive_file_id:
        raise PageNotFound()
    return sheet


@router.get(
    "/projects/{project_id}/joints/{short_number}/sheets/{sheet_type}", response_class=HTMLResponse
)
def sheet_preview(
    request: Request,
    project_id: str,
    short_number: str,
    sheet_type: str,
    view: str = "fields",
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
):
    """A filed sheet: its fields, or (``view=excel``) drawn as Excel draws it."""
    require_page_role(repo, project_id, operator, "viewer")
    sheet = _current_sheet(repo, project_id, short_number, sheet_type)
    project = repo.get_project(project_id)
    if project is None:
        raise PageNotFound()

    def draw(content):
        return sheet_view_html(content, project.riser_model, sheet_type)

    try:
        if view == "excel":
            grid, intact = images.sheet_grid(drive, sheet, xlsx_grid_html, kind="grid")
        else:
            grid, intact = images.sheet_grid(drive, sheet, draw, kind="view")
    except Exception:
        return HTMLResponse(
            '<p class="alert">The sheet could not be fetched from '
            "Drive just now. Try again in a moment.</p>"
        )
    return page(
        request,
        "_sheet_preview.html",
        sheet=sheet,
        intact=intact,
        grid=grid,
        download=f"{joint_url(project_id, short_number)}/sheets/{sheet_type}/download",
    )


@router.get("/projects/{project_id}/joints/{short_number}/sheets/{sheet_type}/download")
def sheet_download(
    project_id: str,
    short_number: str,
    sheet_type: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
):
    require_page_role(repo, project_id, operator, "viewer")
    sheet = _current_sheet(repo, project_id, short_number, sheet_type)
    content, _ = images.sheet_bytes(drive, sheet)
    filename = re.sub(r"[^A-Za-z0-9._-]", "_", f"{sheet_type}_{short_number}.xlsx")
    return Response(
        content,
        media_type=XLSX_MIME,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# Changing the record
# ---------------------------------------------------------------------------

# Field names on the joint form carry the photo type they belong to:
# "BOX::lines", "RH PIN::expected" and so on.
FIELD_SEP = "::"
DETAIL_FIELDS = (
    ("photo_type", "new_type"),
    ("joint_number", "joint_number"),
    ("rfid_present", "rfid_present"),
    ("signature", "signature"),
)


@router.post("/projects/{project_id}/joints/{short_number}/save")
async def save_joint(
    request: Request,
    project_id: str,
    short_number: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    """One save for the whole joint: every photo that changed, or none."""
    require_page_role(repo, project_id, operator, "editor")
    form = await request.form()
    edits = {}
    for ptype in PHOTO_TYPES:
        expected = form.get(f"{ptype}{FIELD_SEP}expected")
        if expected is None:
            continue  # this type had no form on the page
        edits[ptype] = {
            "expected": expected,
            "lines": form.getlist(f"{ptype}{FIELD_SEP}lines"),
            "details": {
                key: form.get(f"{ptype}{FIELD_SEP}{field}")
                for key, field in DETAIL_FIELDS
                if form.get(f"{ptype}{FIELD_SEP}{field}") is not None
            },
        }
    shown = form.get("shown_type")
    if not edits:
        return _back(project_id, short_number, shown, error="There was nothing to save.")

    from starlette.concurrency import run_in_threadpool

    try:
        result = await run_in_threadpool(
            correct_joint, repo, project_id, short_number, edits, operator.id, drive=drive
        )
    except JointNotFound:
        raise PageNotFound() from None
    except (StaleEdit, JointLocked, ValueError) as e:
        return _back(project_id, short_number, shown, error=str(e))

    # The edit is done: let others see the joint is free again.
    await run_in_threadpool(release_joint, repo, project_id, short_number, operator.id)
    saved = result["saved"]
    if not saved:
        return _back(
            project_id, short_number, shown, notice="Nothing had changed, so nothing was saved."
        )
    parts = []
    for item in saved:
        if item["new_type"] != item["type"]:
            parts.append(f"{item['type']} is now {item['new_type']} (version {item['version']})")
        else:
            parts.append(f"{item['type']} (version {item['version']})")
    notice = "Saved " + ", ".join(parts) + ". " + _rebuilt(result["generation"])
    if result["displaced"]:
        notice += " The photo that already had that type is now at the end of the photo strip: check its type."
    moved_to = next((i["new_type"] for i in saved if i["type"] == shown), shown)
    return _back(project_id, short_number, moved_to, notice=notice)


@router.post("/projects/{project_id}/joints/{short_number}/findings/{photo_type}/preview")
def preview_findings(
    project_id: str,
    short_number: str,
    photo_type: str,
    lines: list[str] = Form(default=[]),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    """What the lines being typed would mean. Changes nothing."""
    require_page_role(repo, project_id, operator, "editor")
    project = repo.get_project(project_id)
    if project is None:
        raise PageNotFound()
    joint = _find_joint(repo, project_id, short_number)
    ptype = normalise_photo_type(photo_type)
    current = repo.latest_extractions(joint.id).get(ptype)
    existing = (current.findings.get("findings") or []) if current else []
    return JSONResponse(preview_lines(lines, ptype, project.riser_model, existing))


@router.post("/projects/{project_id}/joints/{short_number}/photos/{photo_id}/reread")
def reread(
    project_id: str,
    short_number: str,
    photo_id: str,
    rotation: int = Form(0),
    shown_type: str | None = Form(None),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    extractor=Depends(get_extractor),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    try:
        result = reread_photo(
            repo,
            drive,
            extractor,
            project_id,
            short_number,
            photo_id,
            operator.id,
            rotation=rotation,
        )
    except JointNotFound:
        raise PageNotFound() from None
    except (JointLocked, ValueError) as e:
        return _back(project_id, short_number, shown_type, error=str(e))
    except VisionExtractorError as e:
        return _back(
            project_id,
            short_number,
            shown_type,
            error=f"The vision model could not read the photo: {e}",
        )
    record = result["record"]
    landed = normalise_photo_type(record.photo_type)
    where = f"as {landed}" if landed else "but its type could not be told; set it on the photo"
    return _back(
        project_id,
        short_number,
        landed or shown_type,
        notice=f"Photo read again {where} (version {record.version}). "
        + _rebuilt(result["generation"]),
    )


@router.post("/projects/{project_id}/joints/{short_number}/photos/{photo_id}/type")
def set_type(
    project_id: str,
    short_number: str,
    photo_id: str,
    photo_type: str = Form(...),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    try:
        result = assign_type(
            repo, project_id, short_number, photo_id, photo_type, operator.id, drive=drive
        )
    except JointNotFound:
        raise PageNotFound() from None
    except (JointLocked, ValueError) as e:
        return _back(project_id, short_number, error=str(e))
    landed = normalise_photo_type(result["record"].photo_type)
    notice = f"Photo set as {landed}. {_rebuilt(result['generation'])}"
    if result["displaced"]:
        notice += f" The photo that was {landed} is now at the end of the photo strip."
    return _back(project_id, short_number, landed, notice=notice)


@router.post("/projects/{project_id}/joints/{short_number}/rebuild")
def rebuild(
    project_id: str,
    short_number: str,
    shown_type: str | None = Form(None),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    try:
        generation = rebuild_sheets(repo, project_id, short_number, operator.id, drive=drive)
    except JointNotFound:
        raise PageNotFound() from None
    except (JointLocked, ValueError) as e:
        return _back(project_id, short_number, shown_type, error=str(e))
    return _back(project_id, short_number, shown_type, notice=_rebuilt(generation))


@router.post("/projects/{project_id}/joints/{short_number}/photos/{photo_id}/choose")
def choose(
    project_id: str,
    short_number: str,
    photo_id: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    """Two photos of one type: this one counts, the other is set aside."""
    require_page_role(repo, project_id, operator, "editor")
    try:
        photo = choose_photo(repo, project_id, short_number, photo_id, operator.id, drive=drive)
    except JointNotFound:
        raise PageNotFound() from None
    except (JointLocked, ValueError) as e:
        return _back(project_id, short_number, None, error=str(e))
    return _back(
        project_id,
        short_number,
        photo.type,
        notice=f"{photo.filename} is the {photo.type} photo now; the other is set aside.",
    )


@router.post("/projects/{project_id}/joints/{short_number}/remove")
def remove(
    project_id: str,
    short_number: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    """A joint whose folder was removed from Drive on purpose: out of the
    project, its history kept."""
    require_page_role(repo, project_id, operator, "admin")
    try:
        projects.remove_joint(repo, project_id, short_number, operator.id)
    except ValueError as e:
        return _back(project_id, short_number, None, error=str(e))
    query = urlencode(
        {
            "notice": f"{short_number} is out of the project. Its history is kept; if its "
            "folder comes back to Drive, so does the joint."
        }
    )
    return RedirectResponse(f"/projects/{project_id}?{query}", status_code=303)


@router.post("/projects/{project_id}/joints/{short_number}/restore/{extraction_id}")
def restore(
    project_id: str,
    short_number: str,
    extraction_id: str,
    back: str | None = Form(None),
    shown_type: str | None = Form(None),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    # From the review page's "what the new photo changed", back to it.
    tab, shown = ("review", shown_type) if back == "review" else ("history", None)
    result = _restored(repo, project_id, short_number, extraction_id, operator, drive)
    if isinstance(result, str):
        return _back(project_id, short_number, shown, tab=tab, error=result)
    if result["record"] is None:
        return _back(
            project_id,
            short_number,
            shown,
            tab=tab,
            notice="That version is already the current one.",
        )
    return _back(
        project_id,
        short_number,
        shown,
        tab=tab,
        notice=f"Restored as version {result['record'].version}. " + _rebuilt(result["generation"]),
    )


def _restored(repo, project_id, short_number, extraction_id, operator, drive):
    """The restore's result, or the sentence saying why it was refused."""
    try:
        return restore_version(
            repo, project_id, short_number, extraction_id, operator.id, drive=drive
        )
    except JointNotFound:
        raise PageNotFound() from None
    except (JointLocked, ValueError) as e:
        return str(e)


@router.post("/projects/{project_id}/joints/{short_number}/findings/{photo_type}/keep")
def keep(
    project_id: str,
    short_number: str,
    photo_type: str,
    expected: str = Form(...),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    """A replaced photo's findings still hold: keep them for the new photo."""
    require_page_role(repo, project_id, operator, "editor")
    ptype = normalise_photo_type(photo_type)
    try:
        result = keep_findings(
            repo, project_id, short_number, photo_type, expected, operator.id, drive=drive
        )
    except JointNotFound:
        raise PageNotFound() from None
    except (JointLocked, StaleEdit, ValueError) as e:
        return _back(project_id, short_number, ptype, error=str(e))
    if result["record"] is None:
        return _back(
            project_id, short_number, ptype, notice="These findings already match the photo."
        )
    return _back(
        project_id,
        short_number,
        ptype,
        notice=f"Kept the {ptype} findings for the new photo, as version "
        f"{result['record'].version}. " + _rebuilt(result["generation"]),
    )


# ---------------------------------------------------------------------------
# Drive, checked when the page opens
# ---------------------------------------------------------------------------


@router.post(
    "/projects/{project_id}/joints/{short_number}/drive-check", response_class=HTMLResponse
)
def drive_check(
    request: Request,
    project_id: str,
    short_number: str,
    shown_at: str | None = None,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    _=Depends(same_origin),
):
    """Asked by the page as soon as it is shown: records what Drive holds
    now, and answers with the banner that says so.

    Being shown is also when the person has seen the joint: as it stood when
    the page was built (``shown_at``), so whatever this check finds is still
    new for them, and shows as new when they take the latest.
    """
    role = require_page_role(repo, project_id, operator, "viewer")
    try:
        notices.mark_seen(repo, project_id, short_number, operator.id, shown_at)
    except JointNotFound:
        raise PageNotFound() from None
    # The project's config file too: this joint's serial number must be the
    # one the file gives it now.
    config = projects.check_config(repo, drive, project_id, operator.id)
    serial_updated = next(
        (after for short, _, after in config.serials_changed if short == short_number), None
    )
    try:
        found = check_joint_drive(repo, drive, project_id, short_number, operator.id)
        failed = False
    except JointNotFound:
        raise PageNotFound() from None
    except Exception:
        found, failed = None, True
    # A renamed folder renames the joint: the page is under the old name.
    current = (found.renamed_to if found else None) or short_number
    can_edit = (
        not failed
        and role_allows(role, "editor")
        and not JointRecord.find(repo, project_id, current).locked
    )
    joint = repo.find_joint(project_id, current)
    return page(
        request,
        "_drive_check.html",
        found=found,
        failed=failed,
        serial_updated=serial_updated,
        can_edit=can_edit,
        base=joint_url(project_id, current),
        # The page already has a line for a joint whose folder has gone.
        folder_gone=bool(joint and joint.folder_missing),
    )


@router.get(
    "/projects/{project_id}/joints/{short_number}/drive-changes", response_class=HTMLResponse
)
def drive_changes(
    request: Request,
    project_id: str,
    short_number: str,
    since: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
):
    """Asked by an open joint page every half minute: has Drive changed the
    joint since the page was built? The database only, never Drive: the
    five-minute check and other people's pages are what find the changes."""
    require_page_role(repo, project_id, operator, "viewer")
    joint = repo.find_joint(project_id, short_number)
    try:
        after = datetime.fromisoformat(since)
    except ValueError:
        after = None
    if joint is None or after is None:
        return HTMLResponse("")
    if after.tzinfo is None:
        after = after.replace(tzinfo=UTC)
    changes = notices.changed_since(repo, operator.id, project_id, joint.id, after)
    if not changes:
        return HTMLResponse("")
    return page(request, "_drive_changes.html", changes=changes)


@router.post("/projects/{project_id}/joints/{short_number}/read-new")
def read_new(
    project_id: str,
    short_number: str,
    shown_type: str | None = Form(None),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    extractor=Depends(get_extractor),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    return _read_joint(
        read_new_photos, repo, drive, extractor, project_id, short_number, operator, shown_type
    )


@router.post("/projects/{project_id}/joints/{short_number}/read-all")
def read_all(
    project_id: str,
    short_number: str,
    shown_type: str | None = Form(None),
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    drive=Depends(get_drive),
    extractor=Depends(get_extractor),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    return _read_joint(
        read_all_photos, repo, drive, extractor, project_id, short_number, operator, shown_type
    )


def _read_joint(reader, repo, drive, extractor, project_id, short_number, operator, shown_type):
    """Read a joint's photos with ``reader`` and say what came of it."""
    try:
        result = reader(repo, drive, extractor, project_id, short_number, operator.id)
    except JointNotFound:
        raise PageNotFound() from None
    except (JointLocked, ValueError) as e:
        return _back(project_id, short_number, shown_type, error=str(e))
    if not result["read"] and not result["failed"]:
        return _back(project_id, short_number, shown_type, notice="Every photo was already read.")
    notice = f"Read {len(result['read'])} photo(s). " + _rebuilt(result["generation"])
    if result["failed"]:
        return _back(
            project_id,
            short_number,
            shown_type,
            notice=notice,
            error="Could not read: " + "; ".join(result["failed"]),
        )
    return _back(project_id, short_number, shown_type, notice=notice)


# ---------------------------------------------------------------------------
# Claims: taken by the page itself on the first edit, released on save,
# discard or leaving. The page calls these in the background; called as a
# plain form they answer with a redirect like everything else.
# ---------------------------------------------------------------------------


def _from_script(request: Request) -> bool:
    return request.headers.get("x-requested-with") == "fetch"


@router.post("/projects/{project_id}/joints/{short_number}/claim")
def claim(
    request: Request,
    project_id: str,
    short_number: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    _find_joint(repo, project_id, short_number)
    try:
        result = claim_joint(repo, project_id, short_number, operator.id)
    except JointLocked as e:
        return JSONResponse({"granted": False, "error": str(e)})
    holder = result["claim"]["operator_id"]
    if _from_script(request):
        return JSONResponse(
            {
                "granted": result["granted"],
                "held_by": None
                if result["granted"]
                else repo.emails_for([holder]).get(holder, "someone else"),
            }
        )
    notice = (
        "You are working on this joint."
        if result["granted"]
        else "Someone else is already working on this joint."
    )
    return _back(project_id, short_number, notice=notice)


@router.post("/projects/{project_id}/joints/{short_number}/release")
def release(
    request: Request,
    project_id: str,
    short_number: str,
    operator: Operator = Depends(web_operator),
    repo: Repository = Depends(get_repository),
    _=Depends(same_origin),
):
    require_page_role(repo, project_id, operator, "editor")
    _find_joint(repo, project_id, short_number)
    release_joint(repo, project_id, short_number, operator.id)
    if _from_script(request):
        return Response(status_code=204)
    return _back(project_id, short_number, notice="Released.")
