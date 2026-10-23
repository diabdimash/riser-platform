# A side's sheet is built when the side is done

Supersedes the rule "sheets need all four photo types" in ADR-0016.

A joint is inspected one side at a time, and the second side often days after
the first. Building no sheet until all four photo types were read left a done
side waiting for the other, and flagged the joint as needing attention, when
nothing was wrong with it.

## What is decided

Each sheet is built from exactly the photos it is filled from
(`SHEET_INPUTS` in `inspection/joint.py`, as `lib.joint.process_joint` fills
them):

- the BOX sheet from BOX and RH BOX, the box side;
- the PIN sheet from PIN and RH PIN, the pin side;
- the MAIN_TUBE sheet from RH BOX and RH PIN, one photo of each side.

A sheet is built once all of its photos are read, and only those photos go
into it. Half a side is never built: a sheet missing a photo would write "not
inspected" for every component that photo shows, a finding rather than a
blank. A photo type read twice holds the sheets it feeds until a person
chooses which photo counts.

A sheet goes out of date only when its own photos' findings change, so the box
side's sheet is not rebuilt when the pin side arrives.

Approval, by a person or by the system in an Autonomous project, still needs
every sheet, current, with no choice of photo pending (ADR-0009): the joint is
approved and uploaded whole.

## What it costs

A joint now has a stage between read and sheets ready: one side done. It is
not flagged. Half a side, or a photo whose type was not found, still is.
