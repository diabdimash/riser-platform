# State lives in the database, files live in Drive

The database is the source of truth for *state* — what has been extracted,
reviewed, generated and uploaded, who did it and when. Drive remains the
store for *files* — the photos that come in and the spreadsheets that go
out.

## Considered options

The current system deliberately has no database: status is inferred from
which files exist on disk. That was a reasonable choice for a single-user
tool, and it has a real virtue — nothing can disagree with reality, because
reality is all there is.

It was rejected for the hosted system for three reasons. Inferring state
costs a filesystem walk per joint, which is the performance problem in
ADR-0007. It cannot express state that has no natural file, and the audit
trail, claims, and per-project autonomy settings are all exactly that.
And it cannot answer questions across projects — "what is waiting for
review anywhere?" — without walking everything.

Keeping a local per-user index while leaving files authoritative was
considered while the system was still assumed to be installed locally. Once
it became hosted (ADR-0005) the objection to a database disappeared: the
objection was that state in one person's local database is not shareable or
handoverable, and a hosted database is neither of those things.

## Consequences

The database can now disagree with Drive — a file deleted or added outside
the system leaves the two out of step. This is accepted, and handled by
treating Drive as authoritative for **file existence** specifically: a
reconcile pass compares what Drive reports against what the database
believes and corrects the database. Rebuilding derived state from Drive
must therefore always be possible.

The audit trail is the exception and does not follow that rule. It is not
derivable from Drive and cannot be rebuilt, so it needs real backups; losing
it means losing the answer to how a record came to be.
