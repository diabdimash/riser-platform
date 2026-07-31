

"""Core domain types used throughout the pipeline.

Condition lives on clauses only. Finding.condition is always derived
(worst across all clause conditions).

    K-3# Pit SG IW B; 4# MD A,B  →  two clauses with conditions 3 and 4
    K-2#                          →  one clause, condition 2, no damage
"""

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class DamageClause:
    """One clause inside a finding.

    A clause with damage="" is condition-only (e.g. K-2#).
    """
    damage: str = ""
    location: Optional[str] = None
    iw_ow: Optional[str] = None
    zones: list = field(default_factory=list)
    condition: Optional[int] = None
    note: str = ""                      # free-text note from <...> brackets


@dataclass
class Finding:
    """One inspection finding for a single component.

    Finding.condition is always derived as max(clause conditions).
    For condition-only findings (K-2#), there is one clause with
    damage="" and the stated condition.
    """
    component: str = ""
    condition: Optional[int] = None     # derived: max of clause conditions
    clauses: list = field(default_factory=list)
    raw_text: str = ""
    warnings: list = field(default_factory=list)


@dataclass
class Extraction:
    """The full output of running the vision model on one photo."""
    joint_number: Optional[str] = None
    rfid_present: Optional[bool] = None
    photo_type: Optional[str] = None
    # Inspector signature: 2-3 uppercase letters extracted from an
    # INSP-XX paint-marker token on the photo. Resolved to a full name
    # via lib/inspectors.py for display. None when the photo carries no
    # signature (Brazil pilot starts here — adoption is incremental).
    signature: Optional[str] = None
    findings: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    raw_json: str = ""


@dataclass
class FillResult:
    """The output of build_fill: a cell-coordinate -> value map."""
    cell_values: dict
    warnings: list = field(default_factory=list)