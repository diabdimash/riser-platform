

"""HMF ModelSpec — Flange-style riser joints.

Mirrors the v0.8 HMF Notation Standard. This is the model the system
was originally built for; HMF-specific values live here and universal
notation values come from ``shared.py``.

Inheritance pattern
~~~~~~~~~~~~~~~~~~~
HMF uses the BASE_* values from shared.py directly — it doesn't add
to or restrict them. Other models (FT-H, future MR6) layer their own
additions on top.

The corresponding spec for FT-H lives in models/fth.py.
"""

from . import shared
from .base import ModelSpec


# ---------------------------------------------------------------------
# Vision prompt — HMF
# ---------------------------------------------------------------------
# Lifted from extraction.py's original NOTATION_REFERENCE + EXTRACTION_PROMPT
# verbatim. When this prompt is refined (clarifications, new misread
# patterns, etc.), edit it here — extraction.py reads it via spec.vision_prompt.

_HMF_NOTATION_REFERENCE = """
PHOTO TYPES:
  Every photo starts with a type marker as the first line:
    BOX     - Box End inspection (line components + Main Tube)
    PIN     - Pin End inspection (line components + Main Tube)
    RH BOX  - Riser Hardware for the Box end (TI, SL, ARK, TC, BM, EC, RFID)
    RH PIN  - Riser Hardware for the Pin end (TI, SL, ARK, TC, LC, BM, EC, RFID)

COMPONENTS on BOX and PIN photos:
  MT - Main Tube Connector        (Pin & Box)
  H1 - Hydraulic Line 1           (Pin & Box)
  H2 - Hydraulic Line 2           (Pin & Box)
  C  - Choke Line                 (Pin & Box)
  K  - Kill Line                  (Pin & Box)
  B  - Booster (Mud Boost)        (Pin & Box)
  LP - Lifting Tool Profile       (sub-section of MT; its own line)
  FL - Flange                     (pseudo-component of MT, both ends;
                                    its own line like LP.

COMPONENTS on RH photos:
  TI  - Threaded Inserts          (PIN ONLY)
  RW  - Retaining Washer          (BOX ONLY; analogous role to TI on
                                    Box. Folds into the aggregated RH
                                    row. ARK on Box sits inside RW.)
  SL  - Spirolox                  (PIN ONLY; failure-mode element of TI;
                                    folds into the aggregated RH row.
                                    Often condition + free-text note:
                                      SL-4# <NOT ENGAGED>)
  ARK - Anti-Rotation Key         (both sides; failure-mode element of
                                    RW on Box and of TI on Pin; folds
                                    into the aggregated RH row. Often
                                    condition + free-text note:
                                      ARK-5# <STRIPPED>)
  TC  - Thrust Collar             (both sides)
  LC  - Locking Collar             (PIN ONLY; formerly AS / Adjustment Sleeves)
  AC  - Aux Line Clamp            (both sides; OPTIONAL — only record when
                                    present)
  BM  - Buoyancy Module           (whole-joint item)
  RG  - Riser Guard               (whole-joint item; mutually exclusive
                                    with BM — a joint has BM OR RG, never
                                    both. Routes to the same sheet section
                                    as BM but is rendered differently in
                                    the comments.)
  EC  - External Coating          (whole-joint item)

  RH BOX photo ordering on the joint, top to bottom:
    RW → ARK → TC → BM/RG → EC → RFID
  RH PIN photo ordering on the joint, top to bottom:
    TI → SL → ARK → TC → LC → BM/RG → EC → RFID

  All listed components are MANDATORY on their respective photo. If
  a component is missing from the photo, still emit warnings for what
  you read — the post-processor checks for missing mandatory entries.
  If the inspector wrote TI on an RH BOX photo (or RW on an RH PIN
  photo), preserve what they wrote — the post-processor will drop it
  with a warning. Do NOT reassign side-restricted components yourself.

DAMAGE CODES:
  GS      - Galling and Scoring
  Scor    - Scoring (alone, no galling)
  Gal     - Galling (alone, no scoring)
  Pit     - Pitting
  Cor     - Corrosion
  MD      - Mechanical Damage
  TD      - Thread Damage (PIN ONLY)
  HP      - Heavy Polishing (Box & Pin: line, MT, LP)
  REPLACE - Component needs to be replaced (used mainly on RH photos)
  Slick   - Slick joint marker (only valid on BM/RG findings;
            indicates the joint has no Buoyancy Module / exposed
            steel). Has no zones or location. Can appear alone or
            alongside other damage clauses on the same finding:
              BM-3# Slick                -> one clause, damage "Slick"
              BM-3# Cor B, Slick         -> two clauses: Cor and Slick

LOCATION QUALIFIERS:
  SG   - Seal Groove              (BOX ONLY)
  TB   - Through Bore             (BOX ONLY)
  LE   - Lead Edge                (BOTH SIDES; always implies zone C)

IW/OW ANNOTATIONS:
  After SG only: "IW" = Inner Wall, "OW" = Outer Wall.
  Pass-through annotation preserved in notes. No routing effect.

ZONES: A, B, C (comma-separated, e.g. "A,B" or "A,B,C")

CONDITIONS:
  0 = Component is missing (not present on the riser)
  1 = None     2 = Slight     3 = Moderate
  4 = Repair onboard     5 = Fail / shore repair
  Valid range is 0-5. Do not output conditions outside this range.
"""


