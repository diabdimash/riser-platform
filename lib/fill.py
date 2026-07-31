"""Translate Extraction findings into a cell-coordinate -> value map.

This module owns the inheritance and routing rules from HMF Notation
Standard v0.7:

  Rule 1 - Component not mentioned:
     fill every cell with condition 5, notes="not inspected".

  Rule 2 - Component mentioned, no damage clauses:
     fill every sub-field with the stated condition.

  Rule 3 - Component mentioned with damage clauses AND zones:
     default-2 baseline, per-zone overrides per clause.

  Rule 4 - Multiple clauses on one component:
     each processed independently; max(existing, new) wins per cell.

  Rule 5 - Clause has no zones:
     SG no zones -> all SG zones (A,B on Box line)
     TB no zones -> all wall zones (A,B,C)
     LE no zones -> zone C (always; LE implies C)
     no location, no zones -> all zones of every routed sub-field

Additional:
  - LE always implies zone C; zones written after LE are ignored with warning.
  - TD always implies zone A; zones written after TD are ignored with warning.
  - SG/TB on Pin side, TD on Box side: clause dropped with warning.
  - IW/OW after SG: preserved in notes text, no routing effect.
  - LP is a pseudo-component; LP findings fold into MT's LTP sub-fields.
  - Condition lives on clauses; finding.condition = max(clause conditions).

Model-specific vocabulary (which damage codes are Pin-only, which
locations are Box-only, what zone-clamping rules apply, what
RH sub-components fold into the aggregated RH row, what damage names
render in notes) lives in lib/models/{hmf,fth}.py as ``ModelSpec``
instances. Each public entry point derives the spec from
``config["model"]`` and threads it through to internal helpers.
"""

from .config import DEFAULT_CONDITION
from .domain import Extraction, Finding, DamageClause, FillResult
from .models import get_spec
from .notation import (
    resolve_component,
    describe_finding,
    render_finding_lines,
    describe_clause,
    _lower_note,
    _cap_first,
)
from .sheet_configs.routing import NA, ALL
from .riser_model import get_riser_model


# Routing lookups go through the RiserModel front door, so model-name
# normalisation happens in exactly one place instead of once per registry.
# The model is resolved from the name already in hand at each call site;
# get_riser_model is cached, so this costs a dict lookup.
#
# These stay as module-level helpers rather than threading a RiserModel
# through fill.py's internals — that plumbing belongs with the wider
# fill.py cleanup, not here.

def routing_lookup(model_name, side, is_mt, damage, location):
    return get_riser_model(model_name).route(side, is_mt, damage, location)


def routing_lookup_lp(model_name, side, damage, location=None):
    return get_riser_model(model_name).route_lp(side, damage, location)


def routing_lookup_ss(model_name, side, damage, location=None):
    return get_riser_model(model_name).route_ss(side, damage, location)

import logging
logger = logging.getLogger(__name__)


# HMF spec used as the fallback when a config doesn't declare a model
# or declares an unknown model. The fallback preserves legacy behavior
# but emits a logger warning so the situation is visible in server
# logs — every real sheet config should declare a model.
_DEFAULT_SPEC = get_spec("HMF")


def _spec_from_config(config: dict):
    """Look up the ModelSpec for a sheet config.

    Falls back to the HMF spec if the config has no model key or
    declares an unknown model. The fallback preserves legacy behavior
    for hand-rolled configs in tests; production configs always
    declare a model and an unknown one indicates a bug somewhere,
    so we log a warning when we take the fallback path.
    """
    model = config.get("model") if isinstance(config, dict) else None
    if not model:
        logger.warning(
            "fill._spec_from_config: config has no 'model' key — "
            "falling back to HMF. Add a model key to suppress."
        )
        return _DEFAULT_SPEC
    spec = get_spec(model)
    if spec is None:
        logger.warning(
            "fill._spec_from_config: config declared unknown model "
            "%r — falling back to HMF.", model
        )
        return _DEFAULT_SPEC
    return spec


# All sub-field keys we know about.
SUB_FIELD_KEYS = (
    "wall", "sg_pit", "sg_scor",
    "isf_pit", "isf_scor",
    "ltp_pit", "ltp_scor",
)


# ------------------------------------------------------------------------
# Normalization: resolve aliases, fold LP into MT, drop cross-side qualifiers.
# ------------------------------------------------------------------------

def _classify_lp_clause(clause: DamageClause, side: str, model: str) -> str:
    """Route an LP clause to the correct LTP sub-field using the LP matrix.

    Returns "ltp_pit" or "ltp_scor". Falls back to "ltp_scor" if the
    matrix returns NA or the lookup fails.
    """
    result = routing_lookup_lp(model, side, clause.damage, clause.location)
    if result is None or result == NA:
        return "ltp_scor"  # safe default
    if isinstance(result, list) and len(result) == 1:
        return result[0]
    return "ltp_scor"


