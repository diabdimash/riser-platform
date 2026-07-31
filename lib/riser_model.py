"""The riser model as one thing.

A **riser model** is the physical joint type being inspected — HMF, FT-H,
MR6. Everything the system needs to process a joint of that type is
model-specific: the notation vocabulary and vision prompt, the Excel cell
layout for each side, and the clause-routing matrices.

Those three bodies of data live in three packages (``lib.models``,
``lib.sheet_configs``, ``lib.sheet_configs.routing``) and that's fine —
they're large and independently maintained. What was missing was a single
front door. Callers used to ask three separate registries, each of which
re-normalised the model name with its own private copy of the same
function, and nothing checked that the three agreed. A model registered in
two of the three would fail at runtime, in whichever step was missing.

:func:`get_riser_model` is that front door. A :class:`RiserModel` cannot be
constructed unless every required part is present, so a half-registered
model fails immediately and by name, rather than silently producing
wrong-shaped output later.

    >>> rm = get_riser_model("FT-H")     # normalisation lives here, once
    >>> rm.name
    'FTH'
    >>> rm.spec.components["MT"]
    'Main Tube'
    >>> cfg = rm.config("Box")
    >>> keys = rm.route("Box", is_mt=False, damage="Pit", location="SG")

Adding a new riser model
------------------------
1. ``lib/models/<name>.py`` exposing ``SPEC``, registered in
   ``lib/models/__init__.py``.
2. ``lib/sheet_configs/<name>_{box,pin,maintube}.py``, registered in
   ``lib/sheet_configs/__init__.py``.
3. ``lib/sheet_configs/routing/<name>.py`` with the six required matrices,
   registered in ``lib/sheet_configs/routing/__init__.py``.
4. An entry in ``RISER_TYPE_FOR_MODEL`` in ``lib/merit/payload.py`` — only
   if the model is uploaded to Merit. That mapping is Merit's enum, not a
   property of the joint, so it deliberately lives with the adapter; it
   raises a clear error if missing.

Miss any of 1–3 and :func:`get_riser_model` refuses to build the model,
naming what's absent. ``tests/test_riser_model.py`` checks every registered
model for completeness, so a new model is covered the day it's added.

The Merit riser-type mapping is deliberately NOT here: it translates our
vocabulary into an external system's enum, which is the adapter's job.
Hanging it on the domain object would couple the core to an integration
it otherwise knows nothing about.
"""

from __future__ import annotations

from . import models as _models
from . import sheet_configs as _sheet_configs
from .model_names import normalize_model_name as _normalize_model_name
from .sheet_configs import routing as _routing

__all__ = [
    "RiserModel",
    "get_riser_model",
    "available_riser_models",
    "UnknownRiserModel",
    "IncompleteRiserModel",
]


SIDES = ("Box", "Pin", "MainTube")
"""Sheet sides every riser model must provide a config for."""

REQUIRED_ROUTING_MATRICES = (
    "ROUTING_BOX_LINE",
    "ROUTING_BOX_MT",
    "ROUTING_BOX_LP",
    "ROUTING_PIN_LINE",
    "ROUTING_PIN_MT",
    "ROUTING_PIN_LP",
)
"""Routing matrices every model must define.

``ROUTING_PIN_SS`` is intentionally absent — the Seal Sub section exists
only on the FT-H Pin sheet, and ``route_ss`` returns None where it doesn't
apply.
"""


class UnknownRiserModel(KeyError):
    """Raised when a name doesn't match any registered riser model."""


class IncompleteRiserModel(ValueError):
    """Raised when a registered model is missing one of its required parts.

    This is the half-registered case: the model exists in one registry but
    not another. Failing here — at lookup time, naming the missing part —
    is the point of this module.
    """


normalize_name = _normalize_model_name
"""Canonicalise a riser-model name — see :mod:`lib.model_names`.

Re-exported here because this is where callers meet the model concept.
The implementation lives in its own dependency-free module so the
registries below can share the single copy without an import cycle.
"""


