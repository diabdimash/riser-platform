"""Joint-level sheet generation — one joint's extractions to xlsx on disk.

This is the UI-free core of the "generate sheets" workflow. It takes the
extractions already computed for a joint's photos, builds one fill per
template, and writes the BOX / PIN / MAIN_TUBE spreadsheets.

It knows nothing about the UI: no ``state`` object, no photo dicts, no
output-path convention (the caller resolves ``out_dir``). What stays with
the caller is everything that isn't producing the sheets — the trace log,
the status cache, and the human-readable status message.

Partial success is a first-class outcome. Each sheet is written inside its
own guard, so a broken BOX template still lets PIN and MAIN_TUBE through;
failures land in :attr:`JointSheets.errors` rather than raising. A caller
that wants fail-fast can build it on top::

    result = process_joint(...)
    if result.errors:
        raise RuntimeError(result.errors)

The reverse isn't recoverable — which is why partial success is the
primitive here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .domain import Extraction, FillResult
from .fill import build_fill, build_rh_side_fill, build_maintube_fill
from .riser_model import get_riser_model, IncompleteRiserModel, UnknownRiserModel
from .writer import write_filled_sheet


@dataclass
class WrittenSheet:
    """One spreadsheet that was successfully written to disk."""

    sheet_type: str
    """"BOX", "PIN", or "MAIN_TUBE"."""

    path: Path
    """Where the file landed."""

    fill: FillResult
    """The cell-coordinate map that was written. Kept so the caller's
    trace log can render what went into the sheet."""

    @property
    def cell_count(self) -> int:
        return len(self.fill.cell_values)

    @property
    def filename(self) -> str:
        return self.path.name


@dataclass
class JointSheets:
    """The outcome of processing one joint: what was written, what failed."""

    written: list = field(default_factory=list)
    """:class:`WrittenSheet` entries, in BOX / PIN / MAIN_TUBE order."""

    errors: list = field(default_factory=list)
    """Per-sheet failures, formatted ``"BOX: <message>"``. Non-empty
    alongside a non-empty ``written`` means partial success."""

    def fills_by_type(self) -> dict:
        """``{"BOX": FillResult, ...}`` for the sheets that were written."""
        return {w.sheet_type: w.fill for w in self.written}

    def filenames(self) -> list:
        """Names of the files written, in order."""
        return [w.filename for w in self.written]


def process_joint(
    extractions_by_type: dict,
    model: str,
    out_dir: Path,
    short: str,
) -> JointSheets:
    """Build and write a joint's spreadsheets.

    Arguments:
        extractions_by_type: photo type → :class:`Extraction`, e.g.
            ``{"BOX": ex, "RH BOX": ex, "PIN": ex, "RH PIN": ex}``.
            Missing types are simply not generated.
        model: the riser model ("HMF" / "FTH") selecting the sheet configs.
        out_dir: resolved destination directory. The caller decides the
            layout convention (see ``lib.output_paths``); this function
            just writes there.
        short: the joint's short id — used in each filename
            (``BOX_<short>.xlsx``).

    Returns a :class:`JointSheets` describing what was written and any
    per-sheet errors. Never raises for a sheet-level failure.

    RH findings are merged into their side's fill: "RH BOX" folds into the
    BOX sheet, "RH PIN" into the PIN sheet. MAIN_TUBE is built from both RH
    extractions and is generated whenever either is present.
    """
    result = JointSheets()

    # An unrecognised or half-registered riser model is a joint-level
    # failure, not a sheet-level one — no sheet can be built without it.
    # It's reported the same way as any other failure rather than raised,
    # keeping this function's "never raises" contract. Previously an
    # unknown model produced no sheets and no explanation at all.
    try:
        riser_model = get_riser_model(model)
    except (UnknownRiserModel, IncompleteRiserModel) as e:
        result.errors.append(f"Riser model: {e}")
        return result

    box_cfg = riser_model.config("Box")
    pin_cfg = riser_model.config("Pin")
    mt_cfg = riser_model.config("MainTube")

    # BOX and PIN follow the same shape: build the side fill, merge that
    # side's RH findings over it, write. Kept as one loop so the merge rule
    # lives in exactly one place rather than being restated per side.
    for sheet_type, cfg, rh_type in (
        ("BOX", box_cfg, "RH BOX"),
        ("PIN", pin_cfg, "RH PIN"),
    ):
        if sheet_type not in extractions_by_type or not cfg:
            continue
        try:
            fill = build_fill(extractions_by_type[sheet_type], cfg)
            if rh_type in extractions_by_type:
                rh = build_rh_side_fill(extractions_by_type[rh_type], cfg)
                fill.cell_values.update(rh.cell_values)
            filename = f"{sheet_type}_{short}.xlsx"
            path = write_filled_sheet(
                cfg, fill, short, output_dir=out_dir, filename=filename
            )
            result.written.append(WrittenSheet(sheet_type, path, fill))
        except Exception as e:
            result.errors.append(f"{sheet_type}: {e}")

    if mt_cfg and (
        extractions_by_type.get("RH BOX") or extractions_by_type.get("RH PIN")
    ):
        try:
            fill = build_maintube_fill(
                extractions_by_type.get("RH BOX"),
                extractions_by_type.get("RH PIN"),
                mt_cfg,
            )
            filename = f"MAIN_TUBE_{short}.xlsx"
            path = write_filled_sheet(
                mt_cfg, fill, short, output_dir=out_dir, filename=filename
            )
            result.written.append(WrittenSheet("MAIN_TUBE", path, fill))
        except Exception as e:
            result.errors.append(f"MAIN_TUBE: {e}")

    return result
