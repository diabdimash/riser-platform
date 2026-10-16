"""Stand-ins for every port, so the tests need no network, database or key."""

from .auth import FakeAuthenticator, FakeSessions
from .drive import FakeDrive
from .merit import FakeMerit
from .repository import InMemoryRepository
from .vision import FakeVisionExtractor

__all__ = [
    "FakeAuthenticator",
    "FakeDrive",
    "FakeMerit",
    "FakeSessions",
    "FakeVisionExtractor",
    "InMemoryRepository",
]
