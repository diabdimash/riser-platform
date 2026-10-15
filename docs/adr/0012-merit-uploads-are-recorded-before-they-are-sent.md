# Merit uploads are recorded before they are sent

An upload to Merit is written to the database as *pending* before Merit is
touched, and moved to *saved*, *failed* or *abandoned* as it proceeds. What is
sent is read back from the approved sheet files, whose bytes must still match
their recorded hashes. The system uploads under one Merit account of its own.

## Why record first

Merit's API creates a blank inspection and then fills it, in two calls, and
neither can be undone from here. Every way of ordering "write to Merit" and
"write our record" leaves a window. Recording first makes the window harmless:
a crash at any point leaves a row saying an attempt was under way, and naming
the inspection if Merit had assigned one. Recording last leaves an inspection
in Merit that this system has no memory of — and a retry then makes a second.

A pending attempt whose outcome was never learned blocks further uploads of
that joint until an operator checks Merit and overrides it. Guessing in either
direction is wrong: assume it failed and risk a duplicate, assume it succeeded
and risk a joint that never arrived.

The unattended pass never retries. A failed save may have left a blank
inspection behind, and retrying hourly would leave one more each time.
Failures wait for a person, who can see in the joint's history what is in
Merit and why.

## Why read back the approved files

The operator approved specific files, by content hash — not "whatever is
current", because the unattended pass may regenerate a joint while someone is
reviewing it. Reading the upload from those files, and refusing any whose
bytes no longer match, keeps "exactly which spreadsheet went to Merit"
answerable (ADR-0008, ADR-0011). A sheet edited by hand in Drive is refused;
the correction belongs in the findings, where it is versioned and attributed.

## Why one system account

Autonomous projects upload with nobody signed in (ADR-0009), so the system
needs its own Merit account regardless. Merit therefore shows that account as
the uploader. Which operator approved the upload, and whether anyone did, is
recorded here in the audit trail.

Per-operator Merit accounts remain possible later, layered on top for
operator-initiated uploads. They would mean storing each operator's Merit
credentials, which this system otherwise never holds.

## Consequences

Every attempt, including failures, is a row in `merit_upload` with the sheets
it named, the payload it sent and any error, and is visible in the joint's
history and the review queue. An operator can force a re-upload — of a joint
already in Merit, or past an unresolved attempt — and that override is itself
recorded.
