"""Inspector registry.

The inspectors.json file maps 2-3 letter paint-marker initials to the
inspector's full name. Used by:

- The extraction pipeline to resolve signatures into names for display
  (e.g. HTML traces show "DA — Di Abdimash" rather than just "DA").
- The UI inspector-selector to populate its dropdown with the active
  roster.
- The activity dashboard / reports to group inspections by inspector.

Loaded lazily on first access and cached. Reload is supported via
:func:`reload_registry` for the rare case where the registry file
changes while the process is running (e.g. someone adds a new inspector
to the JSON while a long-running batch is in progress).

The registry deliberately stores inactive inspectors as well as active
ones so historical data continues to resolve correctly. ``list_active``
filters out inactive entries; ``lookup`` returns them regardless.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional, NamedTuple

logger = logging.getLogger(__name__)

# Registry lives alongside this module.
_REGISTRY_PATH = Path(__file__).parent / "inspectors.json"

# Cached parsed registry. None until first access.
_cache: Optional[dict] = None


class Inspector(NamedTuple):
    """Resolved inspector info — initials, full name, active flag."""
    initials: str
    name: str
    active: bool


def _load() -> dict:
    """Read the registry from disk and return the raw mapping.

    Skips keys starting with underscore (those are JSON-level comments
    or metadata, not real inspector entries).
    """
    if not _REGISTRY_PATH.exists():
        logger.warning(
            "Inspector registry not found at %s — proceeding with empty "
            "registry. Signatures will not resolve to names.",
            _REGISTRY_PATH,
        )
        return {}
    try:
        with _REGISTRY_PATH.open("r", encoding="utf-8") as f:
            raw = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        logger.error(
            "Failed to load inspector registry from %s: %s — proceeding "
            "with empty registry.",
            _REGISTRY_PATH, e,
        )
        return {}

    cleaned = {}
    for k, v in raw.items():
        if k.startswith("_"):
            continue
        if not isinstance(v, dict) or "name" not in v:
            logger.warning(
                "Inspector registry entry %r is malformed (missing 'name' "
                "field); skipping.", k,
            )
            continue
        cleaned[k.upper()] = {
            "name": v["name"],
            "active": bool(v.get("active", True)),
        }
    return cleaned


def _registry() -> dict:
    global _cache
    if _cache is None:
        _cache = _load()
    return _cache


def reload_registry() -> None:
    """Force a re-read of the registry from disk on next access.

    Use this if the JSON file has been edited while the process is
    running and you want the change picked up without a restart.
    """
    global _cache
    _cache = None


def lookup(initials: str) -> Optional[Inspector]:
    """Resolve initials to an Inspector record.

    Case-insensitive — ``lookup("da")`` and ``lookup("DA")`` are
    equivalent. Returns None if the initials aren't in the registry
    (caller should preserve the raw initials in that case and emit a
    "unknown inspector" warning).
    """
    if not initials:
        return None
    key = initials.strip().upper()
    entry = _registry().get(key)
    if entry is None:
        return None
    return Inspector(initials=key, name=entry["name"], active=entry["active"])


def list_active() -> list[Inspector]:
    """Return the active roster, sorted by initials for stable display.

    Inactive entries are excluded — they remain in the registry only so
    older inspections continue to resolve to the right name.
    """
    items = [
        Inspector(initials=k, name=v["name"], active=v["active"])
        for k, v in _registry().items()
        if v["active"]
    ]
    return sorted(items, key=lambda i: i.initials)


def list_all() -> list[Inspector]:
    """Return every entry, active or not, sorted by initials.

    Used by audit reports and trace rendering where we want to resolve
    historical signatures even from inactive inspectors.
    """
    items = [
        Inspector(initials=k, name=v["name"], active=v["active"])
        for k, v in _registry().items()
    ]
    return sorted(items, key=lambda i: i.initials)


def display_name(initials: Optional[str]) -> str:
    """Format initials for display.

    - None or empty                 -> "(no signature)"
    - Known initials (e.g. "DA")    -> "DA — Di Abdimash"
    - Unknown initials (e.g. "XY")  -> "XY (unknown inspector)"

    Use this anywhere the inspector identity needs to be shown to a
    human reader (HTML traces, activity dashboard, batch reports).
    """
    if not initials:
        return "(no signature)"
    insp = lookup(initials)
    if insp is None:
        return f"{initials.upper()} (unknown inspector)"
    return f"{insp.initials} — {insp.name}"