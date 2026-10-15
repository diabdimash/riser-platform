"""Signing in to the pages: Supabase does the proving, this server the keeping.

The sign-in is completed on the server (ADR-0015). Google sends the browser
back here with a one-time code; the server exchanges it with Supabase for a
session and keeps the session in two httpOnly cookies. Page JavaScript never
sees a token, so nothing a script can do — including one injected into a page
— can read or send it anywhere.

    rp_access   the access token; short-lived, checked on every request
    rp_refresh  exchanged for a new access token when that one expires

The exchange uses PKCE: the server makes a secret, sends Supabase only its
hash, and proves knowledge of the secret when exchanging the code. A code
intercepted on its way back is useless without it. The secret waits in a
third cookie that lives for ten minutes and only on the /auth path.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlencode

ACCESS_COOKIE = "rp_access"
REFRESH_COOKIE = "rp_refresh"
VERIFIER_COOKIE = "rp_pkce"

# How long a signed-in browser stays signed in without activity. Each refresh
# renews it; a week of nobody touching it and the next visit asks again.
SESSION_DAYS = 7


class SignInFailed(Exception):
    """Supabase refused the code, the password or the refresh token."""


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    expires_in: int


def new_verifier() -> str:
    return secrets.token_urlsafe(48)


def challenge_for(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class SupabaseSessions:
    """The real exchange, over Supabase Auth's HTTP API."""

    def __init__(self, project_url: str, publishable_key: str):
        self._url = project_url.rstrip("/")
        self._key = publishable_key

    @classmethod
    def from_env(cls) -> "SupabaseSessions":
        url = os.environ.get("SUPABASE_URL")
        key = os.environ.get("SUPABASE_PUBLISHABLE_KEY")
        if not url or not key:
            raise RuntimeError("SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY must be set.")
        return cls(url, key)

    def authorize_url(self, provider: str, redirect_to: str, challenge: str) -> str:
        query = urlencode({"provider": provider, "redirect_to": redirect_to,
                           "code_challenge": challenge,
                           "code_challenge_method": "s256"})
        return f"{self._url}/auth/v1/authorize?{query}"

    def _token(self, grant_type: str, body: dict) -> Tokens:
        import requests

        try:
            r = requests.post(f"{self._url}/auth/v1/token?grant_type={grant_type}",
                              headers={"apikey": self._key}, json=body, timeout=20)
        except requests.RequestException as e:
            raise SignInFailed(f"Supabase could not be reached: {e}") from e
        if r.status_code != 200:
            raise SignInFailed(r.json().get("error_description")
                               or r.json().get("msg") or f"HTTP {r.status_code}")
        data = r.json()
        return Tokens(data["access_token"], data["refresh_token"],
                      int(data.get("expires_in") or 3600))

    def exchange_code(self, code: str, verifier: str) -> Tokens:
        return self._token("pkce", {"auth_code": code, "code_verifier": verifier})

    def refresh(self, refresh_token: str) -> Tokens:
        return self._token("refresh_token", {"refresh_token": refresh_token})

    def password(self, email: str, password: str) -> Tokens:
        return self._token("password", {"email": email, "password": password})

    def sign_out(self, access_token: str) -> None:
        """Revoke the session's refresh tokens at Supabase. Best effort."""
        import requests

        try:
            requests.post(f"{self._url}/auth/v1/logout",
                          headers={"apikey": self._key,
                                   "Authorization": f"Bearer {access_token}"},
                          timeout=10)
        except requests.RequestException:
            pass


class FakeSessions:
    """Hands out tokens the FakeAuthenticator accepts. Used by the tests.

    An access token is just an operator id, as with FakeAuthenticator; the
    refresh token is ``refresh:<operator id>``.
    """

    def __init__(self, passwords: Optional[dict] = None):
        self.passwords = dict(passwords or {})     # email -> (password, operator)
        self.codes: dict = {}                      # code -> (verifier, operator)
        self.signed_out: list = []

    def authorize_url(self, provider, redirect_to, challenge):
        return ("https://supabase.invalid/auth/v1/authorize?"
                + urlencode({"provider": provider, "redirect_to": redirect_to,
                             "code_challenge": challenge}))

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
