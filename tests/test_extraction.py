"""Tests for the pure interpretation zone of ``extract_from_image``.

Every test here drives a canned model response through the vision-extractor
seam (``FakeVisionExtractor``) and asserts on the resulting ``Extraction``.
No network, no API key needed — the fake ignores both. This is exactly the
payoff of candidate 2: the fragile parts (fence-stripping, tolerant JSON
recovery, the INSP-signature fallback, missing-component warnings) are now
exercisable in milliseconds.
"""

import json

from PIL import Image

from lib.extraction import extract_from_image

from fakes import FakeVisionExtractor


def _img():
    """A throwaway image; the fake never looks at it."""
    return Image.new("RGB", (8, 8))


def _run(response, model="HMF"):
    """Run extract_from_image with a canned model response."""
    fake = FakeVisionExtractor(response)
    result = extract_from_image(_img(), "unused-key", model, extractor=fake)
    return result, fake


# ---------------------------------------------------------------------------
# 1. End-to-end: clean JSON parses into the right Extraction.
# ---------------------------------------------------------------------------


def test_clean_json_parses_into_extraction():
    response = json.dumps(
        {
            "joint_number": "J-17",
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
                        },
                    ],
                },
            ],
            "warnings": [],
        }
    )

    result, fake = _run(response)

    assert result.joint_number == "J-17"
    assert result.rfid_present is True
    assert result.photo_type == "BOX"
    assert len(result.findings) == 1
    assert result.findings[0].component == "K"
    # Finding.condition is derived as the worst clause condition.
    assert result.findings[0].condition == 3
    # The seam was actually used, and got the HMF prompt.
    assert len(fake.calls) == 1
    _img_arg, prompt = fake.calls[0]
    assert isinstance(prompt, str) and prompt  # non-empty vision prompt


# ---------------------------------------------------------------------------
# 2. Markdown ```json code fences are stripped before parsing.
# ---------------------------------------------------------------------------


def test_code_fences_are_stripped():
    inner = json.dumps({"photo_type": "PIN", "findings": []})
    response = f"```json\n{inner}\n```"

    result, _ = _run(response)

    assert result.photo_type == "PIN"


# ---------------------------------------------------------------------------
# 3. Trailing prose after the JSON object is tolerated (robust recovery).
# ---------------------------------------------------------------------------


def test_trailing_prose_is_recovered():
    inner = json.dumps({"photo_type": "BOX", "findings": []})
    response = inner + "\n\nNote: the top-left of the photo was slightly blurry."

    result, _ = _run(response)

    assert result.photo_type == "BOX"


# ---------------------------------------------------------------------------
# 4. An INSP-XX signature placed in the findings array is recovered to the
#    signature field, and never leaks out as a real finding.
# ---------------------------------------------------------------------------


def test_inspector_signature_in_findings_is_recovered():
    response = json.dumps(
        {
            "photo_type": "BOX",
            # No top-level signature — the model put it in findings instead.
            "findings": [
                {"component": "INSP", "raw_text": "INSP-DA", "clauses": []},
                {"component": "K", "raw_text": "K-2#", "clauses": [{"condition": 2, "damage": ""}]},
            ],
            "warnings": [],
        }
    )

    result, _ = _run(response)

    assert result.signature == "DA"
    # INSP is never a real finding.
    assert all(f.component != "INSP" for f in result.findings)
    assert any("findings array" in w for w in result.warnings)


# ---------------------------------------------------------------------------
# 5. Missing expected components for the photo type raise a warning.
# ---------------------------------------------------------------------------


def test_missing_expected_components_warns():
    # HMF BOX expects {H1, H2, C, K, B, MT, LP}; we supply only K.
    response = json.dumps(
        {
            "photo_type": "BOX",
            "findings": [
                {"component": "K", "raw_text": "K-2#", "clauses": [{"condition": 2, "damage": ""}]},
            ],
            "warnings": [],
        }
    )

    result, _ = _run(response)

    assert any("Missing expected components" in w for w in result.warnings)
