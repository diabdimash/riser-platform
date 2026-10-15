# Roles are per project

Each project membership carries one role — **viewer**, **editor**, **reviewer**
or **admin** (project admin) — and each includes the ones before it. Separately,
a few people are **system admins**: they create projects and appoint project
admins. Roles are checked in the service layer, where membership already was.

## Why per project

One person can review on one rig and only edit on another. A company-wide role
would force the higher of the two everywhere, which is exactly the access the
lower one was meant to withhold.

## Why "editor", not "operator"

CONTEXT.md defines an **Operator** as anyone using the system, as against the
**Inspector** who marked the steel. A role of the same name would make "a
viewer is an operator who cannot edit" read as a contradiction. The role that
corrects findings is the **Editor**.

## How it is enforced

`require_role(repo, project, operator, minimum)` replaces `require_member`.
Every operator-facing function names its minimum as a literal — there is no
default to forget — and structural tests check that each does, and that
nothing that writes asks only for viewer. A member without the role gets 403
(they can already see the project); a stranger still gets 404 (ADR-0006).

A reviewer may approve a joint they corrected themselves. No four-eyes rule is
enforced; the audit trail records who corrected and who approved, and the
team's practice decides.

A membership must name its role. Existing memberships became admin when roles
were introduced, which is what they effectively were.

## Consequences

The unattended pass is unaffected: it acts as the system, not as a member.
System admins are a table of their own, unreadable from a browser, because
the right is not about any one project.
