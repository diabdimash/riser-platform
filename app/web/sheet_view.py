"""A built sheet read back for the page: every field, compactly.

The file is the truth (it is what goes to Merit), so the view reads the file
itself rather than the findings it was built from. The sheet's own config
says which cell holds what: the header fields, and for each section its
condition, its notes and the condition written into each zone.
"""

from __future__ import annotations

import io

from lib.riser_model import get_riser_model

from .pages import templates

SIDES = {"BOX": "Box", "PIN": "Pin", "MAIN_TUBE": "MainTube"}

# Each zoned part of a section, in the order the sheet lists them.
PARTS = (
    ("wall", "Wall"),
    ("sg_pit", "Seal groove · pitting"),
    ("sg_scor", "Seal groove · scoring"),
    ("isf_pit", "Initial seal area · pitting"),
    ("isf_scor", "Initial seal area · scoring"),
    ("ltp_pit", "Lifting tool profile · pitting"),
    ("ltp_scor", "Lifting tool profile · scoring"),
)


def read_sheet(content: bytes, riser_model: str, sheet_type: str) -> dict:
    """Header and sections of a built sheet, as the page shows them."""
    import openpyxl

    config = get_riser_model(riser_model).config(SIDES[sheet_type])
    workbook = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    name = config.get("sheet_name")
    ws = workbook[name] if name in workbook.sheetnames else workbook.active

    def value(cell):
        v = ws[cell].value if cell else None
        if isinstance(v, str):
            v = v.strip()
        return v if v not in ("", None) else None

    sections = []
    for part in config["components"].values():
        zone_names = config.get("merit_zone_maps") or {}
        grids = [
            {
                "label": label,
                "cells": [
                    {
                        "zone": zone_names.get(key, {}).get(zone, zone),
                        "value": _condition(value(cell)),
                    }
                    for zone, cell in part[key].items()
                ],
            }
            for key, label in PARTS
            if key in part
        ]
        notes = value(part.get("notes"))
        sections.append(
            {
                "name": part["name"],
                "condition": _condition(value(part.get("overall") or part.get("condition"))),
                "notes": [line for line in str(notes).splitlines() if line.strip()]
                if notes
                else [],
                "grids": grids,
            }
        )
    title_row = [value(c) for c in ("A1", "B1")]
    meta = config.get("meta") or {}
    return {
        "title": next((t for t in title_row if t), sheet_type.replace("_", " ")),
        "doc": " · ".join(str(v) for v in (value("B2"), value("L2")) if v),
        "serial": value(meta.get("serial")),
        "rfid": value(meta.get("rfid")),
        "sections": sections,
    }


def sheet_view_html(content: bytes, riser_model: str, sheet_type: str) -> str:
    """The sheet drawn for the page. A file that is not a sheet any more (one
    replaced by hand in Drive) says so rather than failing the page."""
    try:
        view = read_sheet(content, riser_model, sheet_type)
    except Exception:
        return (
            '<p class="sheet-error">This file could not be read as a sheet. '
            "Download it to see what it holds.</p>"
        )
    return templates.get_template("_sheet_view.html").render(view=view)


def _condition(v):
    """A condition as a number where it is one; anything else as written."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str) and v.isdigit():
        return int(v)
    return v
