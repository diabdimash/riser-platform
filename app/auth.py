"""Who is asking.

Operators sign in with Google through Supabase Auth and arrive here carrying a
JWT. This module turns that token into an :class:`Operator`, or refuses it.

Authentication is Google's problem — we never see a password and never store
one. Authorisation is ours: which projects a given person may touch is a fact
in our database, not a claim in their token (ADR-0006).

A WARNING THAT MATTERS MORE THAN THE REST OF THIS FILE
------------------------------------------------------
The schema's row-level security follows project membership, and it is real —
but the backend connects as the **service role**, which bypasses RLS entirely.
It has to: unattended work runs as nobody and must reach every project.

So RLS protects the browser, and protects nothing here. Every endpoint that
touches project data must check membership itself, through
``require_member``. Forgetting it does not fail a test or raise an error; it
silently serves one customer's inspection records to another. The check is
cheap and the failure is not.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional, Protocol


@dataclass(frozen=True)
class Operator:
    """A signed-in person. ``id`` is the Supabase auth user id."""
    id: str
    email: Optional[str] = None
    name: Optional[str] = None

    @property
    def display_name(self) -> str:
        return self.name or self.email or self.id


class InvalidToken(Exception):
    """The token was missing, malformed, expired, or not ours."""


class Authenticator(Protocol):
    def authenticate(self, token: str) -> Operator:
        """Return the operator the token identifies, or raise InvalidToken."""
        ...


class SupabaseAuthenticator:
    """Verifies a Supabase-issued JWT.

    Supabase signs project tokens with a shared secret, so verification is
    local: no round trip, and no dependency on Supabase being reachable to
    answer a request.

    UNVERIFIED against a real token. The claim names follow Supabase's
    documented shape (``sub``, ``email``, ``user_metadata``); the audience is
    ``authenticated`` for a signed-in user.
    """

    def __init__(self, secret: str, audience: str = "authenticated"):
        self._secret = secret
        self._audience = audience

    @classmethod
    def from_env(cls) -> "SupabaseAuthenticator":
        secret = os.environ.get("SUPABASE_JWT_SECRET")
        if not secret:
            raise RuntimeError("SUPABASE_JWT_SECRET is not set.")
        return cls(secret)

    def authenticate(self, token: str) -> Operator:
        import jwt          # PyJWT

        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=["HS256"],
                audience=self._audience,
            )
        except Exception as e:
            # Deliberately opaque to the caller: distinguishing "expired" from
            # "forged" for an unauthenticated party tells them which one to
            # work on.
            raise InvalidToken(str(e)) from e

        subject = claims.get("sub")
        if not subject:
            raise InvalidToken("token carries no subject")

        metadata = claims.get("user_metadata") or {}
        return Operator(
            id=subject,
            email=claims.get("email"),
            name=metadata.get("full_name") or metadata.get("name"),
        )


class FakeAuthenticator:
    """Maps bare strings to operators. Used by the tests.

    A token is just an operator id, so a test can act as somebody by sending
    their id. It refuses the empty string so that "no token" still fails.
    """

    def __init__(self, known: Optional[dict] = None):
        self.known = known or {}

    def authenticate(self, token: str) -> Operator:
        if not token:
            raise InvalidToken("no token")
        if token in self.known:
            return self.known[token]
        return Operator(id=token, email=f"{token}@example.com", name=token)
