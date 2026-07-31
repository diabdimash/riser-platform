"""Cell coordinates for the FT-H MAIN TUBE inspection sheet.

Same three-row structure as HMF Maintube:
    RH  - Riser Hardware (Riser Clamps and Clamp Hardware)
    BM  - Buoyancy Module/Shims (BM and RG both route here)
    EC  - External Coating (Entire Joint Condition)

Sheet labels differ from HMF ("Buoyancy Module/Shims" vs "Buoyancy Module")
but the routing logic treats them identically. Shims aren't a separate
inspection target — they're included within the BM row's findings.

Coordinates verified against FT-H_Maintube_Annual_Inspection_Sheet.xlsx
(Doc OPS-570-SF-1032 Rev 03).
"""

CONFIG = {
    "model":         "FTH",
    "side":          "MainTube",   # not Pin or Box; this is the third sheet
    "template_file": "FTH_MAIN.xlsx",
    "sheet_name":    "MAIN TUBE",

    "meta": {
        "serial":  "B5",
        "rfid":    "L5",
    },

    "components": {
        "RH": {
            "name": "Riser Hardware (Riser Clamps and Clamp Hardware)",
            "condition": "D8",
            "notes":     "D9",
        },
        "BM": {
            "name": "Buoyancy Module/Shims",
            "condition": "D22",
            "notes":     "D23",
        },
        "EC": {
            "name": "External Coating (Entire Joint Condition)",
            "condition": "D36",
            "notes":     "D37",
        },
    },
}