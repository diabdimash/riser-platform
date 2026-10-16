"""Notation parser and plain-English formatter for HMF/FTH v0.8 grammar.

Grammar (shared across all riser models):
    <FINDING>      := <COMPONENT>-<FIRST_CLAUSE>[; <CLAUSE>...]

    <FIRST_CLAUSE> := <CONDITION>#
                    | <CONDITION># <DAMAGE> [<LOCATION> [IW|OW]] [<ZONES>] [<note>]

    <CLAUSE>       := [<CONDITION>#] <DAMAGE> [<LOCATION> [IW|OW]] [<ZONES>] [<note>]

    Condition lives on clauses. First clause always has CONDITION#.
    Subsequent clauses inherit from the previous unless they state their own.
    Finding.condition = worst (highest) across all clause conditions.

Model-specific vocabulary (components, damage codes, location qualifiers,
zone clamping) lives in lib/models/{hmf,fth}.py as ``ModelSpec`` instances.
Parser functions take an optional ``spec`` parameter; if omitted, they
default to the HMF spec for backward compatibility with callers that
haven't yet been updated to thread the model through.

Special cases:
    - LE always implies zone C regardless of what zones the inspector writes.
    - TD always implies zone A on the Pin side.
    - DPG (FT-H only) is placeholder-clamped to zone A; tune per real spec.
    - RFID-check/RFID-X are separate lines, not findings (see parse_rfid).
    - LC (Locking Collar) was formerly AS (Adjustment Sleeves); AS accepted.
"""

import logging
import re

from lib.domain import DamageClause, Finding
from lib.models import get_spec

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------
# Default spec — used when callers don't pass one explicitly.
# Set at import time so this module can still be used for HMF without
# any changes to legacy callers.
# ---------------------------------------------------------------------

_DEFAULT_SPEC = get_spec("HMF")


def _resolved_spec(spec):
    """Return the given spec, or fall back to HMF if None.

    The fallback exists for external scripts and old call sites that
    haven't been updated to thread the project's model through. Every
    internal call site in this codebase passes ``spec`` explicitly
    (verified during the 2026-05 audit), so a None argument here
    likely indicates an integration bug — log it so it's visible in
    server logs, but still return a usable spec so the call doesn't
    crash. Errors caught at the boundary, not at the helper.
    """
    if spec is None:
        logger.warning(
            "notation._resolved_spec called with spec=None — falling "
            "back to HMF. Pass the project's spec explicitly to suppress."
        )
        return _DEFAULT_SPEC
    return spec


# ---------------------------------------------------------------------
# Per-spec derived lookups, cached.
# A spec is a frozen dataclass that contains unhashable dict fields
# (components, aliases, etc.), so we can't use ``functools.lru_cache``
# directly on it. Cache by ``id(spec)`` instead — spec instances are
# module-level singletons in their model modules, so identity is stable
# for the lifetime of the process.
# ---------------------------------------------------------------------

_DAMAGE_CANONICAL_CACHE = {}
_LOCATION_CANONICAL_CACHE = {}
_COMPONENT_LOOKUP_CACHE = {}


def _damage_canonical(spec):
    """Build the {UPPERCASE_DAMAGE: canonical_form} map from a spec."""
    key = id(spec)
    cached = _DAMAGE_CANONICAL_CACHE.get(key)
    if cached is None:
        cached = {k.upper(): k for k in spec.damage_codes}
        _DAMAGE_CANONICAL_CACHE[key] = cached
    return cached


def _location_canonical(spec):
    """Build the {UPPERCASE_LOCATION: canonical_form} map from a spec."""
    key = id(spec)
    cached = _LOCATION_CANONICAL_CACHE.get(key)
    if cached is None:
        cached = {k.upper(): k for k in spec.location_qualifiers}
        _LOCATION_CANONICAL_CACHE[key] = cached
    return cached