def _normalize_findings(extraction: Extraction, config: dict, warnings: list, spec):
    """Resolve aliases, validate qualifiers for this side, fold LP and SS into MT.

    Returns (findings, lp_transfers, worst_lp_cond, ss_transfers, worst_ss_cond).

    LP transfers are tuples (ltp_key, zones, condition) and route to
    LP's own ltp_pit/ltp_scor cells.

    SS transfers are tuples (cell_keys, clause, condition) where
    cell_keys is the routing matrix result (a list of MT sub-field
    keys like ["wall"] or ["wall", "isf_pit"], or the NA sentinel).
    SS clauses route to the SAME wall/isf_pit/isf_scor cells as MT,
    with the inspector's zones overridden to ["A"] (the SS section
    has only zone A). The original clause is preserved in the tuple
    so notes rendering can show the inspector's actual zones with
    the "Seal Sub" prefix.

    ``spec`` drives all model-specific validation: which qualifiers are
    side-restricted, which damage codes are side-restricted, and which
    qualifiers/damage codes clamp zones to a specific value. Passing
    the FT-H spec adds DPG as a Pin-only qualifier (clamped to zone A
    in the placeholder); passing HMF preserves legacy behavior.
    """
    side = config["side"]
    findings = []
    lp_transfers = []
    worst_lp_cond = None
    ss_transfers = []
    worst_ss_cond = None
    fl_transfers = []
    worst_fl_cond = None

    # Does this sheet config support Lifting Tool Profile sub-fields?
    # FT-H Box has no LP section on MT; HMF (both sides) and FT-H Pin do.
    # If the MT component has neither ltp_pit nor ltp_scor, LP findings
    # have no target and are dropped with a warning.
    mt_comp = config["components"].get("MT", {})
    template_has_lp = "ltp_pit" in mt_comp or "ltp_scor" in mt_comp

    for f in extraction.findings:
        raw_code = f.component or ""
        code = resolve_component(raw_code, spec)

        if code == "LP":
            if not template_has_lp:
                warnings.append(
                    f"LP finding dropped: this template ({config.get('model','?')} "
                    f"{side}) has no Lifting Tool Profile section."
                )
                continue
            lp_cond = f.condition
            if lp_cond is not None:
                if worst_lp_cond is None or lp_cond > worst_lp_cond:
                    worst_lp_cond = lp_cond
            # Each clause with damage becomes an LTP transfer
            lp_damage_clauses = [c for c in f.clauses if c.damage]
            if lp_damage_clauses:
                for clause in lp_damage_clauses:
                    ltp_key = _classify_lp_clause(clause, side, spec.name)
                    zones = clause.zones if clause.zones else ["A", "B", "C"]
                    lp_transfers.append((ltp_key, zones, clause.condition))
            else:
                # LP condition-only: Rule 2 inside LP means all LTP zones
                lp_transfers.append(("ltp_pit",  ["A","B","C"], lp_cond))
                lp_transfers.append(("ltp_scor", ["A","B","C"], lp_cond))
            lp_transfers.append(("__lp_finding__", f, lp_cond))
            continue

        if code == "SS":
            # SS is a pseudo-component (sister to LP) that exists only
            # on the FT-H Pin side. Its findings route to the SAME
            # wall/isf_pit/isf_scor cells as MT, with the inspector's
            # zones forced to A (the SS section has only zone A) and
            # the "Seal Sub" prefix in notes.
            mt_comp = config["components"].get("MT", {})
            template_supports_ss = (
                spec.name == "FTH"
                and side == "Pin"
                and "wall" in mt_comp
            )
            if not template_supports_ss:
                warnings.append(
                    f"SS finding dropped: this template "
                    f"({config.get('model','?')} {side}) has no Seal Sub "
                    f"section. SS is FT-H Pin only."
                )
                continue

            ss_cond = f.condition
            if ss_cond is not None:
                if worst_ss_cond is None or ss_cond > worst_ss_cond:
                    worst_ss_cond = ss_cond

            # Each SS clause routes via the SS matrix. Validate the
            # DP qualifier here: it's valid only on SS findings, but
            # the matrix already encodes which (damage, DP) pairs are
            # valid (only MD,DP); other combinations are NA.
            ss_damage_clauses = [c for c in f.clauses if c.damage]
            if ss_damage_clauses:
                for clause in ss_damage_clauses:
                    routed = routing_lookup_ss(
                        spec.name, side, clause.damage, clause.location,
                    )
                    if routed is None:
                        warnings.append(
                            f"SS: ({clause.damage!r}, {clause.location!r}) "
                            f"not in FT-H Pin SS routing matrix; clause "
                            f"dropped."
                        )
                        continue
                    if routed == NA:
                        warnings.append(
                            f"SS: ({clause.damage!r}, {clause.location!r}) "
                            f"is NA on FT-H Pin SS; clause dropped."
                        )
                        continue
                    ss_transfers.append(
                        (tuple(routed), clause, clause.condition)
                    )
            else:
                # SS condition-only (e.g. SS-2#): fill wall(A) with the
                # condition. This mirrors Rule 2 (no damage = fill all
                # sub-fields), but SS only has one cell so it's just wall.
                ss_transfers.append((("wall",), None, ss_cond))

            ss_transfers.append(("__ss_finding__", f, ss_cond))
            continue

        if code == "FL":
            # FL (Flange) is a pseudo-component (sister to LP/SS), available on
            # BOTH sides and BOTH models. Every FL finding -- any damage code,
            # any/no qualifier, any zone the inspector wrote -- lands on the
            # Main Tube WALL, zone A ONLY (even on HMF where wall has B/C). The
            # worst FL condition bumps MT's overall (like LP/SS). The
            # inspector's zones/locations appear only in the rendered notes.
            mt_comp = config["components"].get("MT", {})
            if "wall" not in mt_comp:
                warnings.append(
                    f"FL finding dropped: this template "
                    f"({config.get('model','?')} {side}) has no Main Tube "
                    f"wall section."
                )
                continue

            fl_cond = f.condition
            if fl_cond is not None:
                if worst_fl_cond is None or fl_cond > worst_fl_cond:
                    worst_fl_cond = fl_cond

            fl_damage_clauses = [c for c in f.clauses if c.damage]
            if fl_damage_clauses:
                # Every damage clause routes to wall (zone A forced at write).
                for clause in fl_damage_clauses:
                    fl_transfers.append((("wall",), clause, clause.condition))
            else:
                # FL condition-only (e.g. FL-2#): fill wall(A) with condition.
                fl_transfers.append((("wall",), None, fl_cond))

            fl_transfers.append(("__fl_finding__", f, fl_cond))
            continue

        # Validation: DP qualifier is SS-only. Strip it from any
        # non-SS clauses with a warning so the clause still has a
        # chance to route via its no-location matrix entry.
        for clause in f.clauses:
            if clause.location == "DP":
                warnings.append(
                    f"{code}: DP qualifier is only valid on SS "
                    f"(Seal Sub) findings; ignored on this component."
                )
                clause.location = None

        if code not in config["components"]:
            warnings.append(
                f"Finding for '{raw_code}' has no matching section in this "
                f"template; skipped."
            )
            continue

        # Validate location qualifiers and damage codes against this side.
        valid_clauses = []
        for clause in f.clauses:
            if not clause.damage:
                # Condition-only / note-only clause (e.g. "H1-2# <Seal
                # install>"). It routes to no cells — cell-filling only
                # considers clauses that carry a damage code — but it
                # MUST survive into the normalized finding so its
                # free-text note still reaches the notes cell. Dropping
                # it here is what made the generated sheet omit notes
                # that the findings table (which renders the un-normalized
                # finding) shows, and fall back to the default fit phrase.
                valid_clauses.append(clause)
                continue

            # Side-restricted location qualifiers (data-driven per spec).
            if clause.location in spec.box_only_locations and side != "Box":
                warnings.append(
                    f"{code}: {clause.location} qualifier is Box-only; "
                    f"clause dropped on {side} side."
                )
                continue
            if clause.location in spec.pin_only_locations and side != "Pin":
                warnings.append(
                    f"{code}: {clause.location} qualifier is Pin-only; "
                    f"clause dropped on {side} side."
                )
                continue

            # Side-restricted damage codes (data-driven per spec).
            # Today only TD is Pin-only; future models may add others.
            if clause.damage in spec.pin_only_damage and side != "Pin":
                # Look up the readable name for the warning text.
                dname = spec.damage_names.get(clause.damage, clause.damage)
                warnings.append(
                    f"{code}: {clause.damage} ({dname}) is Pin-only; "
                    f"clause dropped on {side} side."
                )
                continue

            # Location zone clamping (LE → C, DPG → A on FT-H placeholder).
            # Spec.location_zone_clamps maps each clamped location to its
            # forced zone list. Inspector-written zones that differ from
            # the clamp are dropped with a warning.
            if clause.location in spec.location_zone_clamps:
                forced = list(spec.location_zone_clamps[clause.location])
                if clause.zones and clause.zones != forced:
                    warnings.append(
                        f"{code}: {clause.location} always implies zone(s) "
                        f"{','.join(forced)}; zones {','.join(clause.zones)} "
                        f"ignored."
                    )
                clause.zones = forced

            # Damage zone clamping (TD → A). Same mechanism as locations.
            if clause.damage in spec.damage_zone_clamps:
                forced = list(spec.damage_zone_clamps[clause.damage])
                if clause.zones and clause.zones != forced:
                    warnings.append(
                        f"{code}: {clause.damage} always implies zone(s) "
                        f"{','.join(forced)}; zones {','.join(clause.zones)} "
                        f"ignored."
                    )
                clause.zones = forced

            valid_clauses.append(clause)

        normalized = Finding(
            component=code,
            condition=f.condition,
            clauses=valid_clauses,
            raw_text=f.raw_text,
            warnings=list(f.warnings),
        )
        # Propagate the RG marker (set by parse_finding when the raw
        # input was "RG-..."). Plain BM findings have no marker.
        if getattr(f, "_is_riser_guard", False):
            normalized._is_riser_guard = True
        # Propagate the empty-MT marker (bare "MT-"): the MAINTUBE notes cell
        # uses it to emit the inferred baseline line.
        if getattr(f, "_empty_mt_marker", False):
            normalized._empty_mt_marker = True
        findings.append(normalized)

    return (findings, lp_transfers, worst_lp_cond, ss_transfers,
            worst_ss_cond, fl_transfers, worst_fl_cond)


