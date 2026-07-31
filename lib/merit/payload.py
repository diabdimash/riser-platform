"""Build a Merit saveInspection payload from our FillResult data.

The payload is the template from getNewInspection with our extraction
data overlaid. We send it back EXACTLY as Merit gave it to us, wrapped
in {"data": {"inspection": {...}}}, with nulls preserved.

Usage:
    template = client.create_inspection(riser_id, "standard")
    payload = build_merit_payload(
        template,
        box_fill, pin_fill, mt_fill,
        box_config, pin_config, mt_config,
        expected_model="FTH",
        expected_inspection_kind="standard",
    )
    client.save_inspection(payload)

Zone names:
    Inspector and software side we use A/B/C/D uniformly across HMF
    and FT-H. Merit's FT-H Annual JSON for Box-side line components
    uses A/B1/B2/C on wall fields and A/B/C1/C2 on surface-finish
    fields. The translation is applied here, only at the last step
    before sending. HMF and FT-H Pin both omit the map and the code
    falls back to identity (A→A, B→B, C→C), preserving the original
    HMF behavior byte-for-byte.

Validation:
    Before filling, we verify the template's riserType matches the
    project's expected model (HMF→0, FTH→2) and that the template's
    inspection type matches what we asked for (standard/annual=2).
    Mismatches raise MeritPayloadError before any data is written,
    so a misconfigured riser in Merit is caught early rather than
    silently producing a malformed payload.
"""

import copy
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, Any

logger = logging.getLogger(__name__)

MERIT_DATE_TZ = timezone(timedelta(hours=-5))

def _today_midnight_epoch() -> int:
    """Epoch SECONDS for midnight of today in Merit's reference timezone."""
    now = datetime.now(MERIT_DATE_TZ)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(midnight.timestamp())

# Our riser model → Merit's riserType enum value.
# Reference: merton.data.risers.RiserType (view_inspectionedit.js).
RISER_TYPE_FOR_MODEL = {
    "HMF": 0,   # FLANGE
    "FTH": 2,   # FT-H
}

# Inspection kind → Merit's inspection type enum value.
# Reference: merton.data.inspections.InspectionTypes (view_inspectionedit.js).
INSPECTION_TYPE_FOR_KIND = {
    "standard": 2,  # Annual (canonical)
    "annual":   2,  # synonym
    "major":    1,
    "adhoc":    3,
    "ad_hoc":   3,  # synonym
}

# Our component codes → Merit subComponent keys
SIDE_COMPONENT_MAP = {
    "C":  "chokeLine",
    "K":  "killLine",
    "H1": "hydraulicLine1",
    "H2": "hydraulicLine2",
    "B":  "mudBoost",
    "MT": "mainTube",
    "RH": "ariserHardware",
}

MT_COMPONENT_MAP = {
    "RH": "ariserHardware",
    "BM": "buoyancy",
    "EC": "wall",
}

# Our internal sub-field key → path inside the Merit subComponent dict.
# Annual inspections write the pre-repair readings only; post-repair
# fields are filled by inspectors after work is done (out of scope).
SUBFIELD_MAP = {
    "wall":     ("preRepair",),
    "sg_pit":   ("preRepairSurfaceFinish", "pitting"),
    "sg_scor":  ("preRepairSurfaceFinish", "scoring"),
    "isf_pit":  ("preRepairSurfaceFinish", "pitting"),
    "isf_scor": ("preRepairSurfaceFinish", "scoring"),
    "ltp_pit":  ("liftingToolProfile", "pitting"),
    "ltp_scor": ("liftingToolProfile", "scoring"),
}


class MeritPayloadError(ValueError):
    """Raised when the Merit template doesn't match caller expectations.

    Typical causes: the riser record in Merit has the wrong riserType
    (e.g. tagged HMF but project says FT-H), or the inspection
    template returned by getNewInspection has a type other than what
    we requested.
    """
    pass