def _component_lookup(spec):
    """Build the {UPPERCASE_CODE: canonical_code} map from a spec.

    Includes both aliases and canonical codes themselves so case
    variants resolve cleanly: 'rg' / 'Rg' / 'RG' all → 'BM'.
    """
    key = id(spec)
    cached = _COMPONENT_LOOKUP_CACHE.get(key)
    if cached is None:
        cached = {}
        for alias, canonical in spec.component_aliases.items():
            cached[alias.upper()] = canonical
        for canonical in spec.components:
            cached.setdefault(canonical.upper(), canonical)
        _COMPONENT_LOOKUP_CACHE[key] = cached
    return cached


# ---------------------------------------------------------------------
# Backward-compatible module-level constants.
#
# These existed in the original notation.py and are imported by other
# modules. Rather than break those imports during the refactor, we
# expose them here as HMF-spec aliases. New code should use the spec
# directly (e.g. ``spec.components`` instead of ``COMPONENT_NAMES``).
# ---------------------------------------------------------------------

COMPONENT_NAMES = _DEFAULT_SPEC.components
COMPONENT_ALIASES = _DEFAULT_SPEC.component_aliases
RH_SUBCOMPONENTS = set(_DEFAULT_SPEC.rh_subcomponents)
RH_WHOLE_JOINT = set(_DEFAULT_SPEC.rh_whole_joint)
PHOTO_TYPES = {"BOX", "PIN", "RH BOX", "RH PIN"}
VALID_DAMAGE_CODES = set(_DEFAULT_SPEC.damage_codes)
_DAMAGE_CANONICAL = _damage_canonical(_DEFAULT_SPEC)
VALID_LOCATIONS = set(_DEFAULT_SPEC.location_qualifiers)
_LOCATION_CANONICAL = _location_canonical(_DEFAULT_SPEC)
BOX_ONLY_LOCATIONS = set(_DEFAULT_SPEC.box_only_locations)
PIN_ONLY_LOCATIONS = set(_DEFAULT_SPEC.pin_only_locations)
DAMAGE_NAMES = _DEFAULT_SPEC.damage_names
LOCATION_NAMES = _DEFAULT_SPEC.location_names
_COMPONENT_LOOKUP = _component_lookup(_DEFAULT_SPEC)

# Fixed write order per standard. Used for generating notes in canonical order.
# This is genuinely model-agnostic for now (same order across HMF and FT-H).
COMPONENT_ORDER = ["H1", "H2", "C", "K", "B", "MT", "LP", "RH"]

IW_OW_NAMES = {
    "IW": "inner wall",
    "OW": "outer wall",
}

CONDITION_NAMES = {
    0: "Missing (component not present)",
    1: "None, fit for use",
    2: "Slight, fit for use",
    3: "Moderate, fit for use",
    4: "Significant, repair onboard",
    5: "Severe, fail, shore repair",
}


# ---------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------


def resolve_component(code, spec=None):
    """Map an alias (or any case-variant) to the canonical component key.

    Lookups are case-insensitive — an inspector writing "rg", "Rg",
    or "RG" all resolve to "BM"; "mt", "MT", "Mt" all resolve to "MT".
    Unrecognized codes are returned unchanged.

    If ``spec`` is None, uses the HMF spec for resolution. Pass an
    explicit FT-H or other spec when the caller knows the joint type.
    """
    if not code:
        return code
    s = _resolved_spec(spec)
    return _component_lookup(s).get(code.upper(), code)


# ------- parsing -------

# Finding line regex: COMPONENT-CONDITION optionally followed by # and damage block
_FINDING_RE = re.compile(
    r"^\s*"
    r"([A-Za-z]+\d*)"  # component
    r"\s*-\s*"
    r"(\d|[Nn]/?[Aa])"  # condition digit, or NA / N/A (component not installed)
    r"(?:\s*#\s*(.*))?"  # optional # and damage block
    r"\s*$"
)


