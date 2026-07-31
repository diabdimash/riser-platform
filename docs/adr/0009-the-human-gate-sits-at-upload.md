# The human gate sits at upload

The system extracts findings and generates sheets without being asked. An
operator's approval is required only before uploading to Merit.

## Why here

The three steps differ in how reversible they are, and that is what decides
where a person is genuinely needed. Extraction can be re-run at the cost of
a little API spend. Generation overwrites its own output and can be redone.
Upload creates a record in a client-visible external system and cannot be
quietly undone.

Gating the reversible steps buys nothing and costs the system its main
advantage: work that could have been finished overnight instead waits for
someone to start it. Gating the irreversible step is where review actually
protects anything.

## Consequences

Operators arrive to find draft sheets already prepared rather than photos
waiting to be processed. Review therefore means checking work, not
initiating it, and the interface should be built around approving or
correcting a prepared result.

Because generation runs unattended, sheets exist for joints nobody has
looked at. A generated sheet is not evidence that anyone accepted it, and
nothing downstream may treat it as such — only an upload, or an explicit
approval, means a person agreed with it.

The gate can be lifted per project (**Autonomous** mode), in which case
clean joints upload unattended and only joints carrying warnings are queued
for an operator. That is a per-project decision made on evidence — having
run in **Assisted** mode and observed how often review actually changes
anything — and not a default.
