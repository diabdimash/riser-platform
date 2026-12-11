# Extraction warnings: too many, mostly noise

Status: open. Waiting on answers to the questions below.

Deferred by the user on 2026-10-15. Must be settled before any project runs
**Autonomous**: there, any warning sends a joint to a person (ADR-0009), and at
today's rate every joint would be flagged.

## What the first real run showed

FT-H `Test` folder, 4 joints, 16 photos: **43 warnings**, from four causes.

1. **Reported twice (27).** The vision model writes its own warnings and the
   code then runs the same checks: "SG without IW/OW" (12 from code + 7 from
   the model), "MT missing on PIN" (4 + 4).
2. **FT-H PIN expects MT (8).** `expected_components["PIN"]` for FTH includes
   MT; all 4 joints lacked it on the PIN photo. Probably the expectation, not
   the joints.
3. **Plain "SG" (19).** SG with no IW/OW is routed to all SG zones and warned
   about; `lib/notation.py` itself calls the routing "usually correct".
4. **Genuine (~10).** Unknown inspector `JHD` (2x); illegible notes ("BYC
   B;CRACK", "(OR"); an H1 mark on an RH BOX photo, correctly ignored; joint
   folder `PAR-101B` whose photo reads "PAR-101" — nothing cross-checks the
   painted number against the folder name. Some model "warnings" are remarks
   ("Zone D … valid on FT-H Box").

## Questions for the user

1. FT-H: is MT normally painted on the PIN photo, or only on BOX?
2. Plain "SG": normal practice meaning both walls, or an omission to check?
3. Who is `JHD`? (Full name for `lib/inspectors.json`.)
4. Is a letter suffix on a joint folder (`PAR-101B`) normal? Should a painted
   number that differs from the folder name raise a warning?
5. OK to change the vision prompt so the model leaves code-checked facts
   (missing components, IW/OW) to the code and reports only what code cannot
   see? Re-run the same 16 photos to compare (~$1–2).

## Likely follow-up

Two levels of warning — **checks** that block the Autonomous gate (missing
component, unknown inspector, illegible, number mismatch) and **notes** that
do not (verbatim preservation, valid-but-unusual zone).
