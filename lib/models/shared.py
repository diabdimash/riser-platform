"""Shared notation vocabulary.

This module holds vocabulary that is universal across all riser model
specs — words that describe oil-and-gas inspection findings in general,
not anything model-specific. Two categories live here:

  1. **Constants** that every model spec references directly because
     they are the same everywhere — damage codes, damage names,
     box-only / pin-only qualifier categorization, RH whole-joint
     items, damage-side zone clamps.

  2. **Bases** that every model spec layers on top of with its own
     deltas — base components, base aliases, base location qualifiers,
     base location-zone clamps, the base vision-prompt body. A spec
     starts with these and adds its model-specific additions.

The rule of thumb: if HMF v0.9 revises a value here, does FT-H want
the same change? If yes → it lives here. If a model might diverge in
the future → it lives in the model's own file.

Adding a new model
~~~~~~~~~~~~~~~~~~
A new model file (say ``mr6.py``) should:

  * import the shared constants and use them directly (damage codes,
    etc.) so future changes propagate everywhere.
  * import the base components / aliases / locations / prompt body and
    layer on top with the model's own additions.
  * declare its own ``rh_subcomponents``, ``expected_components``, and
    ``pin_only_locations`` even if they happen to equal another
    model's today — these are the fields most likely to diverge.

History
~~~~~~~
Until 2026-05, the FT-H spec was layered directly on top of the HMF
spec (FT-H components = dict(HMF_components), etc.). This worked
but made the dependency direction backwards: a hypothetical HMF v0.9
change would silently affect FT-H. Splitting universal vocabulary out
into this module reverses the direction — both HMF and FT-H inherit
from shared, never from each other.
"""


# ─────────────────────────────────────────────────────────────────────
# Damage codes — universal across all riser models
# ─────────────────────────────────────────────────────────────────────
#
# PIT means pitting on any joint, whether HMF, FT-H, MR6 or anything
# future. The code set and human names live here. Models can extend
# this if they ever add a model-specific damage code, but in practice
# new codes belong here.

DAMAGE_CODES = frozenset({
    "GS", "Scor", "Gal", "MD", "Cor", "Pit", "TD", "HP", "REPLACE", "Slick",
})

DAMAGE_NAMES = {
    "GS":      "galling and scoring",
    "Scor":    "scoring",
    "Gal":     "galling",
    "Pit":     "pitting",
    "Cor":     "corrosion",
    "MD":      "mechanical damage",
    "TD":      "thread damage",
    "HP":      "heavy polishing",
    "REPLACE": "component needs to be replaced",
    "Slick":   "Slick Joint, no buoyancy",
}


# ─────────────────────────────────────────────────────────────────────
# Side categorization for damage codes
# ─────────────────────────────────────────────────────────────────────
#
# TD (thread damage) is always Pin-only because only the Pin has
# external threads. SG and TB are always Box-only — they describe
# features of the Box connector. Any new damage code should slot in
# alongside these; "Pin-only damage" and "Box-only locations" are
# physical-geometry truths, not model preferences.

PIN_ONLY_DAMAGE = frozenset({"TD"})
BOX_ONLY_LOCATIONS_BASE = frozenset({"SG", "TB"})


# ─────────────────────────────────────────────────────────────────────
# Whole-joint RH items — fill the Main Tube sheet, not the side sheet
# ─────────────────────────────────────────────────────────────────────
#
# Buoyancy Module and External Coating describe the entire joint, not
# a specific side. They appear on RH photos but contribute to the
# Main Tube inspection sheet's BM / EC rows. Models that introduce
# new whole-joint items can extend this in their own spec.

RH_WHOLE_JOINT = frozenset({"BM", "EC"})


# ─────────────────────────────────────────────────────────────────────
# Damage-side zone clamps
# ─────────────────────────────────────────────────────────────────────
#
# A "damage clamp" forces the zone for a specific damage code,
# overriding whatever the inspector wrote. TD on Pin always clamps to
# zone A because thread damage on the Pin is always at the end of
# the threaded section. If a future model adds a clamped damage
# code, append it here.

DAMAGE_ZONE_CLAMPS = {
    "TD": ["A"],
}


# ─────────────────────────────────────────────────────────────────────
# BASE components — the shared connector vocabulary
# ─────────────────────────────────────────────────────────────────────
#
# Every riser model has a Main Tube, hydraulic lines, a Choke line, a
# Kill line, a Booster, and an LP. Every model has the same RH
# sub-components. These names are industry-standard, not model-specific.
# A model spec starts with this dict and may add or override entries
# in its own file before building its SPEC.