def _apply_lp_to_mt(findings: list, lp_transfers: list, worst_lp_cond,
                    config: dict, warnings: list):
    """Merge LP transfers into MT's finding, synthesizing MT if absent.
    Bumps MT's overall condition if LP is more severe, but preserves MT's
    original condition for its own clauses (so MT's own sub-fields don't
    accidentally inherit the bumped overall).
    """
    if not lp_transfers and worst_lp_cond is None:
        return findings

    mt = next((x for x in findings if x.component == "MT"), None)
    if mt is None:
        mt = Finding(component="MT", condition=worst_lp_cond, raw_text="(synthesized from LP)")
        findings.append(mt)
        mt._own_condition = DEFAULT_CONDITION
        # mt._own_condition = worst_lp_cond  # no pre-existing MT; this is MT's condition too
    else:
        # Save MT's original condition before any bumping, so per-clause writes
        # use it instead of the post-bump overall.
        mt._own_condition = mt.condition
        if worst_lp_cond is not None and (mt.condition is None or worst_lp_cond > mt.condition):
            mt.condition = worst_lp_cond

    mt._lp_transfers = list(lp_transfers)
    # Extract LP findings for notes
    mt._lp_findings = [item[1] for item in lp_transfers if item[0] == "__lp_finding__"]
    return findings


def _apply_ss_to_mt(findings: list, ss_transfers: list, worst_ss_cond,
                    config: dict, warnings: list):
    """Merge SS transfers into MT's finding, synthesizing MT if absent.

    SS findings route to the same wall/isf_pit/isf_scor cells as MT
    body findings. Like LP, the worst SS condition bumps MT's overall
    condition. Unlike LP, SS findings always write to zone A only
    (the SS subassembly has just one zone on the FT-H Pin sheet),
    regardless of the zones the inspector wrote on the marker.

    The original SS clauses are preserved on ``mt._ss_findings`` so
    the notes renderer can show the inspector's zones with the
    "Seal Sub" prefix.
    """
    if not ss_transfers and worst_ss_cond is None:
        return findings

    mt = next((x for x in findings if x.component == "MT"), None)
    if mt is None:
        mt = Finding(component="MT", condition=worst_ss_cond,
                     raw_text="(synthesized from SS)")
        findings.append(mt)
        # For a purely SS-synthesized MT, Rule 2's per-cell baseline
        # must stay at DEFAULT_CONDITION (2). SS specifies which cells
        # get the bumped condition via the routing matrix; cells
        # outside that matrix (e.g. isf_scor when SS Pit SG routes to
        # wall + isf_pit only) must NOT inherit the SS-bumped overall.
        # MT's overall-cell value is already bumped via the Finding's
        # condition field above.
        if not hasattr(mt, "_own_condition"):
            mt._own_condition = DEFAULT_CONDITION
    else:
        # Preserve MT's pre-bump condition for per-clause writes if not
        # already saved by _apply_lp_to_mt.
        if not hasattr(mt, "_own_condition"):
            mt._own_condition = mt.condition
        if worst_ss_cond is not None and (
            mt.condition is None or worst_ss_cond > mt.condition
        ):
            mt.condition = worst_ss_cond

    mt._ss_transfers = list(ss_transfers)
    mt._ss_findings = [
        item[1] for item in ss_transfers if item[0] == "__ss_finding__"
    ]
    return findings


def _apply_fl_to_mt(findings: list, fl_transfers: list, worst_fl_cond,
                    config: dict, warnings: list):
    """Merge FL (Flange) transfers into MT's finding, synthesizing MT if absent.

    FL is a pseudo-component (sister to LP/SS) on both sides and both models.
    Its findings route to MT's WALL cell, always zone A (regardless of the
    zones the inspector wrote), and the worst FL condition bumps MT's overall
    condition. The original FL findings are stashed on ``mt._fl_findings`` so
    the notes renderer can show the inspector's zones with a "Flange" prefix.
    """
    if not fl_transfers and worst_fl_cond is None:
        return findings

    mt = next((x for x in findings if x.component == "MT"), None)
    if mt is None:
        mt = Finding(component="MT", condition=worst_fl_cond,
                     raw_text="(synthesized from FL)")
        findings.append(mt)
        if not hasattr(mt, "_own_condition"):
            mt._own_condition = DEFAULT_CONDITION
    else:
        if not hasattr(mt, "_own_condition"):
            mt._own_condition = mt.condition
        if worst_fl_cond is not None and (
            mt.condition is None or worst_fl_cond > mt.condition
        ):
            mt.condition = worst_fl_cond

    mt._fl_transfers = list(fl_transfers)
    mt._fl_findings = [
        item[1] for item in fl_transfers if item[0] == "__fl_finding__"
    ]
    return findings


# ------------------------------------------------------------------------
# Rule 1: fill cells for components that were never mentioned.
# ------------------------------------------------------------------------

def _apply_rule_1(mentioned_codes: set, config: dict, cell_values: dict):
    """Fill unmentioned-component sections with 5s + 'not inspected' notes.

    RH is always implicitly mentioned (via the RFID line) and is exempt.
    """
    for code, comp in config["components"].items():
        if code in mentioned_codes or code == "RH":
            continue
        # Overall
        if "overall" in comp:
            cell_values[comp["overall"]] = 5
        # Notes
        if "notes" in comp:
            cell_values[comp["notes"]] = "not inspected"
        # Every sub-field cell = 5
        for key in SUB_FIELD_KEYS:
            if key in comp:
                for cell in comp[key].values():
                    cell_values[cell] = 5


# ------------------------------------------------------------------------
# Header / meta / RFID handling.
# ------------------------------------------------------------------------

def _fill_meta(extraction: Extraction, config: dict, cell_values: dict):
    """Write joint number + RFID into header cells, and RH notes."""
    if extraction.joint_number:
        cell_values[config["meta"]["serial"]] = extraction.joint_number
    # Per standard 8.4: check mark when present, X when absent.
    if extraction.rfid_present is True:
        cell_values[config["meta"]["rfid"]] = "\u2713"
    elif extraction.rfid_present is False:
        cell_values[config["meta"]["rfid"]] = "X"

    rh = config["components"].get("RH")
    if rh:
        # Overall stays blank (RFID status isn't a condition rating).
        if extraction.rfid_present is True:
            cell_values[rh["notes"]] = "RFID present"
        elif extraction.rfid_present is False:
            cell_values[rh["notes"]] = "RFID not present"


# ------------------------------------------------------------------------
# Notes-text augmentation for IW/OW.
# ------------------------------------------------------------------------

