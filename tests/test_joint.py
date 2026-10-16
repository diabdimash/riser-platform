"""Tests for ``lib.joint.process_joint`` — the UI-free sheet-generation core.

These write real xlsx files (from the repo's templates) into pytest's
``tmp_path``. No UI, no ``state`` object, no network.

The last test is the payoff of candidates 2 and 3 together: canned model
text goes in through the vision seam and finished spreadsheets come out on
disk, with nothing mocked but the model itself.
"""

import json

from PIL import Image

from lib.domain import DamageClause, Extraction, Finding
from lib.extraction import extract_from_image
from lib.joint import process_joint

from fakes import FakeVisionExtractor

MODEL = "HMF"
SHORT = "J17"


def _finding(component, condition, damage="Pit", location=None, zones=("A",)):
    """Build a Finding with one clause."""
    return Finding(
        component=component,
        condition=condition,
        clauses=[
            DamageClause(
                damage=damage,
                location=location,
                zones=list(zones),
                condition=condition,
            )
        ],
        raw_text=f"{component}-{condition}#",
    )


def _extraction(photo_type, findings):
    return Extraction(
        joint_number=SHORT,
        rfid_present=True,
        photo_type=photo_type,
        findings=findings,
    )


# ---------------------------------------------------------------------------
# 1. BOX + PIN extractions produce both sheets.
# ---------------------------------------------------------------------------


def test_box_and_pin_sheets_are_written(tmp_path):
    ex_map = {
        "BOX": _extraction("BOX", [_finding("K", 3)]),
        "PIN": _extraction("PIN", [_finding("C", 2)]),
    }

    result = process_joint(ex_map, MODEL, tmp_path, SHORT)

    assert result.errors == []
    assert sorted(result.filenames()) == [f"BOX_{SHORT}.xlsx", f"PIN_{SHORT}.xlsx"]
    assert {w.sheet_type for w in result.written} == {"BOX", "PIN"}
    for written in result.written:
        assert written.path.exists()
        assert written.cell_count > 0
        assert result.fills_by_type()[written.sheet_type] is written.fill


# ---------------------------------------------------------------------------
# 2. RH BOX findings are merged into the BOX sheet's fill.
#
#    RH is exempt from the unmentioned-component rule, so a BOX-only fill
#    leaves the RH row empty. Supplying an RH BOX extraction must populate
#    it — this is the merge rule that had drifted between copies.
# ---------------------------------------------------------------------------


def test_rh_box_is_merged_into_box_fill(tmp_path):
    box_only = process_joint(
        {"BOX": _extraction("BOX", [_finding("K", 3)])},
        MODEL,
        tmp_path / "a",
        SHORT,
    )
    with_rh = process_joint(
        {
            "BOX": _extraction("BOX", [_finding("K", 3)]),
            "RH BOX": _extraction("RH BOX", [_finding("ARK", 4)]),
        },
        MODEL,
        tmp_path / "b",
        SHORT,
    )

    box_cells = box_only.fills_by_type()["BOX"].cell_values
    merged_cells = with_rh.fills_by_type()["BOX"].cell_values

    # The RH row (overall D8 / notes D9 on the HMF Box sheet) is only
    # filled once RH findings are merged in.
    assert "D8" not in box_cells
    assert "D8" in merged_cells
    assert merged_cells["D8"] == 4


# ---------------------------------------------------------------------------
# 3. MAIN_TUBE is generated from the RH extractions.
# ---------------------------------------------------------------------------


def test_maintube_generated_from_rh_extractions(tmp_path):
    ex_map = {
        "RH BOX": _extraction("RH BOX", [_finding("ARK", 3)]),
        "RH PIN": _extraction("RH PIN", [_finding("TC", 2)]),
    }

    result = process_joint(ex_map, MODEL, tmp_path, SHORT)

    assert result.errors == []
    assert result.filenames() == [f"MAIN_TUBE_{SHORT}.xlsx"]
    assert (tmp_path / f"MAIN_TUBE_{SHORT}.xlsx").exists()


