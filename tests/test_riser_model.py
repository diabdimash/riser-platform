"""Tests for ``lib.riser_model`` — the single front door to a riser model.

Three groups, each earning its place:

1. **Normalisation / unknown handling** — one normaliser, loud failures.
2. **Equivalence** — the object returns exactly what the old three
   registries returned, which is what proves this refactor changed no
   behaviour.
3. **Completeness** — a deliberately-broken model fails to construct, and
   every registered model is checked for all its parts. This pair is the
   safety property the module exists for: a half-registered MR6 cannot
   silently produce wrong-shaped output.
"""

import pytest

from lib import models as models_pkg
from lib import sheet_configs
from lib.riser_model import (
    IncompleteRiserModel,
    REQUIRED_ROUTING_MATRICES,
    RiserModel,
    SIDES,
    UnknownRiserModel,
    _build,
    available_riser_models,
    get_riser_model,
    normalize_name,
)
from lib.sheet_configs import routing


# ---------------------------------------------------------------------------
# 1. Normalisation and unknown-model handling
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("variant", ["FTH", "fth", "FT-H", "ft-h", " FT-H ", "Ft-H"])
def test_name_variants_resolve_to_the_same_model(variant):
    assert get_riser_model(variant) is get_riser_model("FTH")


def test_canonical_name_is_normalised():
    assert get_riser_model("FT-H").name == "FTH"
    assert normalize_name("  ft-h ") == "FTH"
    assert normalize_name(None) is None
    assert normalize_name("") is None


def test_unknown_model_raises_and_lists_known_models():
    with pytest.raises(UnknownRiserModel) as exc:
        get_riser_model("MR6")
    message = str(exc.value)
    assert "MR6" in message
    # The error tells you what IS available rather than just what isn't.
    assert "HMF" in message and "FTH" in message


def test_empty_name_raises():
    with pytest.raises(UnknownRiserModel):
        get_riser_model(None)
    with pytest.raises(UnknownRiserModel):
        get_riser_model("")


def test_available_riser_models_lists_registered_models():
    assert available_riser_models() == ["FTH", "HMF"]


def test_all_registries_share_one_normaliser():
    """The registries must not carry independent copies of the rule.

    Four private copies is how the registries could drift into
    disagreeing about which model a name refers to. They now all import
    the single implementation in ``lib.model_names``.
    """
    from lib.model_names import normalize_model_name

    assert models_pkg._normalize_model_name is normalize_model_name
    assert sheet_configs._normalize_model is normalize_model_name
    assert normalize_name is normalize_model_name


# ---------------------------------------------------------------------------
# 2. Equivalence with the registries this module fronts.
#    If any of these fail, the refactor changed behaviour.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", available_riser_models())
def test_spec_matches_get_spec(name):
    assert get_riser_model(name).spec is models_pkg.get_spec(name)


@pytest.mark.parametrize("name", available_riser_models())
@pytest.mark.parametrize("side", SIDES)
def test_config_matches_get_config(name, side):
    rm = get_riser_model(name)
    assert rm.config(side) is sheet_configs.get_config(name, side)


@pytest.mark.parametrize("name", available_riser_models())
def test_route_matches_the_underlying_matrix(name):
    """``route`` must return exactly what the model's own matrix holds.

    Compared against the raw matrices rather than the old
    ``routing.lookup`` helper, so this stays a genuine equivalence check
    now that the helper is gone: the matrices are the ground truth.
    """
    rm = get_riser_model(name)
    mod = routing._MODULES[name]
    cases = [
        ("Box", False, "Pit", "SG", mod.ROUTING_BOX_LINE),
        ("Box", True, "Cor", None, mod.ROUTING_BOX_MT),
        ("Pin", False, "Pit", None, mod.ROUTING_PIN_LINE),
        ("Pin", True, "TD", None, mod.ROUTING_PIN_MT),
        ("Box", False, "NoSuchDamage", "NoSuchLocation", mod.ROUTING_BOX_LINE),
    ]
    for side, is_mt, damage, location, matrix in cases:
        assert rm.route(side, is_mt, damage, location) == matrix.get(
            (damage, location)
        )