def _describe_ss_clause(clause: DamageClause, spec) -> str:
    """Render an SS clause for the notes cell.

    Differs from describe_clause for LE specifically: the SS subassembly's
    lead edge is labeled "D" in inspector vocabulary, not "C" as on
    line components. So `SS-3# Pit LE` renders as "pitting zone D"
    rather than "pitting on lead edge zone C".

    For SG / TB / DP / (none), the standard describe_clause output is
    correct — the zones the inspector wrote, plus the location's
    human-readable name where applicable. See ROUTING_PIN_SS in
    sheet_configs/routing/fth.py for the cell-routing matrix.
    """
    if clause.location == "LE":
        dname = (spec.damage_names if spec else {}).get(clause.damage, clause.damage)
        text = f"{dname} found in zone D"
        # Preserve any in-clause free-text note, exactly as describe_clause
        # does. Without this, "SS-3# MD LE <note>" silently drops the note.
        if clause.note:
            text += f" ({_lower_note(clause.note)})"
        return text
    return describe_clause(clause, spec=spec)


def _notes_with_annotations(finding: Finding, side: str = "Box", spec=None) -> str:
    """Build the notes-cell text for a finding.

    For non-MT findings: plain ``describe_finding`` output (unchanged).

    For MT findings: every clause gets a component-name prefix so the
    sheet reader can tell which logical component the comment is
    about. The MT body's own clauses get "Main Box Connector" or
    "Main Pin Connector" depending on side. Any LP findings stashed
    in ``_lp_findings`` (folded in by ``_apply_lp_to_mt``) get
    "Lifting Tool Profile". Any SS findings stashed in ``_ss_findings``
    (folded in by ``_apply_ss_to_mt``) get "Seal Sub". All clauses
    are then interleaved and sorted by condition descending so the
    reader sees the worst issues first regardless of which component
    they came from.

    Example output for an MT finding with MT-body damage, LP findings,
    and SS findings on the PIN side:
        Condition 4: Lifting Tool Profile - mechanical damage zone A,C
        Condition 3: Main Pin Connector - corrosion zone C
        Condition 3: Seal Sub - pitting zone D
        Condition 2: Main Pin Connector - galling zone B

    ``spec`` selects per-model vocabulary for damage/location names —
    e.g. FT-H's DPG renders as "dowel pin groove" only when the FT-H
    spec is passed. Defaults to HMF if None.
    """
    is_mt = (finding.component == "MT")
    if not is_mt:
        return describe_finding(finding, spec=spec)

    mt_prefix = "Main Box Connector" if side == "Box" else "Main Pin Connector"
    lp_prefix = "Lifting Tool Profile"
    ss_prefix = "Seal Sub"
    fl_prefix = "Flange"

    # ONE renderer for every contributor. Each finding's line(s) come from
    # render_finding_lines() — the same function the findings table uses —
    # tagged with their condition; we pool them across MT body + LP + SS and
    # sort worst-first, exactly as the previous per-item assembly did.
    lp_findings = getattr(finding, "_lp_findings", None) or []
    ss_findings = getattr(finding, "_ss_findings", None) or []
    fl_findings = getattr(finding, "_fl_findings", None) or []
    has_mt_damage = any(c.damage for c in finding.clauses)
    has_mt_notes = any((not c.damage and c.note) for c in finding.clauses)

    # MT body with no damage and no LP/SS folded in: render the plain
    # condition-only MT line with the side prefix (unchanged shortcut).
    if not has_mt_damage and not lp_findings and not ss_findings and not fl_findings:
        return describe_finding(finding, prefix=mt_prefix, spec=spec)

    # Inferred MT baseline line. Only when the inspector explicitly wrote a
    # bare empty "MT-" (recorded as _empty_mt_marker) AND Seal Sub findings
    # fold into this cell: lead the notes with a baseline "found fit" line so
    # the reader sees the Main Pin/Box Connector was inspected. A purely
    # synthesized MT (no explicit marker) gets no such line.
    inferred_line = None
    if getattr(finding, "_empty_mt_marker", False) and (ss_findings or fl_findings):
        from .notation import _DEFAULT_FIT_PHRASE
        inferred_line = (
            f"Condition {DEFAULT_CONDITION}: {mt_prefix} - {_DEFAULT_FIT_PHRASE}"
        )

    pool = []
    # MT body contributes ONLY its damage clauses here. When it has damage,
    # render_finding_lines also carries the MT free-text note on the last MT
    # line, so we must not append it again; a condition-only MT body adds no
    # its note(s) as their own line(s); a bare condition-only MT adds nothing
    # here (its baseline is handled by the shortcut / inferred_line).
    if has_mt_damage or has_mt_notes:
        pool += render_finding_lines(finding, prefix=mt_prefix, spec=spec)
    for lp_f in lp_findings:
        pool += render_finding_lines(lp_f, prefix=lp_prefix, spec=spec)
    for ss_f in ss_findings:
        pool += render_finding_lines(
            ss_f, prefix=ss_prefix, spec=spec, clause_renderer=_describe_ss_clause
        )
    for fl_f in fl_findings:
        pool += render_finding_lines(fl_f, prefix=fl_prefix, spec=spec)

    # Worst-first; stable sort keeps equal-condition order MT < LP < SS.
    pool.sort(key=lambda t: -t[0])
    lines = [text for _cond, text in pool]

    if inferred_line:
        lines.insert(0, inferred_line)

    return "\n".join(lines)


# ------------------------------------------------------------------------
# Per-component fill: Rule 2 / 3 / 4 / 5.
# ------------------------------------------------------------------------

def _summarize_clauses(f) -> str:
    """One-line clause summary for warning messages.

    Returns a string like '[Pit DPG]' or '[Pit B, Cor C, MD D]' or
    '[condition-only]' if the finding has no damage clauses.
    """
    if not f.clauses:
        return "[condition-only]"
    parts = []
    for c in f.clauses:
        bits = [c.damage]
        if c.location:
            bits.append(c.location)
        if c.zones:
            bits.append(",".join(c.zones))
        parts.append(" ".join(bits))
    return "[" + "; ".join(parts) + "]"


def _fill_component(f: Finding, config: dict, cell_values: dict, warnings: list, spec):
    """Fill cells for a single component finding (already side-validated).

    ``spec`` selects per-model vocabulary used in notes rendering.
    """
    code = f.component
    comp = config["components"][code]
    side = config["side"]
    is_mt = (code == "MT")
    overall_cell_cond = f.condition if f.condition is not None else DEFAULT_CONDITION

    # Condition 0 = component is missing → fill everything with 5
    if f.condition == 0:
        cell_values[comp["overall"]] = 5
        if code != "RH":
            cell_values[comp["notes"]] = "Condition 5: component is missing"
        for key in SUB_FIELD_KEYS:
            if key in comp:
                for cell in comp[key].values():
                    cell_values[cell] = 5
        return

    # NA = component not installed → leave condition cells blank and
    # surface only the "not installed" sentence in the notes cell.
    if getattr(f, "_not_installed", False):
        if code != "RH":
            cell_values[comp["notes"]] = _notes_with_annotations(f, side, spec=spec)
        return

    # For MT, own clauses use the pre-LP-bump condition if we stashed one.
    own_cond = getattr(f, "_own_condition", None)
    if own_cond is None:
        own_cond = overall_cell_cond

    # Overall + Notes
    cell_values[comp["overall"]] = overall_cell_cond
    if code != "RH":
        cell_values[comp["notes"]] = _notes_with_annotations(f, side, spec=spec)

    # Pre-fill all sub-fields with default-2 baseline.
    for key in SUB_FIELD_KEYS:
        if key in comp:
            for cell in comp[key].values():
                cell_values[cell] = DEFAULT_CONDITION

    # Rule 2: no damage clauses -> fill all sub-fields with condition.
    # A clause with damage="" is condition-only (e.g. K-2#).
    damage_clauses = [c for c in f.clauses if c.damage]
    if not damage_clauses:
        for key in SUB_FIELD_KEYS:
            if key in comp:
                for cell in comp[key].values():
                    cell_values[cell] = own_cond
        _apply_lp_transfers(f, comp, cell_values, warnings)
        _apply_ss_transfers(f, comp, cell_values, warnings)
        _apply_fl_transfers(f, comp, cell_values, warnings)
        return

    # Rules 3/4/5: process each damage clause.
    for clause in damage_clauses:
        _apply_clause(f, clause, comp, side, is_mt, own_cond, cell_values, warnings, spec)

    _apply_lp_transfers(f, comp, cell_values, warnings)
    _apply_ss_transfers(f, comp, cell_values, warnings)
    _apply_fl_transfers(f, comp, cell_values, warnings)