class RiserModel:
    """One riser model's complete data, behind one interface.

    Instances are built by :func:`get_riser_model` and cached; treat them
    as immutable. Construction validates that every required part is
    present, so an instance is by definition complete.
    """

    __slots__ = ("name", "spec", "_configs", "_routing_module")

    def __init__(self, name, spec, configs, routing_module):
        self.name = name
        self.spec = spec
        self._configs = configs
        self._routing_module = routing_module

    # -- sheet configs ------------------------------------------------

    def config(self, side):
        """Return the sheet config for ``side`` ("Box"/"Pin"/"MainTube").

        Every model is validated to have all three, so this never returns
        None for a valid side. An unrecognised side is a programming
        error and raises.
        """
        try:
            return self._configs[side]
        except KeyError:
            raise ValueError(
                f"Unknown sheet side {side!r} for riser model {self.name}; "
                f"expected one of {list(SIDES)}."
            ) from None

    # -- clause routing -----------------------------------------------
    #
    # The model is implicit: callers used to pass a model *string* into
    # the routing package, which then re-normalised it. Holding the
    # resolved module here removes that round-trip.

    def route(self, side, is_mt, damage, location):
        """Route a (damage, location) pair to sub-field keys.

        Returns a list of sub-field keys, the ``ALL`` or ``NA`` sentinel,
        or None when the pair isn't in this model's matrix.
        """
        mod = self._routing_module
        if side == "Box":
            matrix = mod.ROUTING_BOX_MT if is_mt else mod.ROUTING_BOX_LINE
        else:
            matrix = mod.ROUTING_PIN_MT if is_mt else mod.ROUTING_PIN_LINE
        return matrix.get((damage, location))

    def route_lp(self, side, damage, location=None):
        """Route an LP (Lower Pipe) clause."""
        mod = self._routing_module
        matrix = mod.ROUTING_BOX_LP if side == "Box" else mod.ROUTING_PIN_LP
        return matrix.get((damage, location))

    def route_ss(self, side, damage, location=None):
        """Route an SS (Seal Sub) clause.

        SS is FT-H Pin-only. Returns None for models or sides without an
        SS section, and callers reject the finding with a warning.
        """
        if side != "Pin":
            return None
        matrix = getattr(self._routing_module, "ROUTING_PIN_SS", None)
        if matrix is None:
            return None
        return matrix.get((damage, location))

    def __repr__(self):
        return f"<RiserModel {self.name}>"


def _build(canonical_name):
    """Assemble a RiserModel, validating that every required part exists.

    Raises IncompleteRiserModel naming precisely what's missing. Kept
    separate from the cache so tests can exercise validation directly.
    """
    missing = []

    spec = _models.get_spec(canonical_name)
    if spec is None:
        missing.append("spec (lib/models/__init__.py: _SPECS)")

    configs = {}
    for side in SIDES:
        cfg = _sheet_configs.get_config(canonical_name, side)
        if cfg is None:
            missing.append(
                f"{side} sheet config (lib/sheet_configs/__init__.py: _REGISTRY)"
            )
        else:
            configs[side] = cfg

    routing_module = _routing._MODULES.get(canonical_name)
    if routing_module is None:
        missing.append(
            "routing module (lib/sheet_configs/routing/__init__.py: _MODULES)"
        )
    else:
        for matrix_name in REQUIRED_ROUTING_MATRICES:
            if not hasattr(routing_module, matrix_name):
                missing.append(f"routing.{matrix_name}")

    if missing:
        raise IncompleteRiserModel(
            f"Riser model {canonical_name!r} is registered but incomplete. "
            f"Missing: {'; '.join(missing)}. "
            f"See lib/riser_model.py for the registration checklist."
        )

    return RiserModel(canonical_name, spec, configs, routing_module)


_CACHE = {}


def _known_names():
    """Every name registered in any of the three underlying registries.

    Deliberately a union, not an intersection: a model present in only one
    registry is *known* but incomplete, and should produce an
    IncompleteRiserModel (which says what's missing) rather than an
    UnknownRiserModel (which would wrongly suggest a typo).
    """
    names = set(_models.AVAILABLE_SPECS)
    names |= {normalize_name(n) for n in _sheet_configs.AVAILABLE_MODELS}
    names |= set(_routing._MODULES)
    names.discard(None)
    return names


def available_riser_models():
    """Sorted names of every registered riser model."""
    return sorted(_known_names())


def get_riser_model(name):
    """Look up a riser model by name. The one front door.

    Accepts any case and tolerates dashes ("FT-H", "fth", "FTH").

    Raises :class:`UnknownRiserModel` if the name isn't registered
    anywhere, or :class:`IncompleteRiserModel` if it's registered but
    missing required parts. It never returns None — a caller that gets a
    RiserModel back has a complete one.
    """
    canonical = normalize_name(name)
    if canonical is None:
        raise UnknownRiserModel(
            f"Riser model name must be a non-empty string, got {name!r}. "
            f"Known models: {available_riser_models()}."
        )
    cached = _CACHE.get(canonical)
    if cached is not None:
        return cached
    if canonical not in _known_names():
        raise UnknownRiserModel(
            f"Unknown riser model {name!r} (normalised to {canonical!r}). "
            f"Known models: {available_riser_models()}."
        )
    model = _build(canonical)
    _CACHE[canonical] = model
    return model