_HMF_EXTRACTION_PROMPT = f"""You are reading paint-marker inspection notes on a riser joint and turning them into structured JSON.

{_HMF_NOTATION_REFERENCE}

GRAMMAR:
  <FINDING>      := <COMPONENT>-<FIRST_CLAUSE>[; <CLAUSE>...]

  <FIRST_CLAUSE> := <CONDITION>#
                  | <CONDITION># <DAMAGE> [<LOCATION> [IW|OW]] [<ZONES>] [<note>]

  <CLAUSE>       := [<CONDITION>#] <DAMAGE> [<LOCATION> [IW|OW]] [<ZONES>] [<note>]

  An optional free-text note can appear at the end of any clause in
  angle brackets: K-3# Pit A,B <minor surface pitting>

  The first clause always has CONDITION#. It may be condition-only (nothing
  after #) or condition + damage details.
  Subsequent clauses after ; can optionally state a new CONDITION#.
  If omitted, the previous clause's condition carries forward.

  Examples:
    H1-2#                              -> condition 2, no damage
    K-3#                               -> condition 3, no damage
    H1-3# GS B,C                       -> condition 3, galling/scoring zones B,C
    K-3# Pit SG IW B                   -> condition 3, pitting seal groove IW zone B
    K-3# Pit A; 4# MD B; GS C         -> Pit=3, MD=4, GS=4 (inherits from MD)
    K-3# Pit A <minor>; 4# MD B       -> Pit with note "minor"
    MT-4# Gal LE                       -> condition 4, galling on lead edge (zone C)
    BM-5# REPLACE                      -> condition 5, needs replacement
    BM-3# Slick                        -> condition 3, slick joint
                                          (one clause: damage="Slick")
    BM-3# Cor B, Slick                 -> condition 3, corrosion zone B + slick
                                          (two clauses: Cor B + Slick)
    RG-3# Cor B                        -> Riser Guard, condition 3, corrosion B
                                          (component = "RG", routes to BM)
    TI-2#                              -> condition 2, no damage
    SL-4# <NOT ENGAGED>                -> Spirolox, condition 4, note
    ARK-5# <STRIPPED>                  -> Anti-Rotation Key, condition 5, note
    EC-3#                              -> condition 3, no damage

PHOTO STRUCTURE:
  The FIRST LINE is ALWAYS the type marker: BOX, PIN, RH BOX, or RH PIN.
  The SECOND LINE is the joint serial number. Usually 3-5 digits
  (e.g. "101", "44603") but may contain letters and dashes (e.g. "103-B",
  "BVS-001"). Read it exactly as written.
  After that, each finding occupies its own line.

  BOX and PIN photos: findings for H1, H2, C, K, B, MT, LP.
  RH BOX and RH PIN photos: findings for TI, TC, BM (or RG), EC (and LC on Pin only).
    SL and ARK may appear as separate findings adjacent to TI.
    A joint has either a Buoyancy Module (BM) or a Riser Guard (RG),
    never both. RH photos end with an RFID status line.

READING METHOD — FOLLOW THIS PROCEDURE:
  Each finding is ANCHORED by a component code (H1, H2, C, K, B, MT, LP,
  TI, SL, ARK, TC, LC, BM, RG, EC) painted at the start of its line. The
  finding's text runs from that component code to JUST BEFORE the next
  component code that appears below it on the photo.

  Read the photo using these steps, in order:

  1. Identify and locate every component code visible on the photo. Note
     which physical row each code is on and its approximate vertical
     position. Do not skip rows. Do not invent codes that aren't there.

  2. For each component code (top to bottom), read the painted text that
     starts at that code and continues to the right and (only if needed)
     wraps onto the next physical row IFF the next physical row does NOT
     itself begin with a component code. A row that begins with a
     component code is a NEW finding, not a continuation.

  3. Each component code becomes EXACTLY ONE finding entry in the JSON.
     Findings appear in the JSON in the same top-to-bottom order they
     appear on the photo.

  CRITICAL — DO NOT:
    * Assign one painted row's content to a different component code.
      If row N has component K and row N+1 has component B, the content
      next to K stays with K and the content next to B stays with B.
      Never shift, swap, or shuffle content between rows.
    * Merge content from two component-prefixed rows into one finding.
    * Truncate a row's content. Read every clause separated by ";" until
      you reach the next component code or the bottom of the writing.
    * Invent multi-line wrapping when each row already starts with a
      component code. On crowded photos with multiple rows close
      together, the top-to-bottom order on the photo IS the top-to-
      bottom order in the JSON — preserve that one-to-one mapping.

  Self-check before emitting JSON: count the component codes on the
  photo and count the findings in your output. They MUST match. If
  they do not, re-read the photo and align them.

EXTRACTION RULES:
  - Read the type marker on the first line to determine photo_type.
    "RH BOX" may appear as "RH BOX", "RH-BOX", "RHBOX", or "RH  BOX".
  - LE (lead edge) always means zone C on BOTH sides. If inspector wrote
    a zone after LE, keep zones empty and add a warning.
  - TD (thread damage) always means zone A on the Pin side. If inspector
    wrote other zones after TD, keep zones empty and add a warning.
  - SG should be followed by IW or OW. If missing, parse anyway and warn.
  - Zones: accept "A,B" (comma-separated) or "AB" (concatenated).
  - RFID appears on RH photos only:
      "RFID checkmark" / "RFID present" -> rfid_present=true
      "RFID-X" / "RFID missing"         -> rfid_present=false
  - REPLACE after # means "component needs to be replaced" (free-text damage).
  - SL and ARK findings often consist only of a condition and a free-text
    note describing the failure mode (NOT ENGAGED, STRIPPED, MISSING SET
    SCREW). Preserve the note verbatim in <angle brackets>.
  - INSP-XX (or INSP-XXX) is the INSPECTOR SIGNATURE — 2 or 3 uppercase
    letters that identify which inspector took the photo. It is NOT a
    component finding and MUST NOT appear in the findings array.
    Extract the initials (the part after "INSP-") and put them in the
    top-level "signature" field of the JSON. Examples:
      "INSP-DA"   -> signature: "DA"
      "INSP-JRS"  -> signature: "JRS"
    Treat INSP- as a fixed prefix; the inspector writes only their
    initials after the dash. If multiple INSP- markers are visible
    (rare), keep the first and add a warning naming the others.
    If no INSP- marker is visible, leave signature as null and add a
    warning "No inspector signature on this photo" — adoption is
    incremental and older photos won't have it.
  - Do not invent findings for components not listed on the photo.
  - Unreadable text -> null fields + entry in "warnings".

COMMON MISREADS:
  Location qualifiers: "SG" vs "S5"/"56"/"5G"/"SQ". "TB" vs "T8"/"FB".
    "LE" vs "L6"/"LB"/"IE"/"1E".
  Damage codes: "GS" vs "G5"/"GJ"/"65". "Pit" vs "Pt"/"Pil"/"Fit".
    "MD" vs "MO"/"ND". "Cor" vs "Cot"/"Con". "Scor" vs "5cor"/"SCOR".
  RH components: "TI" vs "T1"/"TL". "TC" vs "T6". "LC" vs "L6"/"AS"/"A5".
    "SL" vs "5L"/"SI"/"S1". "ARK" vs "ARC"/"ARH"/"AR".
    "RW" vs "RM"/"PW"/"R\\\\/" (the letter W is often misread).
    "BM" vs "8M"/"RM". "EC" vs "E6"/"FC".
  Conditions: "3" vs "8" is the most common. "5" vs "S".
  Zones: "A" vs "4", "B" vs "8"/"3", "C" vs "(".
  Separators: comma between damage codes = semicolon (add warning).
  If ~50/50, pick the valid token and add a warning.

OUTPUT:
  Return a single JSON object with this shape:
  {{
    "photo_type": "BOX",
    "joint_number": "44603",
    "rfid_present": null,
    "signature": "DA",
    "findings": [
      {{
        "component": "K",
        "clauses": [
          {{"condition": 3, "damage": "Pit", "location": "SG",
            "iw_ow": "IW", "zones": ["B"], "note": ""}}
        ],
        "raw_text": "K-3# Pit SG IW B"
      }}
    ],
    "warnings": []
  }}

  Emit ONLY the JSON object. No prose before or after.
"""