def _apply_clause(f: Finding, clause: DamageClause, comp: dict,
                  side: str, is_mt: bool, overall_cond: int,
                  cell_values: dict, warnings: list, spec):
    """Apply one damage clause to the component's sub-fields.

    Uses clause.condition (per-clause) for cell values, not overall_cond.
    overall_cond is kept for backward compatibility but clause.condition
    takes priority when present.

    ``spec`` is used to select the correct routing matrix (HMF or
    FT-H). The two models have independent matrices.

    "Slick" is recognized as a damage code by the parser but has no
    routing — it's a notes-only marker on BM/RG findings (see
    notation.describe_finding's Slick handling). Skip it before
    consulting the matrices to avoid spurious "no routing entry" warnings.
    """
    if clause.damage == "Slick":
        return

    # Per-clause condition takes priority; fall back to overall
    clause_cond = clause.condition if clause.condition is not None else overall_cond

    target_keys = routing_lookup(spec.name, side, is_mt, clause.damage, clause.location)

    if target_keys is None:
        warnings.append(
            f"{f.component}: no routing entry for damage='{clause.damage}' "
            f"location='{clause.location}'; clause ignored."
        )
        return
    if target_keys == NA:
        warnings.append(
            f"{f.component}: ({clause.damage}, {clause.location}) is NA per "
            f"the matrices; clause ignored."
        )
        return

    # Expand the ALL sentinel to every sub-field the component actually has
    if target_keys == ALL:
        target_keys = [
            k for k in comp
            if k not in ("overall", "notes", "name") and isinstance(comp[k], dict)
        ]

    # Determine the zones to fill. Rule 5 fallbacks:
    zones = clause.zones
    if not zones:
        zones = _rule5_fallback_zones(clause, target_keys, side, is_mt, warnings, f.component)
        if not zones:
            return

    # LE zone is component-specific. The universal LE → ["C"] clamp at
    # normalize-time is right for multi-zone-wall components on HMF
    # (zones A/B/C → C) but wrong elsewhere:
    #   * FT-H Box line: wall has A/B/C/D → lead edge is D
    #   * MT (any model): wall has only A   → lead edge is A
    # Resolve from the component itself: LE means the alphabetically-
    # last available zone of the wall sub-field, which gives C, D, or
    # A automatically per the component's geometry. SS LE is handled
    # separately by _apply_ss_transfers (always zone A) and doesn't
    # reach this code path.
    if clause.location == "LE":
        wall = comp.get("wall", {})
        if wall:
            zones = [max(wall.keys())]

    # Write to each target sub-field, intersecting with available zones on that
    # sub-field (e.g. Box sg_pit has only A/B, so zone C is silently skipped
    # for sg_pit — but it might still get written to wall).
    #
    # Track which inspector-written zones found at least one valid sub-field
    # so we can warn when a zone was completely unused (FT-H MT has only
    # zone A; an inspector writing zones B/C/D on MT would silently lose data
    # without this check).
    inspector_wrote_zones = bool(clause.zones)
    zones_used_anywhere = set()
    for tk in target_keys:
        if tk not in comp:
            warnings.append(
                f"{f.component}: sub-field '{tk}' (for damage '{clause.damage}') "
                f"does not exist on this component; skipped."
            )
            continue
        available = comp[tk]
        for z in zones:
            if z not in available:
                continue
            zones_used_anywhere.add(z)
            # Worse (higher) condition always wins, regardless of clause order
            existing = cell_values.get(available[z], 0)
            cell_values[available[z]] = max(existing, clause_cond)

    # If the inspector explicitly wrote zones, warn for any that didn't
    # match a single available sub-field. Rule 5 fallback zones don't
    # trigger this warning — only zones the inspector explicitly wrote.
    if inspector_wrote_zones:
        unused = [z for z in clause.zones if z not in zones_used_anywhere]
        if unused:
            loc_str = f" {clause.location}" if clause.location else ""
            warnings.append(
                f"{f.component}: zone(s) {','.join(unused)} not valid for "
                f"damage '{clause.damage}'{loc_str} on this component; ignored."
            )


def _rule5_fallback_zones(clause: DamageClause, target_keys: list,
                          side: str, is_mt: bool, warnings: list, comp_code: str):
    """Return the zones to fill when a clause has no zones.

    Per standard 8.3 Rule 5:
      SG no zones   -> all SG zones (A,B on Box line)
      TB no zones   -> all wall zones (A,B,C)
      LE no zones   -> zone C  (already set by _normalize_findings; shouldn't reach here)
      no location   -> all zones of every routed sub-field
    """
    loc = clause.location
    if loc == "LE":
        return ["C"]  # safety net; normalization should have set this already
    warnings.append(
        f"{comp_code}: Rule 5 fallback applied for {clause.damage}"
        f"{' '+loc if loc else ''} (no zones given)."
    )
    if loc == "SG":
        return ["A", "B"]         # Box SG only has A,B
    if loc == "TB":
        return ["A", "B", "C"]
    # No location: fill all zones of every target sub-field.
    # Union of available zones across the target sub-fields is A/B/C.
    return ["A", "B", "C"]


def _apply_lp_transfers(f: Finding, comp: dict, cell_values: dict, warnings: list):
    """If this finding is MT and has LP transfers stashed, apply them to LTP."""
    transfers = getattr(f, "_lp_transfers", None)
    if not transfers:
        return
    for ltp_key, zones, lp_cond in transfers:
        if ltp_key == "__lp_finding__":
            continue  # sentinel for notes, not a real cell transfer
        if ltp_key not in comp:
            warnings.append(
                f"MT: LTP sub-field '{ltp_key}' not in this template; "
                f"LP finding skipped."
            )
            continue
        available = comp[ltp_key]
        for z in zones:
            if z in available:
                # Worse condition always wins, regardless of clause order
                existing = cell_values.get(available[z], 0)
                cell_values[available[z]] = max(existing, lp_cond)


