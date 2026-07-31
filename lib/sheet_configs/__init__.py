






from .hmf_box import CONFIG as _HMF_BOX
from .hmf_pin import CONFIG as _HMF_PIN
from .hmf_maintube import CONFIG as _HMF_MT

from .fth_box import CONFIG as _FTH_BOX
from .fth_pin import CONFIG as _FTH_PIN
from .fth_maintube import CONFIG as _FTH_MT

AVAILABLE_MODELS = ["HMF", "FTH"]
AVAILABLE_PHOTO_TYPES = ["BOX", "PIN", "RH BOX", "RH PIN"]

_REGISTRY = {
    ("HMF", "Box"):      _HMF_BOX,
    ("HMF", "Pin"):      _HMF_PIN,
    ("HMF", "MainTube"): _HMF_MT,
    ("FTH", "Box"):      _FTH_BOX,
    ("FTH", "Pin"):      _FTH_PIN,
    ("FTH", "MainTube"): _FTH_MT,
}


from ..model_names import normalize_model_name as _normalize_model


def get_config(model, side):
    """Look up a sheet config by model + side.

    Internal accessor — callers should use
    ``lib.riser_model.get_riser_model(model).config(side)``, which
    resolves the whole model at once and fails loudly if it is
    unregistered or incomplete. This function is what that front door
    reads, and it still returns ``None`` for a missing entry so the
    front door can report precisely which part is absent.

    ``model`` accepts case-insensitive names with optional dashes
    ("FT-H", "ft-h", "FTH" all map to the same entry). ``side`` must
    be exactly one of "Box", "Pin", or "MainTube".

    Returns ``None`` if the (model, side) pair isn't registered.
    """
    key = _normalize_model(model)
    if key is None:
        return None
    return _REGISTRY.get((key, side))