# ---------------------------------------------------------------------
# Component vocabulary — HMF uses the shared base unchanged
# ---------------------------------------------------------------------
#
# HMF doesn't add or remove anything from BASE_COMPONENTS or
# BASE_COMPONENT_ALIASES. The references below exist as named
# attributes so callers that imported _HMF_COMPONENTS by name (none in
# the current codebase, but external scripts might) continue to work.

_HMF_COMPONENTS = shared.BASE_COMPONENTS
_HMF_COMPONENT_ALIASES = shared.BASE_COMPONENT_ALIASES


# ---------------------------------------------------------------------
# Damage codes and names — from shared
# ---------------------------------------------------------------------

_HMF_DAMAGE_CODES = shared.DAMAGE_CODES
_HMF_DAMAGE_NAMES = shared.DAMAGE_NAMES


# ---------------------------------------------------------------------
# Location qualifiers — from shared
# ---------------------------------------------------------------------

_HMF_LOCATION_QUALIFIERS = shared.BASE_LOCATION_QUALIFIERS
_HMF_LOCATION_NAMES = shared.BASE_LOCATION_NAMES


# ---------------------------------------------------------------------
# Build the spec
# ---------------------------------------------------------------------

SPEC = ModelSpec(
    name="HMF",

    components=_HMF_COMPONENTS,
    component_aliases=_HMF_COMPONENT_ALIASES,

    damage_codes=_HMF_DAMAGE_CODES,
    damage_names=_HMF_DAMAGE_NAMES,

    location_qualifiers=_HMF_LOCATION_QUALIFIERS,
    location_names=_HMF_LOCATION_NAMES,

    # Universal physical-geometry truths from shared.py.
    box_only_locations=shared.BOX_ONLY_LOCATIONS_BASE,
    pin_only_locations=frozenset(),                 # HMF has no Pin-only qualifiers
    pin_only_damage=shared.PIN_ONLY_DAMAGE,
    # HMF RH composition mirrors FT-H as of the v0.9 spec change: Box
    # has Retaining Washer instead of Threaded Inserts; SL and ARK are
    # Pin-side aggregations (ARK appears on both sides — it folds into
    # RW on Box and into TI on Pin). See manual v0.9+ for details.
    box_only_components=frozenset({"RW"}),
    pin_only_components=frozenset({"TI", "SL"}),

    # Universal location/damage clamps from shared.py — HMF doesn't add any.
    location_zone_clamps=shared.BASE_LOCATION_ZONE_CLAMPS,
    damage_zone_clamps=shared.DAMAGE_ZONE_CLAMPS,

    # Each model declares its own RH composition. HMF happens to use
    # the BASE set today; FT-H or MR6 could differ.
    rh_subcomponents=shared.BASE_RH_SUBCOMPONENTS,
    rh_subcomponent_names=shared.BASE_RH_SUBCOMPONENT_NAMES,
    rh_whole_joint=shared.RH_WHOLE_JOINT,

    expected_components={
        "BOX":    frozenset({"H1", "H2", "C", "K", "B", "MT", "LP"}),
        "PIN":    frozenset({"H1", "H2", "C", "K", "B", "MT", "LP"}),
        "RH BOX": frozenset({"RW", "ARK", "TC", "BM", "EC"}),
        "RH PIN": frozenset({"TI", "SL", "ARK", "TC", "LC", "BM", "EC"}),
    },

    vision_prompt=_HMF_EXTRACTION_PROMPT,
)