def _apply_ss_transfers(f: Finding, comp: dict, cell_values: dict, warnings: list):
    """If this finding is MT and has SS transfers stashed, apply them.

    SS clauses route to MT's own wall/isf_pit/isf_scor cells, always
    at zone A (the SS section has only that zone). The routing matrix
    (ROUTING_PIN_SS) is consulted in _normalize_findings; here we just
    write to whichever cell keys came back.
    """
    transfers = getattr(f, "_ss_transfers", None)
    if not transfers:
        return
    for entry in transfers:
        # First element is either the sentinel string "__ss_finding__"
        # or a tuple of cell keys; the layout determines which.
        first = entry[0]
        if first == "__ss_finding__":
            continue  # sentinel for notes, not a real cell transfer
        cell_keys, _clause, ss_cond = entry
        for ck in cell_keys:
            if ck not in comp:
                warnings.append(
                    f"MT: SS routed to sub-field '{ck}' not in this "
                    f"template; SS clause skipped."
                )
                continue
            available = comp[ck]
            # SS always writes to zone A — the section has only A
            # regardless of the inspector's notation. The inspector's
            # zones appear only in the rendered notes text.
            if "A" not in available:
                warnings.append(
                    f"MT: sub-field '{ck}' has no zone A in this "
                    f"template; SS clause skipped."
                )
                continue
            existing = cell_values.get(available["A"], 0)
            cell_values[available["A"]] = max(existing, ss_cond or 0)


def _apply_fl_transfers(f: Finding, comp: dict, cell_values: dict, warnings: list):
    """If this finding is MT and has FL (Flange) transfers stashed, apply them.

    FL clauses always write to MT's wall cell at zone A ONLY -- even on HMF
    where wall has zones B/C. The inspector's zones appear only in the
    rendered notes text.
    """
    transfers = getattr(f, "_fl_transfers", None)
    if not transfers:
        return
    for entry in transfers:
        first = entry[0]
        if first == "__fl_finding__":
            continue  # sentinel for notes, not a real cell transfer
        cell_keys, _clause, fl_cond = entry
        for ck in cell_keys:
            if ck not in comp:
                warnings.append(
                    f"MT: FL routed to sub-field '{ck}' not in this "
                    f"template; FL clause skipped."
                )
                continue
            available = comp[ck]
            if "A" not in available:
                warnings.append(
                    f"MT: sub-field '{ck}' has no zone A in this "
                    f"template; FL clause skipped."
                )
                continue
            existing = cell_values.get(available["A"], 0)
            cell_values[available["A"]] = max(existing, fl_cond or 0)


# ------------------------------------------------------------------------
# Public entry point.
# ------------------------------------------------------------------------

def render_finding_portions(findings, config, spec):
    """Map each finding's raw marking -> the exact text it contributes to
    the sheet (its 'portion'), using the SAME normalizer + renderer the
    sheet uses. LP and SS appear as their own entries (their folded
    "Lifting Tool Profile" / "Seal Sub" lines). This is what the findings
    table renders so each row shows that finding's real sheet line.

    Returns (portion_by_raw, dropped_raws):
      portion_by_raw : {raw_text -> portion text (may be "")}
      dropped_raws   : set of raw_texts whose finding is dropped on this side
    """
    ext = Extraction(findings=list(findings))
    w = []
    norm, lpt, wlp, sst, wss, flt, wfl = _normalize_findings(ext, config, w, spec)
    norm = _apply_lp_to_mt(norm, lpt, wlp, config, w)
    norm = _apply_ss_to_mt(norm, sst, wss, config, w)
    norm = _apply_fl_to_mt(norm, flt, wfl, config, w)

    side = config.get("side", "")
    mt_prefix = "Main Box Connector" if side == "Box" else "Main Pin Connector"

    def joined(fnd, **kw):
        return "\n".join(t for _c, t in render_finding_lines(fnd, spec=spec, **kw))

    portion = {}
    kept = set()
    for f in norm:
        rt = f.raw_text or ""
        if f.component == "MT":
            has_dmg = any(c.damage for c in f.clauses)
            lp = getattr(f, "_lp_findings", None) or []
            ss = getattr(f, "_ss_findings", None) or []
            fl = getattr(f, "_fl_findings", None) or []
            if has_dmg:
                portion[rt] = joined(f, prefix=mt_prefix); kept.add(rt)
            elif not lp and not ss and not fl:
                portion[rt] = describe_finding(f, prefix=mt_prefix, spec=spec); kept.add(rt)
            elif getattr(f, "_empty_mt_marker", False) and (ss or fl):
                # Explicit empty "MT-" with SS folded in: this row's
                # contribution to the cell is the inferred baseline line
                # (same one the sheet leads with), not a blank.
                from .notation import _DEFAULT_FIT_PHRASE
                portion[rt] = (
                    f"Condition {DEFAULT_CONDITION}: {mt_prefix} - {_DEFAULT_FIT_PHRASE}"
                )
                kept.add(rt)
            elif not rt.startswith("(synthesized"):
                # MT body has only free-text notes (no damage) with LP/SS/FL
                # folded in: render the note(s) as their own line(s),
                # consistent with the sheet (no grouped parenthetical).
                has_note = any((not c.damage and c.note) for c in f.clauses)
                portion[rt] = joined(f, prefix=mt_prefix) if has_note else ""
                kept.add(rt)
            for lpf in lp:
                portion[lpf.raw_text or ""] = joined(
                    lpf, prefix="Lifting Tool Profile")
                kept.add(lpf.raw_text or "")
            for ssf in ss:
                portion[ssf.raw_text or ""] = joined(
                    ssf, prefix="Seal Sub",
                    clause_renderer=_describe_ss_clause)
                kept.add(ssf.raw_text or "")
            for flf in fl:
                portion[flf.raw_text or ""] = joined(flf, prefix="Flange")
                kept.add(flf.raw_text or "")
        else:
            portion[rt] = describe_finding(f, spec=spec); kept.add(rt)

    dropped = set()
    for f in findings:
        rt = f.raw_text or ""
        if rt and rt not in kept:
            dropped.add(rt)
    return portion, dropped


def build_fill(extraction: Extraction, config: dict) -> FillResult:
    """Translate an Extraction into a cell-coordinate -> value map.

    Used for BOX and PIN photos (line components + MT).
    For RH photos, use build_rh_fill instead.

    The spec is derived from ``config["model"]`` and threaded through to
    internal helpers. Configs without a model key fall back to HMF.
    """
    spec = _spec_from_config(config)
    cell_values = {}
    warnings = list(extraction.warnings or [])

    _fill_meta(extraction, config, cell_values)

    (findings, lp_transfers, worst_lp, ss_transfers, worst_ss,
     fl_transfers, worst_fl) = _normalize_findings(
        extraction, config, warnings, spec
    )
    findings = _apply_lp_to_mt(findings, lp_transfers, worst_lp, config, warnings)
    findings = _apply_ss_to_mt(findings, ss_transfers, worst_ss, config, warnings)
    findings = _apply_fl_to_mt(findings, fl_transfers, worst_fl, config, warnings)

    mentioned_codes = {f.component for f in findings}
    # RH is special; see _apply_rule_1 for exemption.

    # Rule 1: unmentioned components get 5 + "not inspected"
    _apply_rule_1(mentioned_codes, config, cell_values)

    # Detect duplicate component findings BEFORE filling.
    #
    # The vision prompt explicitly tells the model NOT to merge two
    # component-prefixed rows into one finding ("DO NOT merge content
    # from two component-prefixed rows into one finding"), so it is
    # legitimate for an extraction to contain two findings with the
    # same component code. _fill_component overwrites silently in that
    # case — last finding's data wins and earlier data is lost.
    #
    # We do not change that behavior here (the right merge semantics
    # are component- and clause-dependent and would change HMF results),
    # but we surface a clear warning so QA can verify the kept finding
    # is the one that should win, and so inspectors can be told to
    # write only one row per component.
    seen_components = {}
    for f in findings:
        if f.component in seen_components:
            prev = seen_components[f.component]
            warnings.append(
                f"{f.component}: duplicate finding on this photo — "
                f"only the last one is kept "
                f"(kept: condition {f.condition}, "
                f"clauses {_summarize_clauses(f)}; "
                f"dropped: condition {prev.condition}, "
                f"clauses {_summarize_clauses(prev)})"
            )
        seen_components[f.component] = f

    # Each mentioned component: Rule 2 / 3 / 4 / 5
    for f in findings:
        _fill_component(f, config, cell_values, warnings, spec)

    # Collect per-finding warnings into top-level warnings
    for f in findings:
        if f.warnings:
            warnings.extend(f"{f.component}: {w}" for w in f.warnings)

    return FillResult(cell_values=cell_values, warnings=warnings)