# ---------------------------------------------------------------------------
# 4. Partial success: one sheet failing doesn't stop the others.
# ---------------------------------------------------------------------------


def test_one_failing_sheet_does_not_stop_the_others(tmp_path, monkeypatch):
    import lib.joint as joint_mod

    real_build_fill = joint_mod.build_fill

    def exploding_build_fill(extraction, config):
        if config.get("side") == "Box":
            raise RuntimeError("boom")
        return real_build_fill(extraction, config)

    monkeypatch.setattr(joint_mod, "build_fill", exploding_build_fill)

    ex_map = {
        "BOX": _extraction("BOX", [_finding("K", 3)]),
        "PIN": _extraction("PIN", [_finding("C", 2)]),
    }
    result = process_joint(ex_map, MODEL, tmp_path, SHORT)

    # PIN still written; BOX reported as an error rather than raising.
    assert result.filenames() == [f"PIN_{SHORT}.xlsx"]
    assert len(result.errors) == 1
    assert result.errors[0].startswith("BOX: ")
    assert "boom" in result.errors[0]


# ---------------------------------------------------------------------------
# 4b. An unknown riser model is reported, not silently ignored.
#
#     Previously this produced no sheets and no explanation, because each
#     get_config() returned None and every branch was skipped.
# ---------------------------------------------------------------------------


def test_unknown_riser_model_is_reported(tmp_path):
    ex_map = {"BOX": _extraction("BOX", [_finding("K", 3)])}

    result = process_joint(ex_map, "NOT-A-MODEL", tmp_path, SHORT)

    assert result.written == []
    assert len(result.errors) == 1
    assert result.errors[0].startswith("Riser model: ")
    # The message names what was asked for and what is available.
    assert "NOT-A-MODEL" in result.errors[0] or "NOTAMODEL" in result.errors[0]
    assert "HMF" in result.errors[0]
    # No stray files written.
    assert list(tmp_path.glob("*.xlsx")) == []


# ---------------------------------------------------------------------------
# 5. Composition: canned model text -> vision seam -> extraction -> sheets.
#
#    The whole path from "what the model said" to "xlsx on disk", with only
#    the model itself faked.
# ---------------------------------------------------------------------------


def test_full_pipeline_from_canned_model_text_to_xlsx(tmp_path):
    box_json = json.dumps(
        {
            "joint_number": SHORT,
            "rfid_present": True,
            "photo_type": "BOX",
            "signature": "DA",
            "findings": [
                {
                    "component": "K",
                    "raw_text": "K-3# Pit SG",
                    "clauses": [
                        {
                            "damage": "Pit",
                            "location": "SG",
                            "iw_ow": "IW",
                            "zones": ["A"],
                            "condition": 3,
                        }
                    ],
                },
            ],
            "warnings": [],
        }
    )
    pin_json = json.dumps(
        {
            "joint_number": SHORT,
            "rfid_present": True,
            "photo_type": "PIN",
            "signature": "DA",
            "findings": [
                {"component": "C", "raw_text": "C-2#", "clauses": [{"damage": "", "condition": 2}]},
            ],
            "warnings": [],
        }
    )

    # One fake, two queued responses — one per photo.
    fake = FakeVisionExtractor([box_json, pin_json])
    img = Image.new("RGB", (8, 8))

    ex_map = {}
    for _ in range(2):
        ex = extract_from_image(img, "unused-key", MODEL, extractor=fake)
        ex_map[ex.photo_type] = ex

    assert set(ex_map) == {"BOX", "PIN"}

    result = process_joint(ex_map, MODEL, tmp_path, SHORT)

    assert result.errors == []
    assert sorted(result.filenames()) == [f"BOX_{SHORT}.xlsx", f"PIN_{SHORT}.xlsx"]
    for written in result.written:
        assert written.path.exists()
        assert written.path.stat().st_size > 0
    # Both canned responses were consumed through the seam.
    assert len(fake.calls) == 2
