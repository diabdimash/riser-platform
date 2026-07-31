# Partial success when generating a joint's sheets

Generating a joint's sheets never aborts because one sheet failed. Each
sheet is attempted independently and the outcome reports both what was
written and what failed, so an inspector with one broken template still
receives their other sheets.

## Considered options

A fail-fast mode was considered and deliberately not added, as a flag or
otherwise. Partial success is the more powerful primitive: because the
failures are returned rather than swallowed, a caller that wants
fail-fast writes two lines on top of it. The reverse does not hold — a
caller cannot recover partial results from an implementation that stopped
at the first failure, because the remaining sheets were never attempted.

A flag would also have had exactly one caller, always passing the same
value, while widening the interface and creating a second code path that
nothing exercises.

## Consequences

Failures are data, not exceptions, so callers must actually look at them;
an empty result with a populated error list is a normal outcome, not an
anomaly. The likely second caller — a batch run over many joints — wants
this behaviour even more strongly, since one bad template should not
abandon the rest of the run.
