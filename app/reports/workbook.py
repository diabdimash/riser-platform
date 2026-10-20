"""The daily report as an Excel workbook, laid out as the desktop app's was.

Two sheets. **Summary**: the project, the day's figures, and every finding
at condition 4 or 5 grouped by joint. **Joints**: one row per joint, each
side's photos and who signed them, where it has got to, its worst
condition, its sheets, and whether it is in Merit.
"""

from __future__ import annotations

import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from ..inspection.joint import natural_key

# Plain words for where a joint has got to: a report is read by people who
# never see the platform.
STATUS_WORDS = {
    "uploaded": "Uploaded to Merit",
    "upload_failed": "Upload failed",
    "upload_pending": "Upload not confirmed",
    "approved": "Approved, waiting for upload",
    "photo_replaced": "Photo replaced, to read again",
    "sheets_ready": "Sheets ready for review",
    "read": "Photos read",
    "reading": "Photos being read",
    "found": "Photos waiting to be read",
    "no_photos": "No photos yet",
}

_INK = "0F172A"
_TITLE = Font(name="Calibri", size=16, bold=True, color=_INK)
_DATE = Font(name="Calibri", size=10, italic=True, color="64748B")
_BAND = (
    Font(name="Calibri", size=11, bold=True, color="FFFFFF"),
    PatternFill("solid", fgColor=_INK),
)
_HEAD = (
    Font(name="Calibri", size=10, bold=True, color="FFFFFF"),
    PatternFill("solid", fgColor="334155"),
)
_LABEL = Font(name="Calibri", size=10, bold=True, color="475569")
_JOINT = (
    Font(name="Calibri", size=11, bold=True, color=_INK),
    PatternFill("solid", fgColor="F1F5F9"),
)
_BORDER = Border(*(Side(border_style="thin", color="E2E8F0"),) * 4)
_WRAP = Alignment(horizontal="left", vertical="top", wrap_text=True)
_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
_LEFT = Alignment(horizontal="left", vertical="center", indent=1)
_CONDITION = {
    4: (
        PatternFill("solid", fgColor="FFF7ED"),
        Font(name="Calibri", size=10, bold=True, color="9A3412"),
    ),
    5: (
        PatternFill("solid", fgColor="FEF2F2"),
        Font(name="Calibri", size=10, bold=True, color="991B1B"),
    ),
}
_GOOD = (
    PatternFill("solid", fgColor="DCFCE7"),
    Font(name="Calibri", size=10, bold=True, color="166534"),
)
_PART = (PatternFill("solid", fgColor="FEF3C7"), Font(name="Calibri", size=10, color="92400E"))
_NONE = (PatternFill("solid", fgColor="F8FAFC"), Font(name="Calibri", size=10, color="94A3B8"))

SUMMARY_COLUMNS = (12, 26, 8, 60, 28)
JOINT_COLUMNS = (12, 20, 10, 24, 24, 28, 12, 8, 10)


def build(project, header: dict, when, figures: list, alerts: list, rows: list) -> bytes:
    """The workbook's bytes. ``when`` is the moment it reports, project time."""
    workbook = Workbook()
    summary = workbook.active
    summary.title = "Summary"
    _summary(summary, project, header, when, figures, alerts)
    _joints(workbook.create_sheet("Joints"), when, rows)
    out = io.BytesIO()
    workbook.save(out)
    return out.getvalue()


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def _summary(ws, project, header, when, figures, alerts) -> None:
    width = len(SUMMARY_COLUMNS)
    _title(ws, "Daily Inspection Report", when, width)
    row = _section(ws, 4, "PROJECT", width)
    info = [
        ("Project", header.get("project_code") or project.name),
        ("Client", header.get("client") or "—"),
        ("Rig", header.get("rig") or "—"),
        ("Riser model", project.riser_model),
        ("Inspectors", header.get("inspectors") or "—"),
    ]
    row = _pairs(ws, row, info, width)
    row = _section(ws, row + 1, "KEY METRICS", width)
    row = _pairs(ws, row, figures, width)
    row = _section(ws, row + 1, "FINDINGS AT CONDITION 4 OR 5, BY JOINT", width)
    row = _header_row(ws, row, ("Joint", "Component", "Cond", "Note", "Source photo"))
    _findings(ws, row, alerts, width)
    _widths(ws, SUMMARY_COLUMNS)


def _findings(ws, row: int, alerts: list, width: int) -> None:
    if not alerts:
        ws.merge_cells(start_row=row, end_row=row, start_column=1, end_column=width)
        cell = ws.cell(row=row, column=1, value="(no findings at condition 4 or 5)")
        cell.alignment, cell.font = _CENTER, _NONE[1]
        return
    by_joint: dict = {}
    for a in sorted(alerts, key=lambda a: (a["joint"], -a["condition"], a["component"])):
        by_joint.setdefault(a["joint"], []).append(a)
    for joint in sorted(by_joint, key=natural_key):
        first = row
        for a in by_joint[joint]:
            values = (a["component"], a["condition"], a["note"], a.get("photo") or "")
            fill, _font = _CONDITION[min(a["condition"], 5)]
            for col, value in enumerate(values, start=2):
                cell = ws.cell(row=row, column=col, value=value)
                cell.alignment = _CENTER if col == 3 else _WRAP
                cell.border, cell.fill = _BORDER, fill
            row += 1
        if row - 1 > first:
            ws.merge_cells(start_row=first, end_row=row - 1, start_column=1, end_column=1)
        cell = ws.cell(row=first, column=1, value=joint)
        cell.font, cell.fill = _JOINT
        cell.alignment, cell.border = _CENTER, _BORDER


