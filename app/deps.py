"""What every request depends on, shared by the API and the pages.

Each is a seam: production builds the real adapter here, from the
environment, and the tests replace it through FastAPI's override mechanism.
Keeping them in one module is what lets the pages and the API use the same
repository, the same Drive and the same authenticator — and lets one
override in a test reach both.
"""

from __future__ import annotations

import os

from fastapi import Depends, Header, HTTPException

from lib.vision import ApiVisionExtractor

from .access import InvalidToken, Operator
from .repository import Repository


def get_repository() -> Repository:
    """Overridden in tests; in production this yields the Postgres adapter."""
    from .adapters.postgres import PostgresRepository

    return PostgresRepository.from_env()


def get_extractor():
    """The vision-model seam. Overridden in tests with a fake.

    The API key is read here, at the edge, and never travels further than the
    adapter — which is the whole reason the system is hosted (ADR-0005).
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise HTTPException(503, "Vision model is not configured.")
    return ApiVisionExtractor(api_key)


def get_drive():
    """The Drive seam. Overridden in tests with an in-memory Drive."""
    from .adapters.google_drive import GoogleDrive

    return GoogleDrive.from_env()


def get_authenticator():
    """The identity seam. Overridden in tests with a fake."""
    from .adapters.supabase_auth import SupabaseAuthenticator

    return SupabaseAuthenticator.from_env()


def current_operator(
    authorization: str = Header(default=""),
    authenticator=Depends(get_authenticator),
) -> Operator:
    """The signed-in person, from the bearer token.

    Establishes *who* — never *what they may do*. Membership is checked per
    project by the core (``access.require_role``), because the backend bypasses row-level
    security and a valid token says nothing about which projects its holder
    may see (ADR-0006).
    """
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Bearer token required.")
    try:
        return authenticator.authenticate(token)
    except InvalidToken:
        raise HTTPException(401, "Invalid or expired token.") from None


def get_merit():
    """The Merit seam, or None where Merit is not configured. A fake in tests.

    The system's own Merit account, read from the environment here and held
    nowhere else — operators never see or supply it. Unset everywhere but
    production: Merit has no sandbox, so anything else would write to the
    real thing.
    """
    from .adapters.merit import LiveMerit
    from .merit import MeritUnavailable

    try:
        return LiveMerit.from_env()
    except MeritUnavailable:
        return None
