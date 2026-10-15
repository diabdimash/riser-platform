# Testing may act in Drive as a person's Google account

Production acts in Drive as a service account (ADR-0006). Where none is
available yet, a test deployment may instead act as a person's Google
account, approved once in a browser (`python -m app.admin google-login`).
Exactly one of the two is configured; both is refused.

## Why this works at all

Since 2024 a service account has no storage of its own and cannot create
files in anyone's My Drive. A person's account can — and on a shared drive,
which is where projects always live, files belong to the drive whoever
creates them. So for the shared-drive layout the two identities produce the
same files in the same place. Only the name in Drive's activity log differs.

## Why only for testing

The system would act as that person: Drive shows them as the author of
unattended work, and it stops when they leave, change their password or
revoke the approval. The saved token can read the whole of their Drive, not
only the project folders. These are the reasons ADR-0006 gives the system an
identity of its own, and they do not stop applying because a deployment is
convenient.

The token is a credential and is refused anywhere inside the repository.

## Consequences

The Drive adapter chooses its credentials from the environment and is
otherwise unchanged; nothing above it knows which identity is in use.
Moving a test deployment to a service account is a configuration change.
While Google lists the OAuth app as "Testing", an approval lapses after seven
days and `google-login` is run again.