# ---------------------------------------------------------------------------
# Joints
# ---------------------------------------------------------------------------


def _joints(ws, when, rows: list) -> None:
    width = len(JOINT_COLUMNS)
    _title(ws, "Joints — Daily Status", when, width)
    head = 4
    _header_row(
        ws,
        head,
        (
            "Joint",
            "Serial number",
            "Photos",
            "Pin side",
            "Box side",
            "Status",
            "Worst condition",
            "Sheets",
            "In Merit",
        ),
    )
    ws.row_dimensions[head].height = 28
    for i, r in enumerate(rows, start=head + 1):
        _joint_row(ws, i, r)
    last = head + len(rows)
    if rows:
        ws.freeze_panes = f"A{head + 1}"
        ws.auto_filter.ref = f"A{head}:{get_column_letter(width)}{last}"
    note = ws.cell(
        row=last + 2,
        column=1,
        value="Pin side = PIN + RH PIN; box side = BOX + RH BOX. After “·”, the inspector "
        "who signed that side. Photos counts the photos in the joint's Drive folder, "
        "read or not.",
    )
    ws.merge_cells(start_row=last + 2, end_row=last + 2, start_column=1, end_column=width)
    note.font, note.alignment = _DATE, _WRAP
    _widths(ws, JOINT_COLUMNS)


def _joint_row(ws, row: int, r: dict) -> None:
    pin, box = _side(r["pin"]), _side(r["box"])
    worst = r["worst"]
    cells = [
        (r["joint"], _CENTER, None),
        (r["serial"], _WRAP, None),
        (r["photos"], _CENTER, None),
        (pin[0], _WRAP, pin[1:]),
        (box[0], _WRAP, box[1:]),
        (STATUS_WORDS.get(r["status"], r["status"]), _WRAP, None),
        (worst if worst is not None else "", _CENTER, _CONDITION.get(min(worst or 0, 5))),
        (r["sheets"], _CENTER, None),
        ("Yes" if r["uploaded"] else "—", _CENTER, _GOOD if r["uploaded"] else None),
    ]
    for col, (value, align, style) in enumerate(cells, start=1):
        cell = ws.cell(row=row, column=col, value=value)
        cell.alignment, cell.border = align, _BORDER
        if style:
            cell.fill, cell.font = style


def _side(side: dict) -> tuple:
    """(text, fill, font) for one side: complete, partly in, or not received."""
    by = (" · " + ", ".join(side["by"])) if side["by"] else ""
    if side["read"] == side["of"]:
        return ("Complete" + by, *_GOOD)
    if side["read"] == 0:
        return ("Not received", *_NONE)
    return (f"{side['read']} of {side['of']}" + by, *_PART)


# ---------------------------------------------------------------------------
# Shared pieces
# ---------------------------------------------------------------------------


def _title(ws, title: str, when, width: int) -> None:
    ws.merge_cells(start_row=1, end_row=1, start_column=1, end_column=width)
    cell = ws.cell(row=1, column=1, value=title)
    cell.font = _TITLE
    ws.row_dimensions[1].height = 28
    ws.merge_cells(start_row=2, end_row=2, start_column=1, end_column=width)
    stamp = ws.cell(row=2, column=1, value=when.strftime("%A, %B %d, %Y · %H:%M ") + _zone(when))
    stamp.font = _DATE


def _zone(when) -> str:
    offset = when.utcoffset()
    if offset is None:
        return ""
    hours = offset.total_seconds() / 3600
    return f"(UTC{'+' if hours >= 0 else '−'}{abs(hours):g})"


def _section(ws, row: int, label: str, width: int) -> int:
    ws.merge_cells(start_row=row, end_row=row, start_column=1, end_column=width)
    cell = ws.cell(row=row, column=1, value=f"  {label}")
    cell.font, cell.fill = _BAND
    cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[row].height = 22
    return row + 1


def _pairs(ws, row: int, pairs: list, width: int) -> int:
    for label, value in pairs:
        cell = ws.cell(row=row, column=1, value=label)
        cell.font, cell.alignment = _LABEL, _LEFT
        ws.merge_cells(start_row=row, end_row=row, start_column=2, end_column=width)
        ws.cell(row=row, column=2, value=value).alignment = Alignment(horizontal="left")
        row += 1
    return row


def _header_row(ws, row: int, labels: tuple) -> int:
    for col, label in enumerate(labels, start=1):
        cell = ws.cell(row=row, column=col, value=label)
        cell.font, cell.fill = _HEAD
        cell.alignment, cell.border = _CENTER, _BORDER
    return row + 1


def _widths(ws, widths: tuple) -> None:
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
