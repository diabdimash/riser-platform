





"""Write a FillResult into a copy of the inspection sheet template.

Uses openpyxl to write cell values. For best results, clean the template
files first (break external links, remove stale named ranges) — see the
README for instructions.
"""

import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

import openpyxl

from .config import TEMPLATES_DIR, OUTPUT_DIR
from .domain import FillResult


def write_filled_sheet(
    config: dict,
    fill: FillResult,
    joint_number: Optional[str] = None,
    output_dir: Optional[Path] = None,
    filename: Optional[str] = None,
) -> Path:
    """Copy the template, write all cell values, save.

    Arguments:
        config: sheet config dict (hmf_box / hmf_pin / hmf_maintube)
        fill: FillResult containing cell_values and warnings
        joint_number: used in the default filename; overridden by `filename`
        output_dir: where to save; defaults to OUTPUT_DIR from config.py
        filename: explicit filename. If None, a timestamped default is used.

    Returns the path of the saved file.
    """
    template_path = (TEMPLATES_DIR / config["template_file"]).resolve()
    if not template_path.exists():
        raise FileNotFoundError(
            f"Template not found: {template_path}. "
            f"Place the .xlsx file in the templates/ folder."
        )

    out_dir = Path(output_dir).resolve() if output_dir is not None else OUTPUT_DIR.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if filename:
        output_name = filename
    else:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        joint = joint_number or "unknown"
        output_name = (
            f"{config['model']}_{config.get('side', 'X')}_{joint}_{timestamp}.xlsx"
        )
    output_path = out_dir / output_name

    shutil.copy2(template_path, output_path)

    # keep_links=False drops external formula references that openpyxl
    # can't roundtrip. If you've cleaned the template (broken all external
    # links via Data > Edit Links > Break Link), this is a harmless no-op.
    wb = openpyxl.load_workbook(str(output_path), keep_links=False)
    ws = wb[config["sheet_name"]]

    write_errors = []
    for coord, value in fill.cell_values.items():
        try:
            ws[coord] = value
        except (AttributeError, ValueError) as e:
            write_errors.append(f"{coord}: {e}")

    wb.save(str(output_path))
    wb.close()

    if write_errors:
        fill.warnings.extend(
            f"Could not write to {err}" for err in write_errors
        )

    return output_path


# ---------------------------------------------------------------------
# Readback: turn a generated xlsx back into a FillResult.
#
# Used by the Merit upload flow to rebuild the payload from the
# already-written xlsx instead of re-extracting from photos. This way
# any manual edits the inspector made directly in Excel are preserved.
#
# Conceptually the inverse of ``write_filled_sheet``: walks every cell
# coordinate the config knows about and reads its current value.
# ---------------------------------------------------------------------


def read_filled_sheet(xlsx_path: Path, config: dict) -> Optional[FillResult]:
    """Read cell values back from a generated Excel file.

    Reconstructs a FillResult by reading every cell defined in ``config``
    (meta + per-component overall/notes + per-sub-field zones).

    Returns ``None`` if the file doesn't exist or the config is missing.
    """
    if not xlsx_path.exists() or config is None:
        return None

    wb = openpyxl.load_workbook(str(xlsx_path), data_only=True)
    ws = wb[config["sheet_name"]]
    cell_values = {}

    for comp_code, comp_data in config.get("components", {}).items():
        if not isinstance(comp_data, dict):
            continue
        for key, val in comp_data.items():
            if key in ("name",):
                continue
            if isinstance(val, str) and _looks_like_cell(val):
                v = ws[val].value
                if v is not None:
                    cell_values[val] = v
            elif isinstance(val, dict):
                for zone, cell in val.items():
                    if isinstance(cell, str) and _looks_like_cell(cell):
                        v = ws[cell].value
                        if v is not None:
                            cell_values[cell] = v

    # Also read meta fields (serial, RFID) if present
    meta = config.get("meta", {})
    for key, cell in meta.items():
        if isinstance(cell, str) and _looks_like_cell(cell):
            v = ws[cell].value
            if v is not None:
                cell_values[cell] = v

    wb.close()
    return FillResult(cell_values=cell_values)


def _looks_like_cell(s: str) -> bool:
    """Check if a string looks like an Excel cell reference (e.g. 'D22')."""
    if not s or len(s) < 2 or len(s) > 5:
        return False
    return s[0].isalpha() and s[-1].isdigit()