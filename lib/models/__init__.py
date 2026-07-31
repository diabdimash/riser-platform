"""Per-model specs — vocabulary, validation rules, vision prompt.

Usage:
    from lib.models import get_spec
    spec = get_spec("HMF")  # or "FTH" / "FT-H" — both work
    if spec is None:
        ...  # unknown model
    # spec.components, spec.damage_codes, spec.vision_prompt, ...

For each model the system supports, there is exactly one ``ModelSpec``
instance exposed as ``SPEC`` in that model's module:
    models/hmf.py → models.hmf.SPEC
    models/fth.py → models.fth.SPEC

To add a new model, create a new module that exposes ``SPEC`` and
register it in ``_SPECS`` below.

Name normalization
------------------
``get_spec`` normalizes the lookup key before matching: uppercase,
dashes / whitespace removed. So ``"FT-H"``, ``"ft-h"``, ``"fth"`` and
``"FTH"`` all resolve to the same spec. The standard's name for the
FT-H model has a dash; the registry's canonical key does not. Without
this normalization a config file with ``riser_model = FT-H`` would
silently fall back to the default spec.
"""

from .base import ModelSpec
from . import hmf as _hmf
from . import fth as _fth


_SPECS = {
    "HMF": _hmf.SPEC,
    "FTH": _fth.SPEC,
}


from ..model_names import normalize_model_name as _normalize_model_name


def get_spec(name):
    """Look up a ModelSpec by short name.

    Accepts case-insensitive names and tolerates dashes: "FTH",
    "fth", "FT-H", and "Ft-H" all resolve to the same spec.

    Returns ``None`` if the model is not registered. Callers that
    receive ``None`` should treat it as a hard error — the caller's
    project config refers to a model the system doesn't know about.
    """
    key = _normalize_model_name(name)
    if key is None:
        return None
    return _SPECS.get(key)


AVAILABLE_SPECS = sorted(_SPECS.keys())


__all__ = ["ModelSpec", "get_spec", "AVAILABLE_SPECS"]