# ------------------------------------------------------------------------
# RH photo fill.
#
# Each RH photo (RH BOX or RH PIN) fills TWO things:
#   1. The side-specific sheet's RH row + RFID  (build_rh_side_fill)
#   2. A contribution toward the MAIN TUBE sheet (build_maintube_fill,
#      which needs BOTH RH photos to produce the final result)
#
# Which components count as RH sub-components (folding into the
# aggregated RH row) and which are whole-joint items (BM, EC routed to
# the MAIN TUBE sheet) is now driven by the model spec:
#   * spec.rh_subcomponents
#   * spec.rh_whole_joint
#   * spec.rh_subcomponent_names
# ------------------------------------------------------------------------


def build_rh_side_fill(extraction, side_config):
    """Fill the side-specific sheet's RH row + RFID from one RH photo.

    EVERYTHING on the RH photo (TI, SL, ARK, TC, LC, BM, EC) goes into the
    single RH row on the side sheet. Overall = worst condition across all
    of them. Notes = all findings listed as text.

    The MAIN TUBE sheet separates them into RH/BM/EC rows — that's handled
    by build_maintube_fill, not here.

    The spec is derived from ``side_config["model"]`` so model-specific
    RH composition (which sub-components fold into the aggregated RH row)
    and damage vocabulary (``spec.damage_names`` for rendered text) come
    from the spec rather than module-level constants.

    Returns a FillResult for the side-specific sheet.
    """
    spec = _spec_from_config(side_config)
    cell_values = {}
    warnings = list(extraction.warnings or [])

    # Serial + RFID header first
    _fill_meta(extraction, side_config, cell_values)

    rh_comp = side_config["components"].get("RH")
    if not rh_comp:
        return FillResult(cell_values=cell_values, warnings=warnings)

    # Whole-joint items (BM / EC / RG) are intentionally NOT folded into
    # the side-sheet RH row; they appear only on the MAIN TUBE sheet.
    rh_aggregated = spec.rh_subcomponents
    side = side_config.get("side", "")

    # Filter findings to RH-aggregated components AND validate that
    # each one is allowed on this side. TI/SL on Box, RW on Pin, etc.
    # get dropped with a warning so the QA reviewer sees the inspector
    # painted the wrong code (or photographed the wrong side).
    all_findings = []
    for f in extraction.findings:
        resolved = resolve_component(f.component or "", spec).upper()
        if resolved not in rh_aggregated:
            continue
        if resolved in spec.box_only_components and side != "Box":
            warnings.append(
                f"{resolved}: this component is Box-only; finding dropped "
                f"on the {side} side."
            )
            continue
        if resolved in spec.pin_only_components and side != "Pin":
            warnings.append(
                f"{resolved}: this component is Pin-only; finding dropped "
                f"on the {side} side."
            )
            continue
        all_findings.append(f)

    if all_findings:
        # Sort by condition descending (highest first).
        # Condition 0 (missing) is treated as 5 for sorting and overall.
        def _effective_cond(f):
            # NA / not-installed contributes no condition and must never
            # become 5; it is excluded from the worst-condition aggregate.
            if getattr(f, "_not_installed", False):
                return None
            c = f.condition or 0
            return 5 if c == 0 else c

        all_findings.sort(key=lambda f: -(_effective_cond(f) or 0))

        # Worst condition: 0 → 5; NA findings excluded entirely.
        conditions = [c for c in (_effective_cond(f) for f in all_findings)
                      if c is not None]
        worst = max(conditions) if conditions else None
        if worst is not None:
            cell_values[rh_comp["overall"]] = worst

        # Build notes. Each component on its own line.
        # Names for non-BM components come from spec.rh_subcomponent_names
        # (TI/SL/ARK/TC/LC) plus the per-model whole-joint names below.
        # BM findings go through describe_finding too — it handles
        # RG/Slick auto-prefixing, so a riser-guard or slick-joint
        # finding renders correctly here without special-casing.
        whole_joint_names = {
            "BM": "Buoyancy Module",
            "EC": "External Coating",
        }
        all_names = {**spec.rh_subcomponent_names, **whole_joint_names}
        notes_lines = []
        for f in all_findings:
            resolved = resolve_component(f.component, spec)
            # BM findings (including ones aliased from RG) — describe_finding
            # picks "Riser Guard, no buoyancy" / "Slick Joint, no buoyancy"
            # automatically when applicable, falling back to the row label.
            if resolved == "BM":
                notes_lines.append(
                    describe_finding(f, prefix="Buoyancy Module", spec=spec)
                )
                continue

            name = all_names.get(resolved, f.component)

            # NA / not-installed: render the humanized sentence (same path as
            # the BM branch via describe_finding) rather than a "Condition ?"
            # line. describe_finding emits "{name} - This component was not
            # installed at the time of the inspection."
            if getattr(f, "_not_installed", False):
                notes_lines.append(describe_finding(f, prefix=name, spec=spec))
                continue

            # Condition 0 = missing
            if f.condition == 0:
                notes_lines.append(f"Condition 5: {name} - component is missing")
                continue

            cond = f.condition if f.condition is not None else "?"
            damage_clauses = [c for c in f.clauses if c.damage]
            # Free-text notes on condition-only clauses (no damage code).
            # Used heavily by SL/ARK findings (e.g. `SL-4# <NOT ENGAGED>`),
            # where the failure mode is in the note rather than a damage code.
            condition_only_clauses = [
                c for c in f.clauses if not c.damage and c.note
            ]

            # Format: "Condition X: Name - description" per clause/note.
            # Mirrors the MT/LP/SS section formatting on the same sheet,
            # so the whole document reads consistently. Each damage
            # clause becomes its own line via describe_clause, which
            # renders zones, location qualifiers (e.g. "on seal groove
            # zone B"), and in-clause notes. Condition-only notes use
            # the dash separator too rather than the old parens form.
            for c in damage_clauses:
                c_cond = c.condition if c.condition is not None else cond
                notes_lines.append(
                    f"Condition {c_cond}: {name} - {describe_clause(c, spec=spec)}"
                )
            for c in condition_only_clauses:
                c_cond = c.condition if c.condition is not None else cond
                notes_lines.append(
                    f"Condition {c_cond}: {name} - {_lower_note(c.note)}"
                )

            if not damage_clauses and not condition_only_clauses:
                # Clean baseline — no damage codes, no free-text notes.
                # Apply the system-wide default-fit phrase when the
                # condition is 1 or 2 (the "OK" range) and the finding
                # is a single clause. Same rule as describe_finding's
                # no-damage branch; we duplicate it here because RH
                # components render inline (not through describe_finding).
                if cond in (1, 2) and len(f.clauses) <= 1:
                    from .notation import _DEFAULT_FIT_PHRASE
                    notes_lines.append(
                        f"Condition {cond}: {name} - {_DEFAULT_FIT_PHRASE}"
                    )
                else:
                    notes_lines.append(f"Condition {cond}: {name}")

        if extraction.rfid_present is True:
            notes_lines.append("RFID present")
        elif extraction.rfid_present is False:
            notes_lines.append("RFID not present")

        cell_values[rh_comp["notes"]] = "\n".join(notes_lines)

    return FillResult(cell_values=cell_values, warnings=warnings)


