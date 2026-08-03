# Generated sheets are kept, not regenerated

The bytes of a generated spreadsheet are retained. A sheet is never rebuilt
from its findings in order to serve or verify it.

## Why

Generating a sheet twice from identical findings produces different bytes —
measured, not assumed: two runs a second apart hash differently. The xlsx
format records creation timestamps inside the archive, so the output is not
reproducible even when every input is the same.

This matters because ADR-0008 requires that we can say exactly which
spreadsheet was uploaded to Merit. That claim rests on a content hash, and a
hash is only evidence while the bytes it describes still exist. If the file
were discarded and rebuilt on demand, the rebuilt copy would fail to match its
own recorded hash, and the audit trail would appear to show tampering where
none happened.

## Considered options

Regenerating on demand is the obvious approach and would avoid storing
anything — findings are already retained, and the pipeline is deterministic in
every respect except this one. It was rejected once the non-determinism was
measured.

Normalising the output — stripping timestamps to make generation reproducible —
would restore the option, but it means post-processing the archive on every
write to defeat a property of the format, and a future library change could
reintroduce variance silently. The failure mode is an audit trail that quietly
stops matching.

## Consequences

A generated sheet must have somewhere durable to live before it can be treated
as a record. In this design that is Drive, alongside the photos. Until Drive is
wired up, generation returns its output to the caller and the system does not
pretend the file can be fetched again later.

The reverse also holds and is worth stating: a sheet found in Drive whose bytes
no longer hash to what the upload recorded has been edited since it was sent.
That is a genuine and useful signal, and it only works because the stored
artifact is the same artifact.
