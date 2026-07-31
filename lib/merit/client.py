"""Merit API client — all HTTP interactions with the Merit platform.

Handles retries, error classification, and response parsing.
Every public method returns clean Python objects or raises MeritAPIError.

Endpoints used:
    POST /searchRisers         → find riser UUID by serial number
    GET  /getNewInspection     → create blank inspection (Merit assigns ID)
    POST /saveInspection       → save filled inspection
    POST /searchSites          → list available sites/vessels
    POST /searchInspections    → list inspections for a site
    GET  /getInspection        → get full inspection detail
"""

import logging
import time
from pathlib import Path
from typing import Optional, Dict, List, Any

import requests

from .auth import MeritAuth

logger = logging.getLogger(__name__)

MAX_RETRIES = 3
RETRY_BACKOFF = 2  # seconds, doubled each retry


class MeritAPIError(Exception):
    """Raised when a Merit API call fails after retries."""
    def __init__(self, message: str, status_code: int = None,
                 endpoint: str = None):
        self.status_code = status_code
        self.endpoint = endpoint
        super().__init__(message)


class MeritClient:
    """Client for the Merit riser inspection API.

    Usage:
        auth = MeritAuth()
        auth.login(email, password)
        client = MeritClient(auth)

        riser_id = client.find_riser(site_id, serial_number="112991355-0151111")
        template = client.create_inspection(riser_id, inspection_type="standard")
        client.save_inspection(filled_payload)
    """

    def __init__(self, auth: MeritAuth):
        self.auth = auth
        self.base_url = auth.base_url

    # ------------------------------------------------------------------
    # Sites
    # ------------------------------------------------------------------

    def get_sites(self) -> List[Dict]:
        """Fetch all accounts and sites the user has access to.

        Returns list of {id, name, account, account_id}.
        """
        url = f"{self.base_url}/getAccountsWithSites"
        params = {"_": _timestamp()}

        data = self._get(url, params=params)
        if not data:
            return []

        accounts = data.get("data", {}).get("accounts", [])
        sites = []
        for account in accounts:
            for site in account.get("sites", []):
                sites.append({
                    "id": site.get("id"),
                    "name": site.get("name"),
                    "account": account.get("name", ""),
                    "account_id": account.get("id"),
                })

        logger.info("Found %d sites across %d accounts",
                     len(sites), len(accounts))
        return sites

    # ------------------------------------------------------------------
    # Risers
    # ------------------------------------------------------------------

    def search_risers(self, site_id: str, count: int = 500) -> List[Dict]:
        """Search all risers at a given site.

        Returns list of riser dicts with id, serialNumber, jointNumber, etc.
        """
        url = f"{self.base_url}/searchRisers"
        payload = {
            "data": {
                "term": "",
                "count": count,
                "page": 1,
                "sortDir": "desc",
                "sortCol": "jointnumber",
                "filters": {
                    "status": [],
                    "state": [],
                    "certBefore": None,
                    "inspectionBefore": None,
                    "siteids": [site_id],
                    "assessmentDue": False,
                    "overdue": False,
                    "valid": False,
                    "expired": False,
                    "now": int(time.time()),
                },
            }
        }

        data = self._post(url, json=payload)
        if not data:
            return []

        risers = data.get("data", {}).get("risers", [])
        logger.info("Found %d risers at site %s", len(risers), site_id)
        return risers

    def find_riser(self, site_id: str, serial_number: str) -> Optional[str]:
        """Find a riser UUID by its serial number at a given site.

        Returns the riser UUID string, or None if not found.
        """
        risers = self.search_risers(site_id)
        serial_clean = serial_number.strip()

        for riser in risers:
            if riser.get("serialNumber", "").strip() == serial_clean:
                riser_id = riser["id"]
                logger.info("Riser '%s' → %s", serial_number, riser_id)
                return riser_id

        logger.warning("Riser with serial '%s' not found at site %s",
                       serial_number, site_id)
        return None

    def build_riser_lookup(self, site_id: str) -> Dict[str, str]:
        """Build a {serial_number: riser_uuid} lookup for all risers at a site.

        Call once at project start, then use the dict for fast lookups.
        """
        risers = self.search_risers(site_id)
        lookup = {}
        for riser in risers:
            serial = riser.get("serialNumber", "").strip()
            if serial:
                lookup[serial] = riser["id"]
        logger.info("Built riser lookup: %d serials → UUIDs", len(lookup))
        return lookup

    # ------------------------------------------------------------------
    # Inspections
    # ------------------------------------------------------------------

    def create_inspection(self, riser_id: str,
                          inspection_type: str = "standard") -> Dict:
        """Create a new blank inspection for a riser.

        Merit generates the inspection UUID. Returns the full template dict
        that will be filled and sent back via save_inspection().

        Args:
            riser_id: Merit riser UUID
            inspection_type: "standard" (annual) or "major"

        Returns:
            The inspection template dict (from data.inspection).

        Raises MeritAPIError if the request fails.
        """
        url = f"{self.base_url}/getNewInspection"
        params = {
            "riserId": riser_id,
            "type": inspection_type,
            "_": _timestamp(),
        }

        data = self._get(url, params=params)
        if not data or "data" not in data:
            raise MeritAPIError(
                f"Failed to create inspection for riser {riser_id}",
                endpoint="getNewInspection",
            )

        inspection = data["data"].get("inspection")
        if not inspection:
            raise MeritAPIError(
                f"No inspection template returned for riser {riser_id}",
                endpoint="getNewInspection",
            )

        logger.info("Created inspection %s for riser %s (type=%s)",
                     inspection.get("id", "?"), riser_id, inspection_type)
        return data

    def save_inspection(self, payload: Dict) -> bool:
        """Save a filled inspection to Merit.

        Sends the payload EXACTLY as built by build_merit_payload —
        wrapped in {"data": {"inspection": {...}}}. No modifications.
        """
        inspection_id = (payload.get("data", {})
                                .get("inspection", {})
                                .get("id", "?"))

        # Save payload to disk for debugging
        import json
        debug_path = Path(f"merit_payload_{inspection_id[:8]}.json")
        try:
            debug_path.write_text(json.dumps(payload, indent=2, default=str),
                                  encoding="utf-8")
            logger.info("Payload saved to %s", debug_path)
        except Exception:
            pass

        url = f"{self.base_url}/saveInspection"
        data = self._post(url, json=payload)

        if data is None:
            raise MeritAPIError(
                f"saveInspection failed for {inspection_id}. "
                f"Debug payload: {debug_path}",
                endpoint="saveInspection",
            )

        logger.info("Saved inspection %s", inspection_id)
        return True

    def get_inspection(self, inspection_id: str) -> Optional[Dict]:
        """Fetch full inspection detail by ID."""
        url = f"{self.base_url}/getInspection"
        params = {"id": inspection_id, "_": _timestamp()}
        return self._get(url, params=params)

    def search_inspections(self, site_ids: List[str],
                           count: int = 300) -> List[Dict]:
        """Search inspections across one or more sites."""
        url = f"{self.base_url}/searchInspections"
        payload = {
            "data": {
                "term": "",
                "count": count,
                "page": 1,
                "sortDir": "desc",
                "sortCol": "date",
                "filters": {
                    "status": [],
                    "type": [],
                    "submittedAfter": None,
                    "siteids": site_ids,
                },
            }
        }

        data = self._post(url, json=payload)
        if not data:
            return []

        inspections = data.get("data", {}).get("inspections", [])
        logger.info("Found %d inspections", len(inspections))
        return inspections

    # ------------------------------------------------------------------
    # Internal HTTP helpers (retries + error handling)
    # ------------------------------------------------------------------

    def _get(self, url: str, **kwargs) -> Optional[Dict]:
        """GET with retries. Returns parsed JSON or None."""
        return self._request("GET", url, **kwargs)

    def _post(self, url: str, **kwargs) -> Optional[Dict]:
        """POST with retries. Returns parsed JSON or None."""
        return self._request("POST", url, **kwargs)

    def _request(self, method: str, url: str, **kwargs) -> Optional[Dict]:
        """Make an HTTP request with exponential backoff retries.

        Retries on:
            - Network errors (ConnectionError, Timeout)
            - Server errors (5xx)

        Does NOT retry on:
            - Client errors (4xx) — these are definitive failures
            - Auth errors (401/403) — re-login needed
        """
        if not self.auth.is_authenticated:
            raise MeritAPIError("Not authenticated — call auth.login() first")

        kwargs.setdefault("headers", self.auth.headers)
        kwargs.setdefault("cookies", self.auth.cookies)
        kwargs.setdefault("timeout", self.auth.timeout)

        last_error = None
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                resp = self.auth.session.request(method, url, **kwargs)

                # Auth failure — don't retry
                if resp.status_code in (401, 403):
                    raise MeritAPIError(
                        f"Authentication rejected (HTTP {resp.status_code}). "
                        f"Re-login required.",
                        status_code=resp.status_code,
                        endpoint=url,
                    )

                # Client error — don't retry, but capture error body
                if 400 <= resp.status_code < 500:
                    try:
                        error_body = resp.text[:500]
                    except Exception:
                        error_body = "(could not read response)"
                    logger.error(
                        "%s %s → HTTP %d: %s",
                        method, url, resp.status_code, error_body,
                    )
                    raise MeritAPIError(
                        f"HTTP {resp.status_code}: {error_body}",
                        status_code=resp.status_code,
                        endpoint=url,
                    )

                # Server error — retry
                if resp.status_code >= 500:
                    logger.warning(
                        "%s %s → HTTP %d (attempt %d/%d)",
                        method, url, resp.status_code, attempt, MAX_RETRIES,
                    )
                    last_error = f"HTTP {resp.status_code}"
                    time.sleep(RETRY_BACKOFF ** attempt)
                    continue

                # Success — parse JSON
                try:
                    return resp.json()
                except ValueError:
                    # Some endpoints return empty 200
                    return {"success": True}

            except requests.exceptions.Timeout:
                logger.warning("Timeout on %s %s (attempt %d/%d)",
                               method, url, attempt, MAX_RETRIES)
                last_error = "timeout"

            except requests.exceptions.ConnectionError as e:
                logger.warning("Connection error on %s %s: %s (attempt %d/%d)",
                               method, url, e, attempt, MAX_RETRIES)
                last_error = str(e)

            except requests.exceptions.RequestException as e:
                logger.error("Request error on %s %s: %s", method, url, e)
                return None

            if attempt < MAX_RETRIES:
                time.sleep(RETRY_BACKOFF ** attempt)

        logger.error("Failed after %d attempts: %s %s (%s)",
                     MAX_RETRIES, method, url, last_error)
        return None


def _timestamp() -> int:
    """Millisecond timestamp for cache-busting Merit requests."""
    return int(time.time() * 1000)