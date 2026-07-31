
"""Routing matrices for FT-H riser inspection sheets.

Differences from HMF (deliberately enumerated here so future edits
don't accidentally diverge in unintended ways):

  * **DPG location qualifier (Pin-only).** DPG (Dowel Pin Groove) is
    Pin-only on FT-H. Per direction from the project lead, DPG is
    routed identically to LE for every damage code on Pin line and
    Pin MT matrices. When the formal FT-H DPG specification is
    written, revisit the (damage, "DPG") entries below in
    ROUTING_PIN_LINE and ROUTING_PIN_MT.

  * **Box LP — all NA.** The FT-H Box sheet has no Lifting Tool
    Profile section. Every (damage, location) pair in ROUTING_BOX_LP
    is marked NA, so any LP clause arriving from a Box photo is
    cleanly rejected at routing time with a clear "NA per FT-H Box
    matrices" warning, rather than being silently dropped or routed
    to non-existent cells.

  * **Pin LP, Box/Pin line, Box/Pin MT** — content copied verbatim
    from HMF (no shared state with hmf.py). When the FT-H standard
    introduces matrix changes, edit them here only.

Sentinels:
    ALL = fill every sub-field the component has at the given zones
    NA  = combination is not valid; clause is dropped with a warning
"""

ALL = "__ALL__"
NA = "__NA__"


# ─────────────────────────────────────────────────────────────────────
# Box End - line components (C, K, H1, H2, B)
# Sub-fields on FT-H Box: wall (A/B/C/D), sg_pit (A/B/C/D), sg_scor (A/B/C/D)
# Routing content: copied from HMF.
# ─────────────────────────────────────────────────────────────────────
ROUTING_BOX_LINE = {
    ("GS",   None): ["wall"],
    ("GS",   "LE"): ["wall"],
    ("GS",   "SG"): ["sg_scor"],
    ("GS",   "TB"): ["wall"],
    ("Scor", None): ALL,
    ("Scor", "LE"): ["wall"],
    ("Scor", "SG"): ["sg_scor"],
    ("Scor", "TB"): ["wall"],
    ("Gal",  None): ["wall"],
    ("Gal",  "LE"): ["wall"],
    ("Gal",  "SG"): ["sg_scor"],
    ("Gal",  "TB"): ["wall"],
    ("MD",   None): ALL,
    ("MD",   "LE"): ["wall"],
    ("MD",   "SG"): ["sg_scor"],
    ("MD",   "TB"): ["wall"],
    ("Cor",  None): ["wall"],
    ("Cor",  "LE"): ["wall"],
    ("Cor",  "SG"): ["sg_pit"],
    ("Cor",  "TB"): ["wall"],
    ("Pit",  None): ALL,
    ("Pit",  "LE"): ["wall"],
    ("Pit",  "SG"): ["sg_pit"],
    ("Pit",  "TB"): ["wall"],
    ("HP",   None): ["wall"],
    ("HP",   "LE"): ["wall"],
    ("HP",   "SG"): ["sg_scor"],
    ("HP",   "TB"): ["wall"],
}

# ─────────────────────────────────────────────────────────────────────
# Box End - Main Tube (MT)
# Sub-fields on FT-H Box MT: wall (A), isf_pit (A), isf_scor (A)
# Routing content: copied from HMF.
# SG and TB are NA for all damage codes.
# ─────────────────────────────────────────────────────────────────────
ROUTING_BOX_MT = {
    ("GS",   None): ["wall", "isf_scor"],
    ("GS",   "SG"): NA,
    ("GS",   "TB"): NA,
    ("GS",   "LE"): ["wall"],
    ("Scor", None): ["wall", "isf_scor"],
    ("Scor", "SG"): NA,
    ("Scor", "TB"): NA,
    ("Scor", "LE"): ["wall"],
    ("Gal",  None): ["wall", "isf_scor"],
    ("Gal",  "SG"): NA,
    ("Gal",  "TB"): NA,
    ("Gal",  "LE"): ["wall"],
    ("MD",   None): ["wall", "isf_scor"],
    ("MD",   "SG"): NA,
    ("MD",   "TB"): NA,
    ("MD",   "LE"): ["wall"],
    ("Cor",  None): ["wall", "isf_pit"],
    ("Cor",  "SG"): NA,
    ("Cor",  "TB"): NA,
    ("Cor",  "LE"): ["wall"],
    ("Pit",  None): ["wall", "isf_pit"],
    ("Pit",  "SG"): NA,
    ("Pit",  "TB"): NA,
    ("Pit",  "LE"): ["wall"],
    ("HP",   None): ["wall", "isf_scor"],
    ("HP",   "LE"): ["wall"],
    ("HP",   "SG"): NA,
    ("HP",   "TB"): NA,
}