# Unicode dash variants that auto-correct (macOS/iOS) and some
# vision models substitute for the ASCII hyphen-minus. Normalizing
# them at parse time makes "H1 – 3#" (en-dash) parse identically
# to "H1 - 3#" (hyphen-minus). The original is preserved in
# raw_text — we only normalize the working copy used for matching.
_DASH_VARIANTS = "\u2010\u2011\u2012\u2013\u2014\u2212"  # ‐‑‒–—−


def _normalize_dashes(text: str) -> str:
    """Replace Unicode dash variants with ASCII hyphen-minus."""
    for ch in _DASH_VARIANTS:
        if ch in text:
            text = text.replace(ch, "-")
    return text


def parse_finding(line, spec=None):
    """Parse one paint-marker finding line into a Finding.

    Unparseable lines return a Finding with warnings and no clauses.

    If ``spec`` is None, uses the HMF spec for vocabulary lookups
    (components, damage codes, locations). Pass the joint type's spec
    when known so model-specific vocabulary (e.g. FT-H's DPG qualifier)
    is recognized correctly.
    """
    s = _resolved_spec(spec)
    raw = line.strip()

    # Normalize Unicode dashes (en-dash, em-dash, etc.) to ASCII
    # before regex matching. raw_text is left as the original so
    # the inspector's exact input is preserved.
    normalized = _normalize_dashes(raw)

    # Vision models occasionally emit \n inside a single finding's
    # raw text — typically when the painted line wrapped visually
    # in the photo. Inspectors don't write multi-line findings on
    # a riser, so any \n is a vision artifact. To restore the
    # logical structure we look at what follows the newline:
    #   * If the next non-whitespace token starts with a per-clause
    #     condition prefix (e.g. "3#"), the \n almost certainly
    #     sits between distinct clauses — replace with "; " so the
    #     downstream semicolon-split sees the right boundary.
    #   * Otherwise (zone list continuation, unknown), use a plain
    #     space — preserves zone lists that wrapped mid-line.
    # Either way, raw_text stays as the original.
    had_newline = "\n" in normalized
    if had_newline:
        normalized = re.sub(
            r"\n\s*(?=\d+#)",  # newline followed by per-clause cond prefix
            "; ",
            normalized,
        )
        normalized = normalized.replace("\n", " ")  # any remaining \n
    if re.search(r"\s{2,}", normalized):
        normalized = " ".join(normalized.split())

    m = _FINDING_RE.match(normalized)
    if not m:
        # Bare component marker with no condition (e.g. "MT-" / "MT"): the
        # inspector noted the component but left it empty. Special-case an
        # empty *MT* marker so the MAINTUBE notes cell can emit the inferred
        # baseline line; other empty markers keep the unparseable behaviour.
        bare = re.match(r"^([A-Za-z][A-Za-z0-9]*)\s*-?\s*#?$", normalized)
        if bare and resolve_component(bare.group(1), s) == "MT":
            mt_empty = Finding(component="MT", condition=None, raw_text=raw)
            mt_empty._empty_mt_marker = True
            return mt_empty
        return Finding(
            component="",
            raw_text=raw,
            warnings=[f"Could not parse finding line: {raw!r}"],
        )

    comp_raw, cond_str, damage_block = m.groups()
    # Detect RG before alias resolution. The component code is
    # rewritten to BM (same sheet cells), but we remember the
    # inspector's intent so the comment text reflects "Riser Guard".
    is_riser_guard = comp_raw.strip().upper() == "RG"
    component = resolve_component(comp_raw, s)

    warnings = []
    # If the resolved component still isn't recognized, the inspector
    # likely wrote something the spec doesn't know about — emit a
    # warning so QA can investigate. Downstream sheet generation will
    # also drop this finding from cell writes; the warning here gives
    # the earlier breadcrumb on what was actually written.
    if component and component not in s.components:
        warnings.append(
            f"Unknown component code: {comp_raw!r} "
            f"(not in {s.name} vocabulary); finding kept but will not "
            f"route to any cells."
        )
    if had_newline:
        warnings.append(
            "raw_text contained a line break; collapsed to a single line "
            "for parsing — verify against the photo."
        )
    not_installed = False
    if cond_str and cond_str.upper().replace("/", "") == "NA":
        # NA condition: the component was not installed. No numeric
        # condition; rendering surfaces a "not installed" sentence and
        # fill leaves the condition cell blank.
        condition = None
        not_installed = True
    else:
        try:
            condition = int(cond_str)
            if not 0 <= condition <= 5:
                warnings.append(f"Condition {condition} out of range 0-5")
        except ValueError:
            condition = None
            warnings.append(f"Bad condition digit: {cond_str!r}")

    clauses = []
    if damage_block:
        semicolon_pieces = damage_block.split(";")
        all_pieces = []
        for piece in semicolon_pieces:
            all_pieces.extend(_split_comma_separated_clauses(piece, warnings, s))

        for clause_text in all_pieces:
            clause_text = clause_text.strip()
            if not clause_text:
                continue
            clause, clause_warnings = _parse_clause(clause_text, s)
            if clause is not None:
                clauses.append(clause)
            warnings.extend(clause_warnings)

    # Condition-only finding (e.g. K-2#): one clause with just the condition
    if not clauses:
        clauses = [DamageClause(condition=condition, damage="")]

    # Forward-inherit: each clause without its own condition inherits from
    # the previous clause. The first clause inherits from the stated condition.
    prev_cond = condition
    for clause in clauses:
        if clause.condition is None:
            clause.condition = prev_cond
        prev_cond = clause.condition

    # Finding.condition = worst (highest) across all clause conditions
    all_conds = [c.condition for c in clauses if c.condition is not None]
    derived_cond = max(all_conds) if all_conds else condition

    finding = Finding(
        component=component,
        condition=derived_cond,
        clauses=clauses,
        raw_text=raw,
        warnings=warnings,
    )
    finding._not_installed = not_installed
    # Mark RG findings via a dynamic attribute (same pattern as
    # _lp_findings / _own_condition in fill.py). The attribute is
    # repopulated whenever parse_finding runs, including when the
    # extraction is reloaded from disk via state.load_extraction.
    if is_riser_guard:
        finding._is_riser_guard = True
    return finding


