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
from typing import Protocol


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


# Tolerance for clock difference between Supabase and this server. Also
# extends expiry by as much, which is negligible against an hour-long token.
CLOCK_SKEW_SECONDS = 60


class SupabaseAuthenticator:
    """Verifies a Supabase-issued JWT, locally.

    Supabase projects created since late 2025 sign tokens with an asymmetric
    key (ES256 or RS256) and publish the public half at a JWKS endpoint;
    older projects signed with a shared secret (HS256). Both are accepted
    here, chosen by the token's own header — but each algorithm is only ever
    checked against its own kind of key. Letting the header pick freely is
    the classic JWT mistake: a token claiming HS256 and "signed" with the
    public key would pass.

    The public keys are fetched once and cached, so a request does not wait
    on Supabase. Issuer and audience are both checked: a token from some
    other Supabase project is validly signed, just not by us.
    """

    def __init__(
        self,
        project_url: str,
        legacy_secret: str | None = None,
        audience: str = "authenticated",
        jwks_client=None,
    ):
        self._project_url = project_url.rstrip("/")
        self._issuer = f"{self._project_url}/auth/v1"
        self._legacy_secret = legacy_secret
        self._audience = audience
        self._jwks_client = jwks_client

    @classmethod
    def from_env(cls) -> SupabaseAuthenticator:
        """The process-wide instance, so the key cache outlives a request."""
        global _SHARED
        if _SHARED is None:
            url = os.environ.get("SUPABASE_URL")
            if not url:
                raise RuntimeError("SUPABASE_URL is not set.")
            _SHARED = cls(url, legacy_secret=os.environ.get("SUPABASE_JWT_SECRET"))
        return _SHARED

    def _jwks(self):
        if self._jwks_client is None:
            import jwt

            self._jwks_client = jwt.PyJWKClient(
                f"{self._issuer}/.well-known/jwks.json",
                cache_keys=True,
                lifespan=600,
            )
        return self._jwks_client

    def authenticate(self, token: str) -> Operator:
        import jwt  # PyJWT

        try:
            algorithm = jwt.get_unverified_header(token).get("alg")
            if algorithm in ("ES256", "RS256"):
                key = self._jwks().get_signing_key_from_jwt(token).key
            elif algorithm == "HS256" and self._legacy_secret:
                key = self._legacy_secret
            else:
                raise InvalidToken(f"unacceptable algorithm {algorithm!r}")
            claims = jwt.decode(
                token,
                key,
                algorithms=[algorithm],
                audience=self._audience,
                issuer=self._issuer,
                # Supabase's clock and ours are never in exact step, and
                # PyJWT refuses a token issued even a second "in the future".
                # Without slack, sign-in fails at random for whoever's token
                # was minted on the fast side of the gap.
                leeway=CLOCK_SKEW_SECONDS,
            )
        except InvalidToken:
            raise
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


_SHARED: SupabaseAuthenticator | None = None


class FakeAuthenticator:
    """Maps bare strings to operators. Used by the tests.

    A token is just an operator id, so a test can act as somebody by sending
    their id. It refuses the empty string so that "no token" still fails.
    """

    def __init__(self, known: dict | None = None):
        self.known = known or {}

    def authenticate(self, token: str) -> Operator:
        if not token:
            raise InvalidToken("no token")
        if token in self.known:
            return self.known[token]
        return Operator(id=token, email=f"{token}@example.com", name=token)