# ─────────────────────────────────────────────────────────────────────
# Pin End - line components (C, K, H1, H2, B)
# Sub-fields on FT-H Pin: wall (A/B/C), isf_pit (A/B/C), isf_scor (A/B/C)
#
# Per Appendix B.4: LE routes to wall only (not wall + isf_*) — the
# isf_* sub-fields are filled only by the (none) entry. DPG does NOT
# appear as a column on B.4 — DPG is MT-only on FT-H. Every (damage,
# DPG) entry here is therefore NA so a Pin-LINE finding written with
# DPG is rejected with a clear warning at routing time.
# ─────────────────────────────────────────────────────────────────────
ROUTING_PIN_LINE = {
    ("GS",   None): ["wall", "isf_scor"],
    ("GS",   "LE"): ["wall"],
    ("GS",   "DPG"): NA,                     # DPG is MT-only, NA on Pin line
    ("Scor", None): ["wall", "isf_scor"],
    ("Scor", "LE"): ["wall"],
    ("Scor", "DPG"): NA,
    ("Gal",  None): ["wall", "isf_scor"],
    ("Gal",  "LE"): ["wall"],
    ("Gal",  "DPG"): NA,
    ("MD",   None): ["wall", "isf_scor"],
    ("MD",   "LE"): ["wall"],
    ("MD",   "DPG"): NA,
    ("Cor",  None): ["wall", "isf_pit"],
    ("Cor",  "LE"): ["wall"],
    ("Cor",  "DPG"): NA,
    ("Pit",  None): ["wall", "isf_pit"],
    ("Pit",  "LE"): ["wall"],
    ("Pit",  "DPG"): NA,
    ("TD",   None): ["wall"],
    ("TD",   "LE"): NA,
    ("TD",   "DPG"): NA,
    ("HP",   None): ["wall"],
    ("HP",   "LE"): ["wall"],
    ("HP",   "DPG"): NA,
}

# ─────────────────────────────────────────────────────────────────────
# Pin End - Main Tube (MT)
# Sub-fields on FT-H Pin MT: wall (A), isf_pit (A), isf_scor (A),
#                            ltp_pit (A), ltp_scor (A)
#
# Per Appendix B.5(MT): LE and DPG both route to wall only (not
# wall + isf_*) — the isf_* sub-fields are filled only by the (none)
# entry. DPG mirrors LE per the placeholder note at the top of
# Appendix B. TD is NA across all qualifiers on Pin MT — B.5 omits
# the TD row entirely (TD is a thread-damage code; on FT-H Pin it's
# valid only on line components per B.4, not on the Main Tube).
# ─────────────────────────────────────────────────────────────────────
ROUTING_PIN_MT = {
    ("GS",   None): ["wall", "isf_scor"],
    ("GS",   "LE"): ["wall"],
    ("GS",   "DPG"): ["wall"],               # DPG mirrors LE per Appendix B note
    ("Scor", None): ["wall", "isf_scor"],
    ("Scor", "LE"): ["wall"],
    ("Scor", "DPG"): ["wall"],
    ("Gal",  None): ["wall", "isf_scor"],
    ("Gal",  "LE"): ["wall"],
    ("Gal",  "DPG"): ["wall"],
    ("MD",   None): ["wall", "isf_scor"],
    ("MD",   "LE"): ["wall"],
    ("MD",   "DPG"): ["wall"],
    ("Cor",  None): ["wall", "isf_pit"],
    ("Cor",  "LE"): ["wall"],
    ("Cor",  "DPG"): ["wall"],
    ("Pit",  None): ["wall", "isf_pit"],
    ("Pit",  "LE"): ["wall"],
    ("Pit",  "DPG"): ["wall"],
    ("TD",   None): NA,                      # TD is Pin-LINE only on FT-H
    ("TD",   "LE"): NA,
    ("TD",   "DPG"): NA,
    ("HP",   None): ["wall", "isf_pit"],
    ("HP",   "LE"): ["wall"],
    ("HP",   "DPG"): NA,
}

# ─────────────────────────────────────────────────────────────────────
# Box End - Lifting Tool Profile (LP) — ALL NA on FT-H.
# FT-H Box has no LP section. Every (damage, location) pair is NA so
# LP clauses arriving from Box photos are rejected at routing time
# with a clear warning rather than silently dropping or routing to
# non-existent cells.
# ─────────────────────────────────────────────────────────────────────
ROUTING_BOX_LP = {
    ("GS",   None): NA,
    ("GS",   "LE"): NA,
    ("GS",   "SG"): NA,
    ("GS",   "TB"): NA,
    ("Scor", None): NA,
    ("Scor", "LE"): NA,
    ("Scor", "SG"): NA,
    ("Scor", "TB"): NA,
    ("Gal",  None): NA,
    ("Gal",  "LE"): NA,
    ("Gal",  "SG"): NA,
    ("Gal",  "TB"): NA,
    ("MD",   None): NA,
    ("MD",   "LE"): NA,
    ("MD",   "SG"): NA,
    ("MD",   "TB"): NA,
    ("Cor",  None): NA,
    ("Cor",  "LE"): NA,
    ("Cor",  "SG"): NA,
    ("Cor",  "TB"): NA,
    ("Pit",  None): NA,
    ("Pit",  "LE"): NA,
    ("Pit",  "SG"): NA,
    ("Pit",  "TB"): NA,
    ("HP",   None): NA,
    ("HP",   "LE"): NA,
    ("HP",   "SG"): NA,
    ("HP",   "TB"): NA,
}

