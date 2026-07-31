"""FT-H ModelSpec — Flange Trans-Hub riser joints.

FT-H grammar is mostly the same as HMF. The differences are encoded
here explicitly:

  * Box line components have 4 zones (A/B/C/D) on Wall and Seal Groove.
    The notation accepts D as a zone letter; whether D is actually
    written to a cell depends on the sheet config (FT-H Box configs
    declare D coordinates; HMF configs do not, so D writes will warn).
  * Pin line components retain 3 zones (A/B/C), same as HMF.
  * MT (both sides) has only zone A. This is a sheet-config concern;
    the parser still accepts other zones but the zone-unused warning
    will fire if they were written.
  * No Lifting Tool Profile on Box MT. Enforced at the fill layer by
    the template-driven "has ltp_pit/ltp_scor?" check.
  * DPG (Dowel Pin Groove) is a Pin-side location qualifier.

Inheritance pattern
~~~~~~~~~~~~~~~~~~~
FT-H inherits universal vocabulary (damage codes, base components,
base location qualifiers) from ``shared.py``, NOT from ``hmf.py``.
The only place this module references HMF directly is the vision
prompt, where we layer FT-H deltas on top of the HMF prompt body for
expedience — splitting that long prompt into shared+model pieces is
a future refactor.

DPG status: placeholder.
  We model DPG as LE-shaped — Pin-only, single forced zone (A here,
  because FT-H MT is zone-A-only), readable name "dowel pin groove".
  When the real DPG spec arrives, update:
    * routing entries in routing/fth.py for (damage, DPG) on Pin MT
    * Pin MT cell coordinates in fth_pin.py if DPG has its own sub-fields
    * the vision-prompt section below
"""

from . import shared
from . import hmf as _hmf
from .base import ModelSpec


# ---------------------------------------------------------------------
# Vision prompt — FT-H
# ---------------------------------------------------------------------
# Built by appending FT-H-specific notes to the HMF prompt body. This
# is pragmatic: 95% of the grammar prose is shared and the HMF body
# is the most complete worked-out version of it. The model-specific
# delta lives at the end of the prompt so it overrides anything in
# the HMF section that the model might pick up.
#
# Splitting the prompt itself into a shared+delta pair is a future
# refactor — see the note at the bottom of shared.py.

_FTH_DELTA = """
FT-H MODEL — DIFFERENCES FROM THE HMF NOTATION ABOVE:

  ZONES on FT-H Box line components:
    Box line components (C, H1, H2, K, B) have FOUR zones on Wall
    Conditions and Seal Groove sub-fields: A, B, C, D. The sheet labels
    them differently (Wall: A/B1/B2/C; SG: A/B/C1/C2), but the inspector
    writes A, B, C, D in order. Recognize "D" as a valid zone letter.

  ZONES on FT-H Pin line components:
    Unchanged from HMF — A, B, C only.

  ZONES on FT-H Main Tube (both sides):
    Only zone A is recorded. Inspectors typically omit the zone letter
    on MT findings; if they write zones B/C/D the system will warn that
    those zones don't exist on FT-H MT.

  LIFTING TOOL PROFILE (LP):
    LP findings only appear on PIN photos for FT-H. There is no LP
    section on the FT-H Box Main Tube. If you see what looks like an LP
    finding on a Box photo, transcribe it anyway and let the routing
    layer drop it with a warning — don't suppress findings yourself.

  DPG (Dowel Pin Groove) — Pin-side location qualifier:
    DPG is analogous to LE. It is valid only on PIN photos. When DPG
    appears, treat its routing similarly to LE for now (zone A).
    Example: MT-3# Pit DPG A
    Preserve DPG in the location field of the clause.

  SS (Seal Sub) — PIN-only pseudo-component:
    SS is a sub-component of the Main Tube on the PIN side ONLY. It's
    a sister to LP: inspectors write SS findings on their own line, and
    they contribute to the same Main Tube sheet as MT and LP findings.
    Read SS markers exactly as written — the routing layer handles
    placement.
    Examples:
      SS-3# Pit            -> Seal Sub, condition 3, pitting (no zone/loc)
      SS-3# Pit LE         -> SS pitting at the SS lead edge
      SS-3# Pit SG B       -> SS pitting on seal groove, zone B
      SS-4# MD DP          -> SS mechanical damage at the dowel pin
      SS-2# <handling>     -> SS condition only, with note
    Do NOT confuse SS with SL (Spirolox) — SL is an RH photo
    sub-component; SS only appears on PIN photos.

  DP (Dowel Pin) — PIN-side SS-only location qualifier:
    DP is a NEW location qualifier valid ONLY when paired with SS
    findings on the Pin side. Do not confuse DP with DPG:
      DPG = Dowel Pin GROOVE — valid on MT findings (e.g. MT-3# Pit DPG)
      DP  = Dowel Pin        — valid ONLY on SS findings (e.g. SS-4# MD DP)
    If you see DP on any component other than SS (e.g. MT-3# Pit DP or
    K-3# Cor DP), the inspector probably meant DPG — transcribe DP
    verbatim and the system will warn at routing time.

The other HMF rules (grammar, damage codes, RFID, SL/ARK, BM/RG/Slick)
apply unchanged to FT-H.
"""


_FTH_EXTRACTION_PROMPT = _hmf._HMF_EXTRACTION_PROMPT + _FTH_DELTA


