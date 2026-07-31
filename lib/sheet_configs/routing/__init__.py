

"""Routing matrices, per model.

Each model has its own complete set of matrices. There is no sharing
of state between models — a change to HMF can never silently leak into
FT-H. The two ``hmf`` and ``fth`` submodules are deliberately kept as
separate copies even where their content is currently identical.

This package is now **data plus sentinels**. Routing lookups go through
``lib.riser_model``::

    get_riser_model("FT-H").route(side, is_mt, damage, location)
    get_riser_model("FT-H").route_lp(side, damage, location)
    get_riser_model("FT-H").route_ss(side, damage, location)

The ``lookup``/``lookup_lp``/``lookup_ss`` functions that used to live
here took a model *string* and re-normalised it with a private copy of
the name normaliser — one of four such copies in the codebase. That
normalisation now happens once, in ``lib.riser_model``, which resolves
the module below and calls into it directly.

Registering a new model here means adding it to ``_MODULES``; the model
is then checked for the required matrices by ``lib.riser_model``.

Sentinels:
    ALL = fill every sub-field the component has at the given zones
    NA  = combination is not valid; clause is dropped with a warning
"""

from . import hmf as _hmf
from . import fth as _fth

# Re-export the sentinels at the package level so callers keep
# importing them from `routing` as before.
ALL = _hmf.ALL
NA = _hmf.NA

# Sanity check at import time: both modules must agree on the sentinels.
# This catches the silent class of bug where someone redefines ALL or
# NA in one of the two files and the matrices end up using different
# values for the same logical meaning.
assert _hmf.ALL == _fth.ALL == ALL, "ALL sentinel diverged between hmf and fth"
assert _hmf.NA == _fth.NA == NA, "NA sentinel diverged between hmf and fth"


_MODULES = {
    "HMF": _hmf,
    "FTH": _fth,
}
