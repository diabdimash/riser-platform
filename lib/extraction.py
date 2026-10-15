
"""Vision-model extraction of inspection findings from a riser photo.

This module owns the API call and the JSON parsing. The per-model
prompt text (notation reference, grammar, examples, common misreads)
lives in lib/models/{hmf,fth}.py as ``spec.vision_prompt`` — each
``extract_from_image`` call takes a model name and looks up the right
spec.

Downstream code (fill, writer) does not know what model or provider
produced the data.
"""

import json
import re

from PIL import Image

from .domain import Extraction, Finding, DamageClause
from .models import get_spec
from .vision import ApiVisionExtractor, VisionExtractor
from . import inspectors as inspector_registry


# ----------------------------------------------------------------------
# Backward-compatible module-level prompt constant.
#
# Anything that imported EXTRACTION_PROMPT from this module before the
# spec refactor still gets the HMF prompt. New code should call
# ``extract_from_image(img, api_key, model=...)`` and let the function
# pick the right spec internally — this constant only exists for
# legacy import compatibility.
# ----------------------------------------------------------------------

EXTRACTION_PROMPT = get_spec("HMF").vision_prompt


# ----------------------------------------------------------------------
# JSON -> domain objects
# ----------------------------------------------------------------------

def _clause_from_json(raw: dict, spec, warnings: list = None) -> DamageClause:
    """Build a DamageClause from one JSON clause object.

    Distinct from ``notation._parse_clause`` which takes a string —
    this builder takes a structured dict straight from the vision
    model's JSON output, so it doesn't run the text parser.

    Damage codes are case-canonicalized via the spec's damage map —
    "cor"/"COR"/"Cor" all become "Cor", "slick"/"SLICK" become
    "Slick", etc. This matches the parser-side behavior and protects
    downstream string-equality checks (``c.damage == "Slick"``,
    ``c.damage == "REPLACE"`` etc.) from vision-model casing
    variations.

    ``warnings``, when provided, gets the same parser-side sanity
    warnings the text path emits — so the model-JSON path doesn't
    silently lose checks like "SG without IW/OW". The model's own
    warnings (from ``data["warnings"]``) are independent of these;
    when the model goes quiet about an interpretive call, these
    code-side warnings still fire.

    ``spec`` is required — callers must pass the model spec
    explicitly so the right damage-code canonicalization is used.
    """
    from .notation import _damage_canonical
    damage_canonical = _damage_canonical(spec)

    damage = raw.get("damage") or raw.get("type") or ""
    location = raw.get("location")
    iw_ow = raw.get("iw_ow")
    zones = raw.get("zones", []) or []
    condition = raw.get("condition")
    note = raw.get("note", "") or ""

    if location == "":
        location = None
    if iw_ow == "":
        iw_ow = None

    # Canonicalize damage code case if it's recognized in this spec.
    if isinstance(damage, str) and damage:
        damage = damage_canonical.get(damage.upper(), damage)

    # SG-without-IW/OW sanity check — applies whether the model
    # narrated it or not. The text-parser path (notation._parse_clause)
    # has the equivalent check; mirroring it here ensures both code
    # paths produce the same warnings on the same data.
    if warnings is not None and location == "SG" and not iw_ow:
        warnings.append(
            "SG without IW/OW annotation; routing to all SG zones — "
            "verify against the photo whether inner or outer wall was meant."
        )

    return DamageClause(
        damage=damage,
        location=location,
        iw_ow=iw_ow,
        zones=list(zones),
        condition=condition,
        note=note.strip(),
    )


_SIGNATURE_RE = re.compile(r"^[A-Za-z]{2,3}$")


