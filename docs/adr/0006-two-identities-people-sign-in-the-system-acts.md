# Two identities: people sign in, the system acts

Operators authenticate with Google sign-in. Unattended work runs under a
separate service account. The audit trail records which of the two acted.

## Considered options

Using only the service account would mean every change is attributed to
"the system", which defeats the audit requirement — we specifically need to
answer who changed a finding.

Using only per-operator credentials would mean the system can act solely
while someone is signed in, and the whole point of the autonomy work is
that joints get processed overnight with nobody present. Storing operators'
refresh tokens to fake this was rejected: the tokens expire and get
revoked, so the automation would fail intermittently and for reasons
invisible to the person whose token lapsed.

The two identities answer different questions, so they are kept separate
rather than one being made to serve both.

Google sign-in was chosen over a password system of our own because the
inspection files already live in Google Drive, so operators have Google
accounts already. It also means we never store a password.

## Consequences

An audit entry attributes an action either to a named operator or to the
system, and that distinction is meaningful: "the system generated these
sheets" and "Di approved them" are different facts and are recorded
differently.

The service account must be granted access to each project's Drive folder.
A project whose folder was never shared with it is invisible to automation
while still being visible to an operator who has their own access — a
confusing state that the system should detect and report rather than
silently skipping the project.