# ─────────────────────────────────────────────────────────────────────
# Pin End - Lifting Tool Profile (LP)
# Sub-fields on FT-H Pin MT: ltp_pit (A), ltp_scor (A)
# Routing content: copied from HMF, plus DPG entries (DPG routed as LE).
# ─────────────────────────────────────────────────────────────────────
ROUTING_PIN_LP = {
    ("GS",   None): ["ltp_scor"],
    ("GS",   "LE"): NA,
    ("GS",   "DPG"): NA,                     # DPG matches LE behavior
    ("Scor", None): ["ltp_scor"],
    ("Scor", "LE"): NA,
    ("Scor", "DPG"): NA,
    ("Gal",  None): ["ltp_scor"],
    ("Gal",  "LE"): NA,
    ("Gal",  "DPG"): NA,
    ("MD",   None): ["ltp_scor"],
    ("MD",   "LE"): NA,
    ("MD",   "DPG"): NA,
    ("Cor",  None): ["ltp_pit"],
    ("Cor",  "LE"): NA,
    ("Cor",  "DPG"): NA,
    ("Pit",  None): ["ltp_pit"],
    ("Pit",  "LE"): NA,
    ("Pit",  "DPG"): NA,
    ("TD",   None): NA,
    ("TD",   "LE"): NA,
    ("TD",   "DPG"): NA,
    ("HP",   None): ["ltp_scor"],
    ("HP",   "LE"): NA,
    ("HP",   "DPG"): NA,
}


# ─────────────────────────────────────────────────────────────────────
# Pin End — Seal Sub (SS)
#
# SS is a pseudo-component on the Pin side (sister to LP). Its findings
# route to the SAME wall / isf_pit / isf_scor cells as Pin MT, with a
# "Seal Sub" prefix in the notes that distinguishes them from regular
# MT findings.
#
# The DP qualifier is SS-only — DP on any other component is rejected
# at fill time. DP on SS routes only for MD; every other damage code
# on DP is NA per spec.
#
# Note-rendering specifics (handled in fill.py, not here):
#   LE  → cell goes to zone A, but notes display "zone D" literally
#         (the SS subassembly's lead edge is labeled D in inspector
#         vocabulary, not C).
#   SG  → notes include the actual zone and the "SG" qualifier
#         (matches default describe_clause behavior — "on seal groove
#         zone X" — so no extra handling needed).
#   TB  → notes include the actual zone (default behavior).
#   DP  → notes display "on dowel pin" (default behavior).
# ─────────────────────────────────────────────────────────────────────
ROUTING_PIN_SS = {
    ("GS",   None): ["wall"],
    ("GS",   "LE"): ["wall"],
    ("GS",   "SG"): ["wall", "isf_scor"],
    ("GS",   "TB"): ["wall"],
    ("GS",   "DP"): NA,
    ("Scor", None): ["wall"],
    ("Scor", "LE"): ["wall"],
    ("Scor", "SG"): ["wall", "isf_scor"],
    ("Scor", "TB"): ["wall"],
    ("Scor", "DP"): NA,
    ("Gal",  None): ["wall"],
    ("Gal",  "LE"): ["wall"],
    ("Gal",  "SG"): ["wall", "isf_scor"],
    ("Gal",  "TB"): ["wall"],
    ("Gal",  "DP"): NA,
    ("MD",   None): ["wall"],
    ("MD",   "LE"): ["wall"],
    ("MD",   "SG"): ["wall", "isf_scor"],
    ("MD",   "TB"): ["wall"],
    ("MD",   "DP"): ["wall"],                # only MD is valid on DP
    ("Cor",  None): ["wall"],
    ("Cor",  "LE"): ["wall"],
    ("Cor",  "SG"): ["wall", "isf_pit"],
    ("Cor",  "TB"): ["wall"],
    ("Cor",  "DP"): NA,
    ("Pit",  None): ["wall"],
    ("Pit",  "LE"): ["wall"],
    ("Pit",  "SG"): ["wall", "isf_pit"],
    ("Pit",  "TB"): ["wall"],
    ("Pit",  "DP"): NA,
    ("HP",   None): ["wall"],
    ("HP",   "LE"): ["wall"],
    ("HP",   "SG"): ["wall", "isf_scor"],
    ("HP",   "TB"): ["wall"],
    ("HP",   "DP"): NA,
}