"""Canonicalisation of riser-model names. One copy, imported by all.

The standard writes the FT-H model with a dash; the registries key on the
undashed form. Every place that looks a model up therefore has to
canonicalise the name first — and each of them used to carry its own
private copy of this function (``lib.models``, ``lib.sheet_configs``,
``lib.sheet_configs.routing``, plus the resolver in ``lib.riser_model``).
Four copies of one rule is four chances for them to drift apart, and a
drift would mean the registries silently disagreeing about which model a
name refers to.

This module is deliberately dependency-free so anything can import it
without risking a cycle.
"""

__all__ = ["normalize_model_name"]


def normalize_model_name(name):
    """Canonicalise a riser-model name: strip dashes/whitespace, uppercase.

    ``"FT-H"``, ``"ft-h"``, ``" FT-H "`` and ``"FTH"`` all yield ``"FTH"``.

    Returns ``None`` for non-strings and for anything that normalises to
    empty, so callers can treat ``None`` as "not a usable model name".
    """
    if not isinstance(name, str):
        return None
    return name.replace("-", "").replace(" ", "").strip().upper() or None
