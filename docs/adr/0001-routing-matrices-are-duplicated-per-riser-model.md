# Routing matrices are duplicated per riser model

Each riser model carries its own complete set of clause-routing matrices,
kept as a separate file even where the content is currently identical to
another model's. This is deliberate: a routing rule is a per-model
statement about that model's sheet, and sharing the tables would mean a
change made for one model silently altering another's output.

## Considered options

Deduplicating the shared rows into a base table with per-model overrides
would remove a few hundred lines of apparent copy-paste. It was rejected
because the failure it enables is severe and quiet: an edit intended for
HMF would change FT-H sheets without anyone touching an FT-H file, and
nothing in the diff would say so. Inspection sheets are the record of
record for a joint's condition; a silent cross-model change corrupts data
nobody is looking at.

The duplication is therefore load-bearing, not laziness. The cost — a
shared rule change must be applied in each model's file — is accepted, and
is the point.

## Consequences

Anyone reading `lib/sheet_configs/routing/` will see near-identical files
and be tempted to DRY them. That temptation is expected: an architecture
review of this codebase raised exactly that proposal before this ADR
existed. Adding a model means adding a full matrix set, not extending a
shared one.

This constrains only the *data*. The lookup interface is unified —
`lib.riser_model.RiserModel` is the single front door for routing — which
is where the duplication genuinely was harmful and has been removed.