@pytest.mark.parametrize("name", available_riser_models())
def test_route_lp_matches_the_underlying_matrix(name):
    rm = get_riser_model(name)
    mod = routing._MODULES[name]
    for side, matrix in (("Box", mod.ROUTING_BOX_LP), ("Pin", mod.ROUTING_PIN_LP)):
        for damage, location in [("Pit", "SG"), ("Cor", None), ("Nope", None)]:
            assert rm.route_lp(side, damage, location) == matrix.get(
                (damage, location)
            )


@pytest.mark.parametrize("name", available_riser_models())
def test_route_ss_is_pin_only_and_matches_the_matrix(name):
    """SS exists only on the FT-H Pin sheet; everywhere else returns None."""
    rm = get_riser_model(name)
    mod = routing._MODULES[name]
    ss_matrix = getattr(mod, "ROUTING_PIN_SS", None)

    for damage, location in [("Pit", "SG"), ("MD", "DP"), ("Nope", None)]:
        # Box side never has an SS section, on any model.
        assert rm.route_ss("Box", damage, location) is None
        expected = None if ss_matrix is None else ss_matrix.get((damage, location))
        assert rm.route_ss("Pin", damage, location) == expected

    # Only FT-H defines the SS matrix today.
    assert (ss_matrix is not None) == (name == "FTH")


def test_unknown_side_raises():
    with pytest.raises(ValueError, match="Unknown sheet side"):
        get_riser_model("HMF").config("Sideways")


# ---------------------------------------------------------------------------
# 3. Completeness — the safety property.
# ---------------------------------------------------------------------------

def test_incomplete_model_fails_to_construct_naming_what_is_missing(monkeypatch):
    """A model registered in models/ but missing its Pin config must fail.

    This is the half-registered case that motivated the module. Registering
    a fake model in only some registries mimics forgetting a step when
    adding MR6.
    """
    fake = "MR6"

    # Present in the spec registry and routing, absent from sheet_configs.
    monkeypatch.setitem(models_pkg._SPECS, fake, models_pkg.get_spec("HMF"))
    monkeypatch.setitem(routing._MODULES, fake, routing._MODULES["HMF"])

    with pytest.raises(IncompleteRiserModel) as exc:
        _build(fake)

    message = str(exc.value)
    assert fake in message
    # Names every missing part, not just the first.
    for side in SIDES:
        assert f"{side} sheet config" in message


def test_missing_routing_matrix_is_reported(monkeypatch):
    """A routing module missing one required matrix must fail construction."""
    fake = "MR6"

    class PartialRouting:
        pass

    # Copy every required matrix except one.
    hmf_routing = routing._MODULES["HMF"]
    for matrix_name in REQUIRED_ROUTING_MATRICES[:-1]:
        setattr(PartialRouting, matrix_name, getattr(hmf_routing, matrix_name))
    dropped = REQUIRED_ROUTING_MATRICES[-1]

    monkeypatch.setitem(models_pkg._SPECS, fake, models_pkg.get_spec("HMF"))
    monkeypatch.setitem(routing._MODULES, fake, PartialRouting)
    for side, cfg_side in zip(SIDES, SIDES):
        monkeypatch.setitem(
            sheet_configs._REGISTRY, (fake, cfg_side),
            sheet_configs.get_config("HMF", cfg_side),
        )

    with pytest.raises(IncompleteRiserModel) as exc:
        _build(fake)

    assert dropped in str(exc.value)


@pytest.mark.parametrize("name", available_riser_models())
def test_every_registered_model_is_complete(name):
    """The standing guard: every registered model has all its parts.

    Parameterised over the live registry, so a newly added model (MR6) is
    covered automatically the day it is registered.
    """
    rm = get_riser_model(name)
    assert isinstance(rm, RiserModel)
    assert rm.spec is not None
    for side in SIDES:
        assert rm.config(side) is not None
    for matrix_name in REQUIRED_ROUTING_MATRICES:
        assert hasattr(rm._routing_module, matrix_name)