def build_merit_payload(
    template: Dict,
    box_fill=None, pin_fill=None, mt_fill=None,
    box_config: Optional[Dict] = None,
    pin_config: Optional[Dict] = None,
    mt_config: Optional[Dict] = None,
    *,
    expected_model: str,
    expected_inspection_kind: str = "standard",
    inspection_date_epoch: Optional[int] = None,
) -> Dict:
    """Build a complete saveInspection payload.

    Takes the blank template from getNewInspection, overlays our data,
    and returns it UNCHANGED in structure. No null sanitization, no
    field additions, no unwrapping. Merit gets back exactly what it gave
    us, plus our values.

    Args:
        template: the dict returned by getNewInspection.
        box_fill, pin_fill, mt_fill: FillResult-like objects.
        box_config, pin_config, mt_config: our sheet_config dicts.
        expected_model: project's riser model. "HMF" or "FTH". Required
            keyword argument — the whole point of having the parameter
            is to cross-check the model against the Merit template, so
            we don't accept a silent default that would skip the check.
        expected_inspection_kind: "standard" / "annual" / "major" /
            "adhoc". Must match the inspection type returned by Merit.

    Raises:
        MeritPayloadError: if template's riserType or inspection type
            disagrees with expected_model / expected_inspection_kind.
    """
    if not expected_model:
        raise MeritPayloadError(
            "build_merit_payload requires an explicit 'expected_model' "
            "keyword argument; pass the project's riser_model."
        )
    payload = copy.deepcopy(template)

    # The template from getNewInspection returns {"data": {...}, "success": true}.
    # saveInspection only wants {"data": {"inspection": {...}}}.
    # Strip any extra top-level keys.
    for extra_key in list(payload.keys()):
        if extra_key != "data":
            del payload[extra_key]

    inspection = payload.get("data", {}).get("inspection")

    if not inspection:
        raise MeritPayloadError("Template has no data.inspection")

    # ─────────────────────────────────────────────────────────────
    # Validate: template's riser type matches our project model.
    # Catches Merit-side data errors (riser tagged wrong model) before
    # we generate a payload that wouldn't store correctly.
    # ─────────────────────────────────────────────────────────────
    expected_riser_type = RISER_TYPE_FOR_MODEL.get(expected_model)
    if expected_riser_type is None:
        raise MeritPayloadError(
            f"Unsupported riser model {expected_model!r}. "
            f"Supported: {sorted(RISER_TYPE_FOR_MODEL)}"
        )

    actual_riser = inspection.get("riser") or {}
    actual_riser_type = actual_riser.get("riserType")
    if actual_riser_type != expected_riser_type:
        type_name_actual = _riser_type_name(actual_riser_type)
        raise MeritPayloadError(
            f"Merit riser has riserType={actual_riser_type} "
            f"({type_name_actual}) but project says {expected_model} "
            f"(riserType={expected_riser_type}). "
            f"Check the riser record in Merit before uploading."
        )

    # ─────────────────────────────────────────────────────────────
    # Validate: template's inspection type matches what we asked for.
    # ─────────────────────────────────────────────────────────────
    expected_insp_type = INSPECTION_TYPE_FOR_KIND.get(expected_inspection_kind)
    if expected_insp_type is None:
        raise MeritPayloadError(
            f"Unsupported inspection kind {expected_inspection_kind!r}. "
            f"Supported: {sorted(set(INSPECTION_TYPE_FOR_KIND))}"
        )

    actual_type_raw = inspection.get("type")
    if isinstance(actual_type_raw, dict):
        actual_insp_type = actual_type_raw.get("id")
    else:
        actual_insp_type = actual_type_raw

    if actual_insp_type != expected_insp_type:
        raise MeritPayloadError(
            f"Merit template inspection type is {actual_insp_type} but "
            f"we asked for {expected_inspection_kind!r} "
            f"(type {expected_insp_type})."
        )

    # ─────────────────────────────────────────────────────────────
    # Reshape the inspection envelope so saveInspection accepts it.
    # ─────────────────────────────────────────────────────────────
    components = inspection.get("components")
    if not components:
        raise MeritPayloadError("Template has no components")

    # Ensure action is set (template doesn't include it, JS adds it)
    if not inspection.get("action"):
        inspection["action"] = "create"

    # type: template returns {"id": 2, "name": "Annual"}, save expects
    # just the id integer (JS does: type: _data.inspection.type.id).
    if isinstance(inspection.get("type"), dict):
        inspection["type"] = inspection["type"].get("id", expected_insp_type)

    # isNew: template includes it, save doesn't accept it
    # (JS never includes isNew in the post data)
    inspection.pop("isNew", None)

    inspection["dateCreated"] = (
        inspection_date_epoch
        if inspection_date_epoch is not None
        else _today_midnight_epoch()
    )
    # ─────────────────────────────────────────────────────────────
    # Fill the side and MT subComponents.
    # ─────────────────────────────────────────────────────────────
    if box_fill and box_config:
        box_sub = _get_sub_components(components, "box")
        if box_sub:
            _fill_side(box_sub, box_fill, box_config, "Box")

    if pin_fill and pin_config:
        pin_sub = _get_sub_components(components, "pin")
        if pin_sub:
            _fill_side(pin_sub, pin_fill, pin_config, "Pin")

    if mt_fill and mt_config:
        mt_sub = _get_sub_components(components, "mainTube")
        if mt_sub:
            _fill_maintube(mt_sub, mt_fill, mt_config)

    return payload


