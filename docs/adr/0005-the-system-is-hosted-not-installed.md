# The system is hosted, not installed

The next generation of this system runs as a hosted service that operators
reach through a browser. Nothing is installed on an operator's machine.

## Considered options

A locally installed application — what the current system is — was the
starting assumption, and a middle option was considered where a thin local
client talked to a small always-on worker. Both were rejected for the same
reason: a locally installed application must carry, on every user's
machine, the two things that most need protecting.

The first is the inspection expertise itself. The vision prompts and the
notation and routing rules are the product; they are not incidental code.
Python is not compiled, so shipping the application ships them.

The second is more serious. Calling the vision model requires an API key,
and uploading requires Merit credentials. An installed application needs
both present on each machine, where they can be copied, used, and billed
to us, and where they outlive the person's employment. Compiling the
application to a binary would obscure the first problem while leaving the
second untouched — the binary still has to hold the key in order to work.

Hosting is the only arrangement in which the credentials and the expertise
never leave infrastructure we control.

## Consequences

Operators need connectivity; there is no offline mode. The service becomes
infrastructure, so its availability is now the availability of the whole
system, and it needs the monitoring and backup that implies.

Because the service has no Google Drive File Stream mount, it must reach
Drive through the API — see ADR-0007, which is a consequence of this
decision as much as a decision in its own right.