# Tokens that signal "the comma I just saw is a clause separator,
# not a zone separator". Built per-spec lazily — adding a new damage
# code to a model spec automatically makes the comma-splitter recognize
# it for that model without separate registration.
_CLAUSE_BOUNDARY_OCR_VARIANTS = {"GJ", "Pt", "G5", "CS"}
_CLAUSE_BOUNDARY_CACHE = {}


def _clause_boundary_upper(spec):
    """Return the set of UPPERCASE tokens that signal a clause boundary
    for this spec's damage vocabulary."""
    key = id(spec)
    cached = _CLAUSE_BOUNDARY_CACHE.get(key)
    if cached is None:
        cached = {t.upper() for t in spec.damage_codes} | _CLAUSE_BOUNDARY_OCR_VARIANTS
        _CLAUSE_BOUNDARY_CACHE[key] = cached
    return cached


# Backward-compatible alias for code that imports _CLAUSE_BOUNDARY_UPPER directly
_CLAUSE_BOUNDARY_UPPER = _clause_boundary_upper(_DEFAULT_SPEC)


def _split_comma_separated_clauses(piece: str, warnings: list, spec=None) -> list:
    """Split a damage-block piece on commas that appear to precede a new
    damage clause. Leaves zone-separator commas intact.

    Example: "GS A,B, MD C" -> ["GS A,B", " MD C"]
    """
    s = _resolved_spec(spec)
    boundary = _clause_boundary_upper(s)
    result = []
    current = []
    tokens = piece.replace(",", " , ").split()
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == ",":
            next_tok = tokens[i + 1] if i + 1 < len(tokens) else None
            if next_tok and next_tok.upper() in boundary:
                warnings.append(f"Treated comma before {next_tok!r} as a clause separator.")
                if current:
                    result.append(" ".join(current))
                current = []
                i += 1
                continue
            if current:
                current[-1] = current[-1] + ","
            i += 1
            continue
        current.append(tok)
        i += 1
    if current:
        result.append(" ".join(current))
    if not result:
        result = [piece]
    return result


