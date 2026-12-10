"""Settings from the environment (.env locally, repository secrets in GitHub Actions)."""

import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

CONFIG_DIR = ROOT / "config"
RAW_DIR = ROOT / "data" / "raw"
SCHEMA_FILE = ROOT / "db" / "schema.sql"
WATCHLIST_FILE = CONFIG_DIR / "watchlist.json"

ACTION_API = "https://en.wikipedia.org/w/api.php"
PAGEVIEWS_API = "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user"

# Per-article pageview data starts on this date.
PAGEVIEWS_START = date(2015, 7, 1)

# RecentChanges keeps 30 days. If the last successful run is older than this,
# the edits job catches up per article through the revisions API instead.
RC_MAX_CATCHUP_HOURS = 48

# Re-fetch this many recent days on each daily views top-up, so a late or
# corrected day is fixed automatically.
VIEWS_REFETCH_DAYS = 7


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set. Copy .env.example to .env, or set the secret.")
    return url


def user_agent() -> str:
    return os.environ.get("WIKI_USER_AGENT") or "wiki-health-pipeline/0.1 (https://github.com/bingbang1919/wiki-health-pipeline) python-requests"


def requests_per_minute() -> float:
    """Request budget. Default 150 is under the 200/min limit for clients with
    contact info in the User-Agent (the default one has the repo URL)."""
    return float(os.environ.get("WIKI_REQUESTS_PER_MINUTE") or 150)