def _fill_side(merit_subs, fill_result, config, side_label):
    cell_values = fill_result.cell_values if fill_result else {}
    if not cell_values:
        return

    for our_code, comp_data in config.get("components", {}).items():
        merit_key = SIDE_COMPONENT_MAP.get(our_code)
        if not merit_key:
            continue
        merit_sub = merit_subs.get(merit_key)
        if not merit_sub:
            continue

        _set_condition(merit_sub, comp_data, cell_values)
        _set_notes(merit_sub, comp_data, cell_values)

        if our_code == "RH":
            continue

        _set_zone_fields(merit_sub, comp_data, cell_values, config)


def _fill_maintube(merit_subs, fill_result, config):
    cell_values = fill_result.cell_values if fill_result else {}
    if not cell_values:
        return

    for our_code, comp_data in config.get("components", {}).items():
        merit_key = MT_COMPONENT_MAP.get(our_code)
        if not merit_key:
            continue
        merit_sub = merit_subs.get(merit_key)
        if not merit_sub:
            continue

        _set_condition(merit_sub, comp_data, cell_values)
        _set_notes(merit_sub, comp_data, cell_values)


def _set_condition(merit_sub, comp_data, cell_values):
    overall_cell = comp_data.get("overall") or comp_data.get("condition")
    if not overall_cell:
        return
    value = cell_values.get(overall_cell)
    if value is None:
        return
    condition = merit_sub.get("condition")
    if condition is None:
        merit_sub["condition"] = {"id": _to_str(value)}
    else:
        condition["id"] = _to_str(value)


def _set_notes(merit_sub, comp_data, cell_values):
    notes_cell = comp_data.get("notes")
    if not notes_cell:
        return
    value = cell_values.get(notes_cell)
    if value is not None:
        merit_sub["notes"] = str(value)


def _set_zone_fields(merit_sub, comp_data, cell_values, config):
    """Write pre-repair zone readings to the Merit subComponent.

    Translates our internal zone names (A/B/C/D) to the Merit-side
    zone names defined per-subfield in ``config["merit_zone_maps"]``.

    For HMF risers and FT-H Pin, the map is absent and
    ``zone_map.get(our_zone, our_zone)`` falls back to identity
    (A→A, B→B, C→C) — preserving exact HMF behavior.

    For FT-H Box, e.g. our wall "B" → Merit's "B1", our wall "C" →
    Merit's "B2", our wall "D" → Merit's "C". Surface-finish fields
    (sg_pit, sg_scor): our "C" → Merit's "C1", our "D" → Merit's
    "C2".
    """
    zone_maps = config.get("merit_zone_maps", {})

    for our_key, merit_path in SUBFIELD_MAP.items():
        zone_dict = comp_data.get(our_key)
        if not zone_dict or not isinstance(zone_dict, dict):
            continue

        target = merit_sub
        for segment in merit_path:
            if target is None or segment not in target:
                target = None
                break
            target = target[segment]

        if target is None:
            continue

        # Per-subfield zone name map. Empty for HMF & FT-H Pin → identity.
        zone_map = zone_maps.get(our_key, {})

        for our_zone, cell in zone_dict.items():
            value = cell_values.get(cell)
            if value is None:
                continue

            merit_zone = zone_map.get(our_zone, our_zone)

            zone_entry = target.get(merit_zone)
            if isinstance(zone_entry, dict):
                zone_entry["id"] = _to_str(value)
            else:
                target[merit_zone] = {"id": _to_str(value)}


def _get_sub_components(components, key):
    comp = components.get(key)
    if not comp:
        return None
    return comp.get("subComponents")


def _to_str(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(int(value))
    return str(value).strip()


def _riser_type_name(riser_type) -> str:
    """Human-readable name for a Merit riserType enum value."""
    return {0: "FLANGE/HMF", 1: "MR6", 2: "FT-H"}.get(riser_type, "unknown")