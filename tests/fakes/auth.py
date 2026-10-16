"""Stand-ins for sign-in. A token is just an operator id."""

from __future__ import annotations

from urllib.parse import urlencode

from app.access import InvalidToken, Operator
from app.web.session import SignInFailed, Tokens, challenge_for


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


class FakeSessions:
    """Hands out tokens the FakeAuthenticator accepts. Used by the tests.

    An access token is just an operator id, as with FakeAuthenticator; the
    refresh token is ``refresh:<operator id>``.
    """

    def __init__(self, passwords: dict | None = None):
        self.passwords = dict(passwords or {})  # email -> (password, operator)
        self.codes: dict = {}  # code -> (verifier, operator)
        self.signed_out: list = []

    def authorize_url(self, provider, redirect_to, challenge):
        return "https://supabase.invalid/auth/v1/authorize?" + urlencode(
            {"provider": provider, "redirect_to": redirect_to, "code_challenge": challenge}
        )

    def exchange_code(self, code, verifier):
        expected = self.codes.get(code)
        if expected is None or challenge_for(verifier) != expected[0]:
            raise SignInFailed("invalid code or verifier")
        return Tokens(expected[1], f"refresh:{expected[1]}", 3600)

    def refresh(self, refresh_token):
        if not refresh_token.startswith("refresh:"):
            raise SignInFailed("invalid refresh token")
        operator = refresh_token.split(":", 1)[1]
        return Tokens(operator, f"refresh:{operator}", 3600)

    def password(self, email, password):
        found = self.passwords.get(email)
        if found is None or found[0] != password:
            raise SignInFailed("Invalid login credentials")
        return Tokens(found[1], f"refresh:{found[1]}", 3600)

    def sign_out(self, access_token):
        self.signed_out.append(access_token)
