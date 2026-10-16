"""What findings mean, shown beside the text that produced them.

Computed by the same renderer that fills the sheets, so the page cannot
disagree with the spreadsheet.
"""

from __future__ import annotations

from lib.fill import render_finding_portions
from lib.notation import describe_finding, parse_finding, resolve_component
from lib.riser_model import get_riser_model

from .serialization import finding_from_dict, finding_to_dict


def finding_rows(findings: list, photo_type: str | None, riser_model: str) -> list:
    """What each finding means, for showing beside the text that produced it.

    One row per finding: the component's name, its condition, and the text
    it puts on the sheet, computed by the same renderer that fills the sheet
    so the preview cannot disagree with the spreadsheet. RH photos, and
    anything the renderer cannot place, fall back to a plain-language
    description.
    """
    model = get_riser_model(riser_model)
    spec = model.spec
    objects = [finding_from_dict(d) for d in findings]
    portions, dropped = {}, set()
    side = {"BOX": "Box", "PIN": "Pin"}.get(photo_type or "")
    if side:
        try:
            portions, dropped = render_finding_portions(objects, model.config(side), spec)
        except Exception:
            portions, dropped = {}, set()

    rows = []
    for d, f in zip(findings, objects, strict=True):
        raw = f.raw_text or ""
        if raw in portions:
            notes = portions[raw]
        elif raw in dropped:
            notes = "Not on this side's sheet: ignored"
        else:
            try:
                notes = describe_finding(f, spec=spec) or ""
            except Exception:
                notes = ""
        code = resolve_component(f.component, spec) if f.component else ""
        rows.append(
            {
                "raw_text": raw,
                "component": code,
                "component_name": spec.components.get(code, f.component or "?"),
                # False when the text names no component this riser model has:
                # nothing from the row would reach a sheet.
                "recognised": code in spec.components,
                "condition": f.condition,
                "notes": notes,
                "warnings": list(d.get("warnings") or []),
            }
        )
    return rows


def preview_lines(
    lines: list, photo_type: str | None, riser_model: str, current: list | None = None
) -> list:
    """What each line an operator is typing would mean, before saving.

    One entry per line, in order, so the page can update each row beside
    the box being typed in: None for a blank line, ``{"error": ...}`` for a
    line that cannot be read, otherwise the same row :func:`finding_rows`
    gives a saved finding.
    """
    parsed = _read_lines(lines, riser_model, current or [])
    readable = [d for d in parsed if d is not None and "error" not in d]
    rows = iter(finding_rows(readable, photo_type, riser_model))
    return [None if d is None else d if "error" in d else next(rows) for d in parsed]


def findings_from_lines(lines: list, riser_model: str, current: list):
    """Lines of inspector shorthand back into findings: ``(findings, errors)``,
    each error a ``(line, message)``."""
    lines = [raw.strip() for raw in lines]
    findings, errors = [], []
    for line, d in zip(lines, _read_lines(lines, riser_model, current), strict=True):
        if d is None:
            continue
        if "error" in d:
            errors.append((line, d["error"]))
        else:
            findings.append(d)
    return findings, errors


def _read_lines(lines: list, riser_model: str, current: list) -> list:
    """Each line as a finding, ``{"error": ...}``, or None if blank.

    A line identical to one already on record keeps that finding as the
    model interpreted it: re-parsing would lose whatever the model read off
    the photo that the text alone does not carry. Only changed or new lines
    are parsed.
    """
    spec = get_riser_model(riser_model).spec
    unused = list(current)
    out: list = []
    for line in (raw.strip() for raw in lines):
        if not line:
            out.append(None)
            continue
        kept = next((d for d in unused if (d.get("raw_text") or "") == line), None)
        if kept is not None:
            unused.remove(kept)
            out.append(kept)
            continue
        try:
            out.append(finding_to_dict(parse_finding(line, spec=spec)))
        except Exception as e:
            out.append({"error": f"Could not read this line: {e}"})
    return out
