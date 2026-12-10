"""A polite HTTP client for the Wikimedia APIs.

- Identifies itself with a User-Agent (Wikimedia's API etiquette).
- Sends one request at a time, at most WIKI_REQUESTS_PER_MINUTE per minute.
  Wikimedia's 2026 limits: 10/min for clients with no contact info in the
  User-Agent, 200/min when the User-Agent includes a contact URL or email.
- Retries temporary failures (429, 5xx, timeouts, Action API "maxlag") with backoff,
  honoring Retry-After. Anything else raises immediately.
"""

import time

import requests

from wikipipe.config import requests_per_minute, user_agent


class ApiError(Exception):
    pass


class Client:
    def __init__(self, min_interval: float | None = None, max_retries: int = 5, session=None, sleep=time.sleep):
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = user_agent()
        self.min_interval = 60.0 / requests_per_minute() if min_interval is None else min_interval
        self.max_retries = max_retries
        self.sleep = sleep
        self.requests_made = 0
        self._last = 0.0

    def get_json(self, url: str, params: dict | None = None, allow_404: bool = False):
        """GET a JSON document. Returns None on 404 when allow_404 is set."""
        for attempt in range(self.max_retries + 1):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                self.sleep(wait)
            self._last = time.monotonic()
            self.requests_made += 1

            try:
                resp = self.session.get(url, params=params, timeout=30)
            except (requests.ConnectionError, requests.Timeout) as exc:
                problem = f"network error: {exc}"
                delay = 2 ** attempt
            else:
                if resp.status_code == 404 and allow_404:
                    return None
                if resp.status_code == 429 or resp.status_code >= 500:
                    problem = f"HTTP {resp.status_code}"
                    delay = _retry_after(resp) or 2 ** attempt
                elif resp.status_code != 200:
                    raise ApiError(f"HTTP {resp.status_code} from {url}: {resp.text[:200]}")
                else:
                    data = resp.json()
                    err = data.get("error") if isinstance(data, dict) else None
                    if err and err.get("code") == "maxlag":
                        problem = "maxlag (Wikipedia's servers are busy)"
                        delay = _retry_after(resp) or 5
                    elif err:
                        raise ApiError(f"API error from {url}: {err}")
                    else:
                        return data

            if attempt == self.max_retries:
                raise ApiError(f"giving up after {attempt + 1} tries: {problem}")
            self.sleep(min(delay, 60))
        raise AssertionError("unreachable")


def _retry_after(resp) -> float | None:
    value = resp.headers.get("Retry-After")
    try:
        return float(value) if value else None
    except ValueError:
        return None
