"""Routing matrices for HMF riser inspection sheets.

Updated to match HMF_Matrices.docx (April 2026 revision):
  Matrix 1:   Box End line components (H1, H2, C, K, B)
  Matrix 2:   Box End Main Tube (MT)
  Matrix 2.1: Box End Lifting Tool Profile (LP)
  Matrix 3:   Pin End line components (H1, H2, C, K, B)
  Matrix 4:   Pin End Main Tube (MT)
  Matrix 4.1: Pin End Lifting Tool Profile (LP)

Sentinels:
    ALL = fill every sub-field the component has at the given zones
    NA  = combination is not valid; clause is dropped with a warning

This module is HMF-only. The FT-H matrices live in fth.py as a
deliberately separate copy — changes here MUST NOT affect FT-H.
"""

ALL = "__ALL__"
NA = "__NA__"


# Matrix 1: Box End - line components (C, K, H1, H2, B)
# Sub-fields: wall (A/B/C), sg_pit (A/B), sg_scor (A/B)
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

# Matrix 2: Box End - Main Tube (MT)
# Sub-fields: wall (A/B/C), isf_pit (A/B/C), isf_scor (A/B/C)
# SG and TB are NA for all damage codes.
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
    ("HP",   "SG"): NA,
    ("HP",   "TB"): NA,
    ("HP",   "LE"): ["wall"],
}

# Matrix 3: Pin End - line components (C, K, H1, H2, B)
# Sub-fields: wall (A/B/C), isf_pit (A/B/C), isf_scor (A/B/C)
ROUTING_PIN_LINE = {
    ("GS",   None): ["wall", "isf_scor"],
    ("GS",   "LE"): ["wall", "isf_scor"],
    ("Scor", None): ["wall", "isf_scor"],
    ("Scor", "LE"): ["wall", "isf_scor"],
    ("Gal",  None): ["wall", "isf_scor"],
    ("Gal",  "LE"): ["wall", "isf_scor"],
    ("MD",   None): ["wall", "isf_scor"],
    ("MD",   "LE"): ["wall", "isf_scor"],
    ("Cor",  None): ["wall", "isf_pit"],
    ("Cor",  "LE"): ["wall", "isf_pit"],
    ("Pit",  None): ["wall", "isf_pit"],
    ("Pit",  "LE"): ["wall", "isf_pit"],
    ("TD",   None): ["wall"],
    ("TD",   "LE"): NA,
    ("HP",   None): ["wall"],
    ("HP",   "LE"): ["wall"],
}

# Matrix 4: Pin End - Main Tube (MT)
# Sub-fields: wall (A/B/C), isf_pit (A/B/C), isf_scor (A/B/C)
ROUTING_PIN_MT = {
    ("GS",   None): ["wall", "isf_scor"],
    ("GS",   "LE"): ["wall", "isf_scor"],
    ("Scor", None): ["wall", "isf_scor"],
    ("Scor", "LE"): ["wall", "isf_scor"],
    ("Gal",  None): ["wall", "isf_scor"],
    ("Gal",  "LE"): ["wall", "isf_scor"],
    ("MD",   None): ["wall", "isf_scor"],
    ("MD",   "LE"): ["wall", "isf_scor"],
    ("Cor",  None): ["wall", "isf_pit"],
    ("Cor",  "LE"): ["wall", "isf_pit"],
    ("Pit",  None): ["wall", "isf_pit"],
    ("Pit",  "LE"): ["wall", "isf_pit"],
    ("TD",   None): ["wall"],
    ("TD",   "LE"): NA,
    ("HP",   None): ["wall", "isf_pit"],
    ("HP",   "LE"): ["wall"],
}

# Matrix 2.1: Box End - Lifting Tool Profile (LP)
# Sub-fields on MT config: ltp_pit (A/B/C), ltp_scor (A/B/C)
ROUTING_BOX_LP = {
    ("GS",   None): ["ltp_scor"],
    ("GS",   "SG"): NA,
    ("GS",   "TB"): NA,
    ("Scor", None): ["ltp_scor"],
    ("Scor", "SG"): NA,
    ("Scor", "TB"): NA,
    ("Gal",  None): ["ltp_scor"],
    ("Gal",  "SG"): NA,
    ("Gal",  "TB"): NA,
    ("MD",   None): ["ltp_scor"],
    ("MD",   "SG"): NA,
    ("MD",   "TB"): NA,
    ("Cor",  None): ["ltp_pit"],
    ("Cor",  "SG"): NA,
    ("Cor",  "TB"): NA,
    ("Pit",  None): ["ltp_pit"],
    ("Pit",  "SG"): NA,
    ("Pit",  "TB"): NA,
    ("HP",   None): ["ltp_scor"],
    ("HP",   "SG"): NA,
    ("HP",   "TB"): NA,
}

# Matrix 4.1: Pin End - Lifting Tool Profile (LP)
# Sub-fields on MT config: ltp_pit (A/B/C), ltp_scor (A/B/C)
ROUTING_PIN_LP = {
    ("GS",   None): ["ltp_scor"],
    ("GS",   "LE"): NA,
    ("Scor", None): ["ltp_scor"],
    ("Scor", "LE"): NA,
    ("Gal",  None): ["ltp_scor"],
    ("Gal",  "LE"): NA,
    ("MD",   None): ["ltp_scor"],
    ("MD",   "LE"): NA,
    ("Cor",  None): ["ltp_pit"],
    ("Cor",  "LE"): NA,
    ("Pit",  None): ["ltp_pit"],
    ("Pit",  "LE"): NA,
    ("TD",   None): NA,
    ("TD",   "LE"): NA,
    ("HP",   None): ["ltp_scor"],
    ("HP",   "LE"): NA,
}