def _resolve_signature(raw, warnings: list) -> str | None:
    """Validate and normalize an inspector-signature value.

    Accepts:
      - A bare string of 2-3 letters (e.g. "DA", "da", "JRS").
      - A string formatted as "INSP-DA" (defensive — if the model
        emitted the full token instead of the initials, strip the
        prefix).
      - None or empty string → returns None (no signature present).

    Returns the uppercase initials when valid, or None when the input
    is missing or unparseable. Appends to ``warnings``:
      - "Inspector signature ..." if the value is non-empty but
        doesn't match the expected 2-3 letter format.
      - "Unknown inspector ..." if the initials parse but aren't in
        the registry. Per Phase 1 design, this is a warning not an
        error — the signature is preserved and downstream code uses
        the raw initials in displays where the full name isn't
        available.

    Per Phase 1 design: missing signature is also a warning, but that
    is emitted by the caller (it has more context about which photo
    the signature was missing from).
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        warnings.append(
            f"Inspector signature is not a string: {raw!r}; ignored."
        )
        return None
    candidate = raw.strip()
    if not candidate:
        return None
    # Strip "INSP-" prefix if the model emitted the whole token.
    if candidate.upper().startswith("INSP-"):
        candidate = candidate[5:].strip()
    if not _SIGNATURE_RE.match(candidate):
        warnings.append(
            f"Inspector signature {raw!r} is not 2-3 letters; ignored."
        )
        return None
    initials = candidate.upper()
    if inspector_registry.lookup(initials) is None:
        warnings.append(
            f"Unknown inspector initials: {initials!r}. Signature kept "
            f"as-is — add the inspector to lib/inspectors.json to "
            f"resolve to a full name."
        )
    return initials


def _parse_finding(raw: dict, spec) -> Finding:
    """Build a Finding from one JSON finding object.

    Condition lives on clauses only. Finding.condition is derived as
    max(clause conditions). Forward inheritance fills gaps.

    Recognizes "RG" as a component (case-insensitive): the component
    is normalized to "BM" (same sheet section) and a dynamic
    ``_is_riser_guard`` attribute is set so the comment builder
    renders "Riser Guard, no buoyancy" instead of leaving the prefix
    off. BM and RG are mutually exclusive at the joint level.

    Parser-side warnings (SG-without-IW/OW, unknown component) get
    collected onto ``finding.warnings`` here. These fire regardless
    of whether the vision model itself narrated the same issue —
    that way QA gets a consistent breadcrumb even when the model
    goes quiet about interpretive calls.

    ``spec`` is required — callers must pass the model spec
    explicitly so the right component alias resolution is used.
    """
    from .notation import resolve_component
    s = spec

    clauses_raw = raw.get("clauses")
    if clauses_raw is None:
        clauses_raw = raw.get("damage", []) or []

    # Collect clause-level warnings from the JSON builder.
    clause_warnings = []
    clauses = [
        _clause_from_json(c, s, warnings=clause_warnings)
        for c in clauses_raw if c
    ]

    # Legacy: if model still outputs finding-level condition, use it as
    # fallback for clauses that lack their own condition.
    fallback_cond = raw.get("condition")

    # Ensure at least one clause exists (condition-only case)
    if not clauses and fallback_cond is not None:
        clauses = [DamageClause(condition=fallback_cond, damage="")]

    # Forward-inherit: clause without condition gets previous clause's condition
    prev_cond = fallback_cond
    for clause in clauses:
        if clause.condition is None:
            clause.condition = prev_cond
        prev_cond = clause.condition

    # Finding condition = worst across all clauses (always derived)
    all_conds = [c.condition for c in clauses if c.condition is not None]
    derived_cond = max(all_conds) if all_conds else fallback_cond

    # Detect RG and normalize to BM. The dynamic _is_riser_guard
    # attribute is what downstream code reads to render the "Riser
    # Guard, no buoyancy" prefix in comments.
    raw_component = raw.get("component", "") or ""
    is_riser_guard = raw_component.strip().upper() == "RG"
    component = resolve_component(raw_component, s)

    # Unknown-component check — same as in notation.parse_finding, but
    # applied to the model-JSON path so the warning fires on real
    # extractions (not just text re-parses).
    finding_warnings = []
    if component and component not in s.components:
        finding_warnings.append(
            f"Unknown component code: {raw_component!r} "
            f"(not in {s.name} vocabulary); finding kept but will not "
            f"route to any cells."
        )

    finding_warnings.extend(clause_warnings)

    finding = Finding(
        component=component,
        condition=derived_cond,
        clauses=clauses,
        raw_text=raw.get("raw_text", ""),
        warnings=finding_warnings,
    )
    if is_riser_guard:
        finding._is_riser_guard = True
    return finding


# ----------------------------------------------------------------------
# Main extraction function
# ----------------------------------------------------------------------

def extract_from_image(
    img: Image.Image,
    api_key: str,
    model: str,
    extractor: VisionExtractor = None,
) -> Extraction:
    """Run the vision model on a riser photo and return a structured Extraction.

    ``model`` selects which joint type's vision prompt is sent ("HMF"
    or "FTH"). It is required — callers must pass the project's
    riser model explicitly. Unknown model names are not an error;
    they fall back to the HMF prompt with a warning in the returned
    Extraction so the data is still usable but QA sees the issue.

    Why required: when ``model`` defaulted to "HMF", a caller that
    forgot to pass anything would silently get HMF behaviour for an
    FT-H project (no DPG vocabulary, no zone D, wrong sheet template).
    Requiring an explicit value catches that integration bug at the
    call site instead of producing incorrect data.

    ``extractor`` is the seam to the vision model (see ``lib/vision.py``).
    When omitted, a real :class:`ApiVisionExtractor` is built from
    ``api_key``, so existing call sites are unaffected. Tests pass a fake
    that returns canned model text, which makes everything below the
    call — fence-stripping, JSON recovery, finding parsing, signature
    handling — exercisable without the network.
    """
    if not model:
        raise ValueError(
            "extract_from_image requires an explicit 'model' argument "
            "(e.g. 'HMF' or 'FTH'); pass the project's riser_model."
        )
    spec = get_spec(model)
    fallback_warnings = []
    if spec is None:
        fallback_warnings.append(
            f"Unknown model {model!r} in extract_from_image; using HMF prompt."
        )
        spec = get_spec("HMF")

    if extractor is None:
        extractor = ApiVisionExtractor(api_key)

    text = extractor.extract(img, spec.vision_prompt)
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)

    data, parse_warnings = _robust_json_parse(text)
    if data is None:
        return Extraction(
            raw_json=text,
            warnings=fallback_warnings + parse_warnings,
        )

    findings = [_parse_finding(f, spec) for f in data.get("findings", [])]
    all_warnings = (
        fallback_warnings
        + (data.get("warnings", []) or [])
        + parse_warnings
    )

    # ─────────────────────────────────────────────────────────────────
    # Inspector signature.
    #
    # Primary path: the model returns it in the JSON top-level
    # ``signature`` field (per the prompt instruction).
    #
    # Fallback path: if the model put INSP-XX into the findings array
    # instead, we intercept it here and route it to the signature
    # field. The "INSP" component code is NEVER a real finding — it's
    # always a signature.
    # ─────────────────────────────────────────────────────────────────
    raw_signature = data.get("signature")

    # Filter out any INSP findings and harvest their component values
    # as fallback signature source.
    real_findings = []
    inspector_findings = []
    for f in findings:
        if (f.component or "").upper() == "INSP":
            inspector_findings.append(f)
        else:
            real_findings.append(f)
    findings = real_findings

    if inspector_findings:
        # The vision model put the signature in the findings list.
        # If signature was ALSO at top-level and they disagree, prefer
        # the top-level one and warn. If signature was missing at
        # top-level, pull from the first inspector finding's raw_text.
        from_findings = None
        for f in inspector_findings:
            # raw_text typically looks like "INSP-DA"; we want "DA"
            candidate = (f.raw_text or "").strip()
            if candidate.upper().startswith("INSP-"):
                candidate = candidate[5:].strip()
            if candidate:
                from_findings = candidate
                break

        if raw_signature is None and from_findings:
            raw_signature = from_findings
            all_warnings.append(
                "Inspector signature found in findings array (vision "
                "model put it in the wrong field); recovered to the "
                "signature field."
            )
        elif (
            raw_signature is not None
            and from_findings
            and raw_signature.strip().upper() != from_findings.upper()
        ):
            all_warnings.append(
                f"Inspector signature appears twice with different "
                f"values: top-level {raw_signature!r} vs in-findings "
                f"{from_findings!r}; keeping the top-level value."
            )

    signature = _resolve_signature(raw_signature, all_warnings)

    if signature is None:
        all_warnings.append(
            "Photo has no inspector signature (INSP-XX paint-marker "
            "token). Adoption is incremental — older photos won't "
            "have it; add an inspector via the UI selector to attach "
            "one manually."
        )

    # Check for missing expected components per photo type, using the
    # spec's expected_components map (per-model: e.g. FT-H Box omits LP).
    # Through the same parser as everything else: the prompt warns the model
    # may write "RH-BOX" or "RHBOX", and upper-casing alone silently skipped
    # the RH expected-components check for those spellings.
    from .notation import parse_photo_type
    photo_type = parse_photo_type(
        (data.get("photo_type") or "").replace("_", " ")) or ""
    expected = set(spec.expected_components.get(photo_type, frozenset()))
    if expected and findings:
        from .notation import resolve_component
        found_comps = set()
        for f in findings:
            resolved = resolve_component(f.component, spec)
            found_comps.add(resolved)
        missing = expected - found_comps
        if missing:
            missing_names = ", ".join(sorted(missing))
            all_warnings.append(
                f"Missing expected components for {photo_type}: {missing_names}. "
                f"Check the photo — the model may have missed them."
            )

    return Extraction(
        joint_number=data.get("joint_number"),
        rfid_present=data.get("rfid_present"),
        photo_type=data.get("photo_type"),
        signature=signature,
        findings=findings,
        warnings=all_warnings,
        raw_json=json.dumps(data, indent=2),
    )


# ----------------------------------------------------------------------
# Robust JSON parser (handles extra prose, trailing content, etc.)
# ----------------------------------------------------------------------

def _robust_json_parse(text: str):
    """Parse the model's response tolerantly. Returns (data, warnings)."""
    # Fast path: strict parse
    try:
        return json.loads(text), []
    except json.JSONDecodeError as e:
        first_error = str(e)

    # Recovery: find first '{' and use raw_decode
    decoder = json.JSONDecoder()
    first_brace = text.find("{")
    if first_brace == -1:
        return None, [f"No JSON object found: {first_error}"]

    candidate = text[first_brace:]
    try:
        obj, end = decoder.raw_decode(candidate)
        trailing = candidate[end:].strip()
        return obj, [
            f"Extra content after JSON ({len(trailing)} chars); used first object only."
        ]
    except json.JSONDecodeError:
        pass

    # Recovery: trim to last '}'
    last_brace = text.rfind("}")
    if last_brace != -1:
        trimmed = text[first_brace:last_brace + 1]
        try:
            return json.loads(trimmed), [
                "Trimmed extra content to extract JSON object."
            ]
        except json.JSONDecodeError:
            pass

    return None, [f"Failed to parse JSON: {first_error}"]