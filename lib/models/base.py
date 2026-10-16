"""ModelSpec — the per-model data layer.

A ModelSpec captures everything that varies between riser-joint models
(HMF, FT-H, MR6) at the notation/parsing/validation layer:

  * Vocabulary: components, damage codes, location qualifiers, special markers
  * Aliases for inspector shorthand
  * Side restrictions (e.g. SG is Box-only, LE is both sides)
  * Zone clamping rules (e.g. LE always implies zone C)
  * RH composition (which components fold into the aggregated RH row)
  * Expected components per photo type (for completeness warnings)
  * The vision-extraction prompt (model-specific notation reference)

Shared logic (notation.py, fill.py, extraction.py) takes a ``ModelSpec``
parameter and consults it instead of using module-level constants. This
keeps the grammar engine model-agnostic while letting each model declare
its own vocabulary.

See models/hmf.py and models/fth.py for concrete instances.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ModelSpec:
    """Per-model data: vocabulary, validation rules, vision prompt.

    Frozen so a spec can be safely shared across threads / requests.
    """

    name: str
    """Short name used as the model code: 'HMF', 'FTH', 'MR6'."""

    # -----------------------------------------------------------------
    # Vocabulary
    # -----------------------------------------------------------------

    components: dict = field(default_factory=dict)
    """Canonical component code → human-readable name.
    Example: {'MT': 'Main Tube', 'H1': 'Hydraulic Line 1', ...}"""

    component_aliases: dict = field(default_factory=dict)
    """Inspector shorthand → canonical code. Case-insensitive lookup.
    Example: {'CHOKE': 'C', 'AS': 'LC', 'RG': 'BM'}"""

    damage_codes: frozenset = field(default_factory=frozenset)
    """Canonical damage codes (preserved case as stored).
    Example: {'GS', 'Scor', 'Gal', 'MD', 'Cor', 'Pit', 'TD', 'REPLACE', 'Slick'}"""

    damage_names: dict = field(default_factory=dict)
    """Damage code → readable description.
    Example: {'Pit': 'pitting', 'Cor': 'corrosion', ...}"""

    location_qualifiers: frozenset = field(default_factory=frozenset)
    """Valid location qualifiers. Example: {'SG', 'TB', 'LE'}"""

    location_names: dict = field(default_factory=dict)
    """Location code → readable name. Example: {'SG': 'seal groove', ...}"""

    # -----------------------------------------------------------------
    # Side restrictions
    # -----------------------------------------------------------------

    box_only_locations: frozenset = field(default_factory=frozenset)
    """Locations valid only on Box photos. Example: {'SG', 'TB'}"""

    pin_only_locations: frozenset = field(default_factory=frozenset)
    """Locations valid only on Pin photos. Example: {'DPG'} on FT-H."""

    pin_only_damage: frozenset = field(default_factory=frozenset)
    """Damage codes valid only on Pin photos. Example: {'TD'}"""

    box_only_components: frozenset = field(default_factory=frozenset)
    """RH sub-components valid only on RH BOX photos.
    Example: {'RW'} — Retaining Washer is Box-only.
    A finding for one of these components on the wrong side is dropped
    by ``build_rh_side_fill`` with a warning."""

    pin_only_components: frozenset = field(default_factory=frozenset)
    """RH sub-components valid only on RH PIN photos.
    Example: {'TI', 'SL'} — Threaded Inserts and Spirolox are Pin-only.
    A finding for one of these on the wrong side is dropped by
    ``build_rh_side_fill`` with a warning."""

    # -----------------------------------------------------------------
    # Zone clamping
    # -----------------------------------------------------------------
    # When a clause has these (damage or location) tags, its zones are
    # forced to a specific value regardless of what the inspector wrote.
    # Used today for LE (always zone C) and TD (always zone A).
    # -----------------------------------------------------------------

    location_zone_clamps: dict = field(default_factory=dict)
    """Location → forced zone list. Example: {'LE': ['C']}"""

    damage_zone_clamps: dict = field(default_factory=dict)
    """Damage code → forced zone list. Example: {'TD': ['A']}"""

    # -----------------------------------------------------------------
    # RH composition
    # -----------------------------------------------------------------

    rh_subcomponents: frozenset = field(default_factory=frozenset)
    """Components that aggregate into the side sheet's RH row.
    Example: {'TI', 'SL', 'ARK', 'TC', 'LC'}"""

    rh_subcomponent_names: dict = field(default_factory=dict)
    """RH sub-component code → readable name.
    Example: {'TI': 'Threaded Inserts', 'SL': 'Spirolox', ...}"""

    rh_whole_joint: frozenset = field(default_factory=frozenset)
    """Whole-joint RH components (BM, EC, RG). Routed to MAIN TUBE sheet."""

    # -----------------------------------------------------------------
    # Expected components per photo type
    # -----------------------------------------------------------------

    expected_components: dict = field(default_factory=dict)
    """Photo type → set of components expected on that photo.
    Example: {'BOX': {'H1', 'H2', 'C', 'K', 'B', 'MT', 'LP'}, ...}
    The extraction layer warns if any expected component is missing."""

    # -----------------------------------------------------------------
    # Vision prompt
    # -----------------------------------------------------------------

    vision_prompt: str = ""
    """The full prompt sent to the vision model. Includes the notation
    reference, grammar, examples, reading method, and common misreads —
    everything the model needs to extract findings from photos of this
    joint type."""

    # -----------------------------------------------------------------
    # Future extension hooks
    # -----------------------------------------------------------------

    def is_valid_zone(self, zone: str) -> bool:
        """Default zone validator — A through D. Override in subclasses
        if a future model uses an exotic zone vocabulary."""
        return zone in {"A", "B", "C", "D"}