def _parse_clause(text: str, spec=None):
    """Parse one damage clause.

    Format: [CONDITION#] DAMAGE [LOCATION [IW|OW]] [ZONES] [<note>]

    Returns (DamageClause | None, warnings_list).

    The ``spec`` parameter is consulted for damage-code and location-
    qualifier canonicalization. Without it, HMF defaults are used.
    """
    s = _resolved_spec(spec)
    damage_canonical = _damage_canonical(s)
    location_canonical = _location_canonical(s)
    valid_damage = s.damage_codes
    valid_locations = s.location_qualifiers

    warnings = []

    # Extract <note> if present
    note = ""
    note_match = re.search(r"<([^>]*)>\s*$", text)
    if note_match:
        note = note_match.group(1).strip()
        text = text[: note_match.start()].strip()

    # Per-clause condition is determined below from the first token;
    # initialize it None here so the note-only branch can use it
    # (it inherits the finding-level condition via the forward-
    # inheritance pass in parse_finding).
    clause_condition = None

    tokens = text.split()
    if not tokens:
        # Note-only clause: e.g. "RG-4# <ORIENTATION>" or
        # "K-2# <handling marks>". The angle-bracketed note carries
        # all the information; there's no damage code. Return a
        # condition-only clause carrying the note rather than
        # discarding it as an "empty damage clause".
        if note:
            return (
                DamageClause(
                    damage="",
                    condition=clause_condition,
                    note=note,
                ),
                warnings,
            )
        return None, ["Empty damage clause"]

    # Check for per-clause condition prefix: "4#", "4#MD", "4 #"
    first = tokens[0]

    m = re.match(r"^(\d)#(.+)$", first)
    if m:
        clause_condition = int(m.group(1))
        tokens[0] = m.group(2)
    elif re.match(r"^\d#$", first):
        clause_condition = int(first[0])
        tokens = tokens[1:]
        if not tokens:
            # "5# <STRIPPED>": a free-text note carrying its OWN condition.
            # Keep it as a condition-N note-only clause instead of dropping.
            if note:
                return (
                    DamageClause(damage="", condition=clause_condition, note=note),
                    warnings,
                )
            return None, [f"Clause condition {clause_condition}# with no damage code"]
    elif len(first) == 1 and first.isdigit() and len(tokens) > 1 and tokens[1] == "#":
        clause_condition = int(first)
        tokens = tokens[2:]
        if not tokens:
            if note:
                return (
                    DamageClause(damage="", condition=clause_condition, note=note),
                    warnings,
                )
            return None, [f"Clause condition {clause_condition}# with no damage code"]

    damage = tokens[0]
    rest = tokens[1:]

    # Normalize damage code case: PIT→Pit, cor→Cor, etc. (per spec)
    damage = damage_canonical.get(damage.upper(), damage)

    # Split concatenated damage+zone tokens: PITA→PIT A, SCORBC→SCOR B,C
    if damage not in valid_damage:
        damage_upper = damage.upper()
        # Try longest damage codes first (REPLACE, SCOR before S, etc.)
        for code_upper in sorted(damage_canonical.keys(), key=len, reverse=True):
            if damage_upper.startswith(code_upper) and len(damage_upper) > len(code_upper):
                suffix = damage_upper[len(code_upper) :]
                if all(ch in "ABCD," for ch in suffix):
                    damage = damage_canonical[code_upper]
                    # Inject zone letters back into rest
                    zones_str = ",".join(ch for ch in suffix if ch in "ABCD")
                    rest.insert(0, zones_str)
                    break
        # Also try splitting location: PITSG → PIT SG, CORLE → COR LE
        if damage not in valid_damage:
            for code_upper in sorted(damage_canonical.keys(), key=len, reverse=True):
                if damage_upper.startswith(code_upper) and len(damage_upper) > len(code_upper):
                    suffix = damage_upper[len(code_upper) :]
                    if suffix in location_canonical:
                        damage = damage_canonical[code_upper]
                        rest.insert(0, location_canonical[suffix])
                        break

    if damage not in valid_damage:
        warnings.append(f"Unknown damage code: {damage!r}")

    location = None
    iw_ow = None
    # Normalize location case
    if rest:
        rest[0] = location_canonical.get(rest[0].upper(), rest[0])
    if rest and rest[0] in valid_locations:
        location = rest.pop(0)
        if rest:
            rest[0] = rest[0].upper()  # normalize IW/OW case
        if location == "SG" and rest and rest[0] in ("IW", "OW"):
            iw_ow = rest.pop(0)
        elif location == "SG":
            # SG without IW/OW — per the HMF Notation Standard (and the
            # vision-prompt instructions in models/hmf.py:198), inspectors
            # should follow SG with either IW or OW. Without it the
            # routing layer falls back to "all SG zones," which is
            # usually correct but might mask a real omission — warn so
            # QA can confirm against the photo.
            warnings.append(
                "SG without IW/OW annotation; routing to all SG zones — "
                "verify against the photo whether inner or outer wall was meant."
            )
        elif rest and rest[0] in ("IW", "OW"):
            stray = rest.pop(0)
            warnings.append(
                f"{stray} annotation only valid after SG, got after {location}; ignored"
            )

    zones = []
    for tok in rest:
        for piece in tok.split(","):
            piece = piece.strip().upper()
            if not piece:
                continue
            for ch in piece:
                if ch in ("A", "B", "C", "D"):
                    zones.append(ch)
                else:
                    warnings.append(f"Unrecognized zone token: {piece!r}")
                    break

    seen = set()
    deduped = []
    for z in zones:
        if z not in seen:
            seen.add(z)
            deduped.append(z)

    return (
        DamageClause(
            damage=damage,
            location=location,
            iw_ow=iw_ow,
            zones=deduped,
            condition=clause_condition,
            note=note,
        ),
        warnings,
    )


