"""Verifies Supabase-issued JWTs: the production :class:`Authenticator`."""

from __future__ import annotations

import os

from ..access import InvalidToken, Operator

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