BASE_COMPONENTS = {
    # Line components (BOX/PIN photos)
    "MT": "Main Tube",
    "H1": "Hydraulic Line 1",
    "H2": "Hydraulic Line 2",
    "C":  "Choke Line",
    "K":  "Kill Line",
    "B":  "Booster (Mud Boost)",
    "LP": "Lifting Tool Profile",
    "FL": "Flange",
    "RH": "Riser Hardware",
    # RH sub-components
    "TI":  "Threaded Inserts",
    "RW":  "Retaining Washer",
    "SL":  "Spirolox",
    "ARK": "Anti-Rotation Key",
    "TC":  "Thrust Collar",
    "LC":  "Locking Collar",
    "AC":  "Aux Line Clamp",
    "BM":  "Buoyancy Module",
    "EC":  "External Coating",
}


# ─────────────────────────────────────────────────────────────────────
# BASE component aliases
# ─────────────────────────────────────────────────────────────────────
#
# Common misspellings, abbreviations and legacy names that map to the
# canonical codes. "AS" was the historical name for what is now LC
# (Adjustment Sleeves → Locking Collar) and remains an alias for
# backwards compatibility with older inspector handwriting and old
# extractions. "ARC" is an OCR misread of "ARK".
#
# A model that doesn't share a particular alias (say MR6 has no LC at
# all, so AS→LC makes no sense there) can filter this dict when
# building its component_aliases.

BASE_COMPONENT_ALIASES = {
    "CK":       "C",
    "Ch":       "C",
    "Choke":    "C",
    "Kill":     "K",
    "MB":       "B",
    "Boost":    "B",
    "Booster":  "B",
    "Maintube": "MT",
    "Main":     "MT",
    "LTP":      "LP",
    "LT":       "LP",
    "INS":      "TI",
    "AS":       "LC",       # legacy: Adjustment Sleeves → Locking Collar
    "RG":       "BM",       # Riser Guard routes to BM cells
    "SPIROLOX": "SL",
    "ARC":      "ARK",      # OCR misread
    "AR":       "ARK",      # shorthand
}


# ─────────────────────────────────────────────────────────────────────
# BASE location qualifiers
# ─────────────────────────────────────────────────────────────────────
#
# SG, TB, LE are universal. SG and TB are Box-only (seal groove and
# through bore are Box features), LE is Pin-only (lead edge is a Pin
# feature). FT-H adds DPG (Pin-only). Future models may add more.

BASE_LOCATION_QUALIFIERS = frozenset({"SG", "TB", "LE"})

BASE_LOCATION_NAMES = {
    "SG": "seal groove",
    "TB": "through bore",
    "LE": "lead edge",
}


# ─────────────────────────────────────────────────────────────────────
# BASE location-side zone clamps
# ─────────────────────────────────────────────────────────────────────
#
# LE on Pin always clamps to zone C — Lead Edge findings are at the
# leading edge of the Pin, which is zone C on a 3-zone Pin. Each
# model can layer its own location-clamps on top (FT-H adds DPG→A).

BASE_LOCATION_ZONE_CLAMPS = {
    "LE": ["C"],
}


# ─────────────────────────────────────────────────────────────────────
# BASE RH composition
# ─────────────────────────────────────────────────────────────────────
#
# Most models will have the same RH sub-components, but a future model
# could differ — so each spec declares its own rh_subcomponents and
# rh_subcomponent_names rather than referencing these directly. These
# are here as a convenience for spec authors.

BASE_RH_SUBCOMPONENTS = frozenset({"TI", "RW", "SL", "ARK", "TC", "LC", "AC"})

BASE_RH_SUBCOMPONENT_NAMES = {
    "TI":  "Threaded Inserts",
    "RW":  "Retaining Washer",
    "SL":  "Spirolox",
    "ARK": "Anti-Rotation Key",
    "TC":  "Thrust Collar",
    "LC":  "Locking Collar",
    # AC (Aux Line Clamp) is OPTIONAL — present on some joints, both
    # Box and Pin. It is a graded subcomponent (same level as TC), so
    # it carries a condition and folds into the RH roll-up. Being
    # optional, it is deliberately NOT in any expected_components set,
    # so its absence never raises a missing-component warning.
    "AC":  "Aux Line Clamp",
}


# ─────────────────────────────────────────────────────────────────────
# BASE vision-prompt body
# ─────────────────────────────────────────────────────────────────────
#
# The vision prompt has a large shared body (grammar, RFID notation,
# free-text notes, multi-clause rules) plus model-specific deltas
# (zone counts, location qualifiers, MT zoning).
#
# Splitting the prompt into a shared base + per-model delta is left
# to a future refactor — for now, each model file owns its complete
# prompt. The reason: the HMF prompt is long, prose-heavy, and edits
# tend to touch parts that overlap with "model-specific" sections in
# subtle ways. Splitting requires careful per-paragraph review to
# decide what's universal. A todo for when there's time.
#
# In the meantime, both hmf.py and fth.py declare their own complete
# prompts. fth.py composes its prompt as HMF base + FT-H delta — that's
# the layering pattern, just done at the file level rather than here.