# ------- photo type detection -------


def parse_photo_type(line: str):
    """Detect a photo type marker. Returns 'BOX', 'PIN', 'RH BOX',
    'RH PIN', or None.

    Accepts variations: 'RH BOX', 'RH-BOX', 'RHBOX', 'RH  BOX' etc.
    """
    clean = line.strip().upper()
    clean = clean.replace("-", " ")
    clean = " ".join(clean.split())

    if clean == "BOX":
        return "BOX"
    if clean == "PIN":
        return "PIN"
    if clean in ("RH BOX", "RHBOX"):
        return "RH BOX"
    if clean in ("RH PIN", "RHPIN"):
        return "RH PIN"
    if clean == "RH":
        return "RH"
    return None


# ------- RFID line -------

_RFID_RE = re.compile(r"^\s*RFID\s*[-:\s]*\s*(.+?)\s*$", re.IGNORECASE)


def parse_rfid(line: str):
    """Parse an RFID line. Returns True (present), False (missing), or None."""
    m = _RFID_RE.match(line)
    if not m:
        return None
    marker = m.group(1).strip().lower()
    if marker in ("✓", "check", "present", "yes", "y", "ok"):
        return True
    if marker in ("x", "missing", "absent", "none", "no", "n", "0"):
        return False
    return None


# ------- notes text formatter -------


