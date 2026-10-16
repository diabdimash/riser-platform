"""Merit authentication — login, session cookies, credential storage.

Handles the full auth lifecycle:
    auth = MeritAuth(base_url="https://merit.mertonriser.com")
    auth.login("user@example.com", "password")
    # ... use auth.session / auth.headers / auth.cookies for API calls
    auth.logout()

Credentials can be saved/loaded for headless operation.
"""

import json
import logging
from pathlib import Path
from typing import Dict, Optional

import requests

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://merit.mertonriser.com"
DEFAULT_TIMEOUT = 30
MAX_RETRIES = 3


class MeritAuthError(Exception):
    """Raised when authentication fails."""


class MeritAuth:
    """Manages authentication and session state for the Merit API."""

    def __init__(self, base_url: str = DEFAULT_BASE_URL, timeout: int = DEFAULT_TIMEOUT):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.cookies: Dict[str, str] = {}
        self._authenticated = False
        self._email: Optional[str] = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def is_authenticated(self) -> bool:
        return self._authenticated

    @property
    def email(self) -> Optional[str]:
        return self._email

    @property
    def headers(self) -> Dict[str, str]:
        """Standard headers for Merit API requests."""
        return {
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain, */*",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
            "X-Requested-With": "XMLHttpRequest",
        }

    def login(self, email: str, password: str) -> bool:
        """Authenticate with Merit. Returns True on success.

        Raises MeritAuthError on definitive failure (bad credentials).
        Returns False on transient failure (network issues).
        """
        logger.info("Logging in to Merit as %s", email)

        # Establish session cookie by hitting the login page
        try:
            self.session.get(
                f"{self.base_url}/login.html",
                timeout=self.timeout,
            )
        except requests.RequestException as e:
            logger.warning("Could not load login page: %s", e)

        payload = {
            "email": email,
            "password": password,
            "latestTermsAndConditionVersion": 1,
        }

        try:
            resp = self.session.post(
                f"{self.base_url}/login",
                json=payload,
                headers={**self.headers, "Referer": f"{self.base_url}/login.html"},
                timeout=self.timeout,
            )
        except requests.RequestException as e:
            logger.error("Login request failed: %s", e)
            return False

        if resp.status_code != 200:
            logger.error("Login returned HTTP %d", resp.status_code)
            return False

        # Interpret response
        try:
            data = resp.json()
            if data.get("error"):
                raise MeritAuthError(f"Merit rejected login: {data['error']}")
        except (ValueError, KeyError):
            pass  # non-JSON 200 is acceptable (redirect after login)

        self.cookies = dict(self.session.cookies)
        self._authenticated = True
        self._email = email
        logger.info("Login successful")
        return True

    def logout(self):
        """Clear session state."""
        self.session.close()
        self.session = requests.Session()
        self.cookies = {}
        self._authenticated = False
        self._email = None
        logger.info("Logged out")

    # ------------------------------------------------------------------
    # Credential persistence (for headless / scheduled operation)
    # ------------------------------------------------------------------

    def save_credentials(self, path: Path):
        """Save current credentials to a JSON file."""
        if not self._email:
            raise MeritAuthError("No credentials to save — not logged in")
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "email": self._email,
                    "base_url": self.base_url,
                },
                indent=2,
            )
        )
        logger.info("Credentials reference saved to %s", path)

    @classmethod
    def from_credentials(cls, path: Path, password: str) -> "MeritAuth":
        """Load credentials from file and login.

        The file stores email + base_url. Password is provided separately
        (never stored on disk in production).
        """
        path = Path(path)
        if not path.exists():
            raise MeritAuthError(f"Credentials file not found: {path}")

        data = json.loads(path.read_text())
        auth = cls(base_url=data.get("base_url", DEFAULT_BASE_URL))
        if not auth.login(data["email"], password):
            raise MeritAuthError("Login failed with saved credentials")
        return auth