def build_maintube_fill(rh_box_ex, rh_pin_ex, mt_config):
    """Fill the MAIN TUBE sheet from BOTH RH photos combined.

    Arguments:
        rh_box_ex: Extraction from the RH BOX photo (or None if missing)
        rh_pin_ex: Extraction from the RH PIN photo (or None if missing)
        mt_config: the MAIN TUBE config dict

    The spec is derived from ``mt_config["model"]`` and threaded through
    to internal helpers. Configs without a model key fall back to HMF.

    Returns a FillResult for the MAIN TUBE sheet.
    """
    cell_values = {}
    warnings = []

    if mt_config is None:
        return FillResult(cell_values={}, warnings=["No MAIN TUBE config"])

    spec = _spec_from_config(mt_config)
    mt_comps = mt_config["components"]

    # Serial number from whichever RH photo has it
    serial = None
    for ex in (rh_box_ex, rh_pin_ex):
        if ex and ex.joint_number:
            serial = ex.joint_number
            break
    if serial:
        cell_values[mt_config["meta"]["serial"]] = serial

    # RFID from whichever RH photo has it (they should match; take first)
    for ex in (rh_box_ex, rh_pin_ex):
        if ex and ex.rfid_present is not None:
            if ex.rfid_present:
                cell_values[mt_config["meta"]["rfid"]] = "\u2713"
            else:
                cell_values[mt_config["meta"]["rfid"]] = "X"
            break

    # ---- RH row: always condition 0 on the MAIN TUBE sheet ----
    # The side sheets already show each side's RH sub-components in
    # detail; on the joint-level MAIN TUBE sheet the aggregate RH row is
    # always written as condition 0. BM and EC rows fill normally below.
    rh_mt = mt_comps.get("RH")
    if rh_mt:
        rh_cell = rh_mt.get("condition") or rh_mt.get("overall")
        if rh_cell:
            cell_values[rh_cell] = 0

    # ---- BM row: from both sides ----
    # BM and RG (Riser Guard) are mutually exclusive at the joint
    # level; both route to this single row. The _is_riser_guard
    # dynamic attr on the Finding tells us which one the inspector
    # wrote so the comment text reflects it.
    bm_mt = mt_comps.get("BM")
    if bm_mt:
        all_conditions = []
        notes_lines = []

        for side_label, ex in [("Box", rh_box_ex), ("Pin", rh_pin_ex)]:
            if ex is None:
                continue
            # Resolve aliases so RG findings show up here too.
            bm_findings = [
                f for f in ex.findings
                if resolve_component(f.component or "", spec).upper() == "BM"
            ]
            for f in bm_findings:
                eff_cond = 5 if f.condition == 0 else f.condition
                if eff_cond is not None:
                    all_conditions.append(eff_cond)
                # The MainTube BM row header already says "Buoyancy Module"
                # so no fallback prefix is needed; describe_finding picks
                # the RG/Slick prefix automatically when applicable.
                notes_lines.append(
                    f"{side_label}:\n{describe_finding(f, spec=spec)}"
                )

        if all_conditions:
            cell_values[bm_mt["condition"]] = max(all_conditions)
        if notes_lines:
            cell_values[bm_mt["notes"]] = "\n".join(notes_lines)

    # ---- EC row: from both sides ----
    ec_mt = mt_comps.get("EC")
    if ec_mt:
        all_conditions = []
        notes_lines = []

        for side_label, ex in [("Box", rh_box_ex), ("Pin", rh_pin_ex)]:
            if ex is None:
                continue
            ec_findings = [
                f for f in ex.findings
                if (f.component or "").upper() == "EC"
            ]
            for f in ec_findings:
                eff_cond = 5 if f.condition == 0 else f.condition
                if eff_cond is not None and not getattr(f, "_not_installed", False):
                    all_conditions.append(eff_cond)
                # NA / not-installed: humanized sentence, excluded from cond.
                if getattr(f, "_not_installed", False):
                    notes_lines.append(
                        f"{side_label}:\n"
                        f"{describe_finding(f, prefix='External Coating', spec=spec)}"
                    )
                    continue
                if f.condition == 0:
                    notes_lines.append(f"{side_label}:\nCondition 5: External Coating - component is missing")
                    continue
                cond = f.condition if f.condition is not None else "?"
                ec_damage = [c for c in f.clauses if c.damage]
                if ec_damage:
                    descs = [describe_clause(c, spec=spec) for c in ec_damage]
                    notes_lines.append(f"{side_label}:\nCondition {cond}: External Coating - {'; '.join(descs)}")
                else:
                    # Clean baseline — apply the default fit-phrase
                    # when condition is 1 or 2 and the finding is a
                    # single clause. Same rule as describe_finding's
                    # no-damage branch; EC has its own inline renderer
                    # so we apply the rule directly here.
                    if cond in (1, 2) and len(f.clauses) <= 1:
                        from .notation import _DEFAULT_FIT_PHRASE
                        notes_lines.append(
                            f"{side_label}:\nCondition {cond}: External Coating "
                            f"- {_DEFAULT_FIT_PHRASE}"
                        )
                    else:
                        notes_lines.append(
                            f"{side_label}:\nCondition {cond}: External Coating"
                        )

        if all_conditions:
            cell_values[ec_mt["condition"]] = max(all_conditions)
        if notes_lines:
            cell_values[ec_mt["notes"]] = "\n".join(notes_lines)

    return FillResult(cell_values=cell_values, warnings=warnings)


# Legacy wrapper for single-mode (processes one RH photo at a time)
def build_rh_fill(extraction, side, side_config, mt_config):
    """Process a single RH photo. Returns list of (config, FillResult, filename).

    For full MAIN TUBE generation, use build_maintube_fill with both RH photos.
    In single mode, this produces a partial MAIN TUBE fill from one side only.
    """
    results = []

    # Side-specific sheet
    if side_config:
        side_fill = build_rh_side_fill(extraction, side_config)
        fname = "{joint}_" + side.upper() + ".xlsx"
        results.append((side_config, side_fill, fname))

    # Partial MAIN TUBE (single-side only — for single mode)
    if mt_config:
        if side == "Box":
            mt_fill = build_maintube_fill(extraction, None, mt_config)
        else:
            mt_fill = build_maintube_fill(None, extraction, mt_config)
        mt_fill.warnings.append(
            f"MAIN TUBE filled from {side} RH photo only. "
            f"Run both RH BOX and RH PIN for complete results."
        )
        results.append((mt_config, mt_fill, "{joint}_MAIN_TUBE.xlsx"))

    return results