def _join_zones_prose(zones) -> str:
    """Natural-language zone joining (spec §6):
    one -> 'zone B'; two -> 'zones B and C'; three+ -> 'zones B, C and D'.
    Empty -> ''.
    """
    zs = list(zones)
    if not zs:
        return ""
    if len(zs) == 1:
        return f"zone {zs[0]}"
    if len(zs) == 2:
        return f"zones {zs[0]} and {zs[1]}"
    return "zones " + ", ".join(zs[:-1]) + f" and {zs[-1]}"


def describe_clause(clause: DamageClause, spec=None) -> str:
    """One-clause plain-English description (prose register, spec §6).

    Damage reads as a short clause with connectives:
    ``{damage} found[ on the {location} ({wall})][ in {zones}]``.
    A bare damage with no location and no zones stays as just the damage
    name (e.g. "thread damage"). Free-text notes stay verbatim in parens.

    If ``spec`` is None, uses the HMF spec for vocabulary lookups
    (damage names, location names). Pass the joint's spec when the
    location vocabulary differs by model (e.g. FT-H's DPG renders as
    "dowel pin groove" only when the FT-H spec is passed in).
    """
    s = _resolved_spec(spec)
    dname = s.damage_names.get(clause.damage, clause.damage)

    loc_part = ""
    if clause.location:
        lname = s.location_names.get(clause.location, clause.location)
        loc_part = f" on the {lname}"
        if clause.iw_ow:
            iw_name = IW_OW_NAMES.get(clause.iw_ow, clause.iw_ow)
            loc_part += f" ({iw_name})"

    zone_part = ""
    if clause.zones:
        zone_part = f" in {_join_zones_prose(clause.zones)}"

    # "found" connective only when there's something to locate; a bare
    # damage code (no location, no zones) stays terse to avoid "X found".
    if loc_part or zone_part:
        text = f"{dname} found{loc_part}{zone_part}"
    else:
        text = dname

    if clause.note:
        text += f" ({_lower_note(clause.note)})"
    return text


# Default phrase appended to clean condition-1 and condition-2 lines
# that have no damage code, no free-text notes, and only one clause.
# Without this, a clean cell would render as just "Condition 2" or
# "Condition 2: Main Pin Connector" — bare and uninformative. The
# phrase provides the standard QA language for "nothing to report."
# Applies system-wide: line component own-cells, aggregated MT/RH
# cells, and the inferred-MT line (see fill.py for the latter two).
_DEFAULT_FIT_PHRASE = (
    "This subcomponent was found fit for its intended service at the time of the inspection."
)


def _lower_note(note: str) -> str:
    """Render a free-text note uncapitalised. Inspectors often type notes
    in caps lock ("<SEAL INSTALLED>"); lower-casing makes them read as
    ordinary prose. The first letter of the whole line is restored by
    _cap_first if the note leads the sentence."""
    return (note or "").strip().lower()


def _cap_first(text: str) -> str:
    """Capitalise the first descriptive letter of each rendered line — the
    text that follows the "Condition X:" lead-in. So
    "Condition 3: corrosion zone B" -> "Condition 3: Corrosion zone B".
    Lines whose description already starts with a capital (a component
    prefix like "Seal Sub"), and note-only lines with no colon (where the
    note stays lower-case), are left unchanged."""
    out = []
    for line in text.split("\n"):
        idx = line.find(": ")
        if idx != -1:
            j = idx + 2
            while j < len(line) and not line[j].isalpha():
                j += 1
            if j < len(line) and line[j].islower():
                line = line[:j] + line[j].upper() + line[j + 1 :]
        out.append(line)
    return "\n".join(out)