# ---------------------------------------------------------------------
# Component vocabulary — shared base, no FT-H-specific additions today
# ---------------------------------------------------------------------
#
# FT-H currently uses the same components and aliases as the shared
# base. The literal copy via dict(...) gives FT-H its own dict so a
# future per-model addition (e.g. adding an FT-H-specific component
# code) can mutate this dict without affecting other models.
#
# If FT-H ever drops an alias that doesn't apply (say a future
# spec retires "AS" → "LC" because LC is renamed), filter at this point:
#
#     _FTH_COMPONENT_ALIASES = {
#         k: v for k, v in shared.BASE_COMPONENT_ALIASES.items()
#         if k != "AS"
#     }

_FTH_COMPONENTS = dict(shared.BASE_COMPONENTS)
# SS is a pseudo-component on the Pin side only. Its findings carry
# damage information that contributes to the Main Tube sheet (same
# wall / isf_pit / isf_scor cells as MT itself), rendered with a
# "Seal Sub" prefix in the notes. The architecture mirrors LP.
_FTH_COMPONENTS["SS"] = "Seal Sub"

_FTH_COMPONENT_ALIASES = dict(shared.BASE_COMPONENT_ALIASES)


# ---------------------------------------------------------------------
# Damage codes — universal, taken from shared
# ---------------------------------------------------------------------

_FTH_DAMAGE_CODES = shared.DAMAGE_CODES
_FTH_DAMAGE_NAMES = shared.DAMAGE_NAMES


# ---------------------------------------------------------------------
# Location qualifiers — shared base PLUS DPG and DP (both FT-H Pin-only)
# ---------------------------------------------------------------------
#
# DPG (Dowel Pin Groove) is a Pin-side MT qualifier.
# DP  (Dowel Pin)        is a Pin-side SS-only qualifier (enforced in fill).
#
# DPG and DP share the "DP" prefix and are easy to confuse — the parser
# accepts both, but the fill layer rejects DP on anything other than
# SS findings with a warning.

_FTH_LOCATION_QUALIFIERS = frozenset(
    set(shared.BASE_LOCATION_QUALIFIERS) | {"DPG", "DP"}
)

_FTH_LOCATION_NAMES = dict(shared.BASE_LOCATION_NAMES)
_FTH_LOCATION_NAMES["DPG"] = "dowel pin groove"
_FTH_LOCATION_NAMES["DP"] = "dowel pin"


# ---------------------------------------------------------------------
# Location zone clamps — shared base PLUS DPG and DP → zone A
# ---------------------------------------------------------------------
#
# Both DPG and DP clamp to zone A on the Pin side (the only MT/SS zone
# present in FT-H). Inspector-written zones after these qualifiers are
# overridden.

_FTH_LOCATION_ZONE_CLAMPS = dict(shared.BASE_LOCATION_ZONE_CLAMPS)
_FTH_LOCATION_ZONE_CLAMPS["DPG"] = ["A"]
_FTH_LOCATION_ZONE_CLAMPS["DP"] = ["A"]


# ---------------------------------------------------------------------
# Build the spec
# ---------------------------------------------------------------------

SPEC = ModelSpec(
    name="FTH",

    components=_FTH_COMPONENTS,
    component_aliases=_FTH_COMPONENT_ALIASES,

    damage_codes=_FTH_DAMAGE_CODES,
    damage_names=_FTH_DAMAGE_NAMES,

    location_qualifiers=_FTH_LOCATION_QUALIFIERS,
    location_names=_FTH_LOCATION_NAMES,

    # SG/TB still Box-only (universal). DPG and DP are Pin-only additions.
    # DP additionally is SS-only (enforced at fill time, not in the spec).
    box_only_locations=shared.BOX_ONLY_LOCATIONS_BASE,
    pin_only_locations=frozenset({"DPG", "DP"}),
    pin_only_damage=shared.PIN_ONLY_DAMAGE,
    # RH composition is asymmetric: Box uses RW (Retaining Washer) where
    # Pin uses TI (Threaded Inserts). SL (Spirolox) is also Pin-only.
    # ARK (Anti-Rotation Key) is on both sides, folding into RW on Box
    # and into TI on Pin.
    box_only_components=frozenset({"RW"}),
    pin_only_components=frozenset({"TI", "SL"}),

    # LE clamps to C (universal). DPG and DP clamp to A on the Pin side
    # (matches the placeholder DPG spec; DP per the published B.5 SS
    # routing matrix where only zone A is meaningful on the SS section).
    location_zone_clamps=_FTH_LOCATION_ZONE_CLAMPS,
    damage_zone_clamps=shared.DAMAGE_ZONE_CLAMPS,

    # SL/ARK are part of FT-H's RH composition (same as HMF, but
    # declared independently because RH composition is the kind of
    # thing future models might genuinely differ on).
    rh_subcomponents=shared.BASE_RH_SUBCOMPONENTS,
    rh_subcomponent_names=shared.BASE_RH_SUBCOMPONENT_NAMES,
    rh_whole_joint=shared.RH_WHOLE_JOINT,

    expected_components={
        # No LP expected on FT-H Box: there's no LP section in the
        # template. LP on Pin still expected (FT-H Pin has LP on MT).
        "BOX":    frozenset({"H1", "H2", "C", "K", "B", "MT"}),
        "PIN":    frozenset({"H1", "H2", "C", "K", "B", "MT", "LP"}),
        "RH BOX": frozenset({"RW", "ARK", "TC", "BM", "EC"}),
        "RH PIN": frozenset({"TI", "SL", "ARK", "TC", "LC", "BM", "EC"}),
    },

    vision_prompt=_FTH_EXTRACTION_PROMPT,
)