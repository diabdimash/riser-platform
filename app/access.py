"""Who is asking, and what they may do here.

Operators sign in with Google through Supabase Auth and arrive carrying a
JWT, which an :class:`Authenticator` turns into an :class:`Operator`.
That says who, never what they may do: roles are per project and live in
our database (ADR-0006, ADR-0014).

The backend connects as the service role, which bypasses row-level
security, so every operator-facing path checks the role itself through
:func:`require_role`. Forgetting it fails silently: the request succeeds
and returns another project's records.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .repository import Repository


@dataclass(frozen=True)
class Operator:
    """A signed-in person. ``id`` is the Supabase auth user id."""

    id: str
    email: str | None = None
    name: str | None = None

    @property
    def display_name(self) -> str:
        return self.name or self.email or self.id


class InvalidToken(Exception):
    """The token was missing, malformed, expired, or not ours."""


class Authenticator(Protocol):
    def authenticate(self, token: str) -> Operator:
        """Return the operator the token identifies, or raise InvalidToken."""
        ...


class ProjectNotFound(Exception):
    """Raised when a project id doesn't resolve. Distinct from a project that
    exists but has nothing in it."""


class AccessDenied(Exception):
    """Base for the two refusals below, so a caller can catch both."""


class NotAMember(AccessDenied):
    """This operator has no business seeing this project.

    Shown to them as "no such project": confirming the project exists is
    itself information they have no claim to.
    """


class NotPermitted(AccessDenied):
    """A member, but their role does not allow this.

    Shown as a refusal, not as "no such project" — they can already see it.
    """


# Each role includes the ones before it (ADR-0014).
ROLES = ("viewer", "editor", "reviewer", "admin")


def role_allows(role: str | None, minimum: str) -> bool:
    return role in ROLES and ROLES.index(role) >= ROLES.index(minimum)


def require_role(repo: Repository, project_id: str, operator_id: str, minimum: str) -> str:
    """Guard every operator-facing path. Returns the operator's role.

    The backend connects as the service role, so row-level security does not
    apply to it. This is the check that actually separates one customer's
    inspection records from another's, and omitting it fails silently — the
    request succeeds and returns data that should not have left the project
    (see the module docstring). Every caller names the least role the action needs;
    there is no default to forget.
    """
    return checked_access(repo, project_id, operator_id, minimum)[1]


def checked_access(repo, project_id, operator_id, minimum):
    """``(project, role)`` after the same checks, in one read."""
    if minimum not in ROLES:
        raise ValueError(f"Unknown role {minimum!r}")
    access = repo.project_access(project_id, operator_id)
    if access is None:
        raise ProjectNotFound(project_id)
    project, role = access
    if role is None:
        raise NotAMember(f"{operator_id} is not a member of {project_id}")
    if not role_allows(role, minimum):
        raise NotPermitted(f"This needs the {minimum} role; you are {role}.")
    return project, role