def render_finding_lines(
    finding: Finding, prefix: str = "", spec=None, clause_renderer=None
) -> list:
    """Render ONE finding into its contributed line(s).

    Returns a list of ``(condition, text)`` tuples — one per line — where
    ``condition`` is the integer used for cross-finding ordering when several
    findings share a notes cell (the caller pools and sorts). This is THE
    single per-finding renderer: ``describe_finding`` is a join-only wrapper,
    and the sheet's MT-cell assembler collects these lines across findings.

    ``clause_renderer`` lets a routing role swap the per-clause renderer
    (e.g. Seal Sub passes ``_describe_ss_clause`` for the lead-edge -> zone-D
    rule). Defaults to ``describe_clause``.
    """
    s = _resolved_spec(spec)
    if clause_renderer is None:
        clause_renderer = describe_clause
    cond = finding.condition if finding.condition is not None else "?"
    _ord = cond if isinstance(cond, int) else 0

    # Auto-prefix wins (same precedence as before).
    suppress_slick_clause = False
    if getattr(finding, "_is_riser_guard", False):
        prefix = "Riser Guard, no buoyancy"
    elif any(c.damage == "Slick" for c in finding.clauses):
        prefix = "Slick Joint, no buoyancy"
        suppress_slick_clause = True

    if getattr(finding, "_not_installed", False):
        lead = f"{prefix} - " if prefix else ""
        return [
            (
                _ord,
                _cap_first(
                    f"{lead}This component was not installed at the time of the inspection."
                ),
            )
        ]

    if cond == 0:
        if prefix:
            return [(5, _cap_first(f"Condition 5: {prefix} - component is missing"))]
        return [(5, _cap_first("Condition 5: component is missing"))]

    damage_clauses = [c for c in finding.clauses if c.damage]
    if suppress_slick_clause:
        damage_clauses = [c for c in damage_clauses if c.damage != "Slick"]
    # Free-text-only clauses (no damage code) — each is rendered as its OWN
    # line at its OWN condition, exactly like a damage clause. They are NOT
    # grouped into a single trailing parenthetical any more.
    note_only_clauses = [c for c in finding.clauses if not c.damage and c.note]

    # Bare condition-only finding: no damage, no free-text notes.
    if not damage_clauses and not note_only_clauses:
        if prefix:
            base = f"Condition {cond}: {prefix}"
        else:
            base = f"Condition {cond}"
        is_clean_baseline = cond in (1, 2) and len(finding.clauses) <= 1
        if is_clean_baseline:
            sep = " - " if prefix else ": "
            base += f"{sep}{_DEFAULT_FIT_PHRASE}"
        return [(_ord, _cap_first(base))]

    lines = []
    # Each damage clause -> its own line (carrying any in-clause note).
    for c in sorted(damage_clauses, key=lambda c: -(c.condition or 0)):
        c_cond = c.condition if c.condition is not None else "?"
        if prefix:
            text = f"Condition {c_cond}: {prefix} - {clause_renderer(c, s)}"
        else:
            text = f"Condition {c_cond}: {clause_renderer(c, s)}"
        lines.append([c.condition or 0, text])
    # Each free-text-only clause -> its own line, its own condition.
    for c in note_only_clauses:
        c_cond = c.condition if c.condition is not None else "?"
        note_txt = _lower_note(c.note)
        if prefix:
            text = f"Condition {c_cond}: {prefix} - {note_txt}"
        else:
            text = f"Condition {c_cond}: {note_txt}"
        lines.append([c.condition or 0, text])

    # Worst-first across all lines (damage + notes interleaved).
    lines.sort(key=lambda t: -t[0])
    return [(cc, _cap_first(tx)) for cc, tx in lines]


def describe_finding(finding: Finding, prefix: str = "", spec=None) -> str:
    """Notes-cell string for a finding: the lines from render_finding_lines
    joined in order. Public entry point for the findings table and the
    non-folded sheet path."""
    return "\n".join(
        text for _cond, text in render_finding_lines(finding, prefix=prefix, spec=spec)
    )


def _collect_condition_only_notes(finding: Finding) -> str:
    """Gather notes from clauses that have no damage code (the free-
    text-only clauses like ``<ORIENTATION>``). Multiple notes joined
    with "; ". Returns "" when there are none."""
    notes = [c.note for c in finding.clauses if not c.damage and c.note]
    return "; ".join(notes)
