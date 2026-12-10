"""Fetching from the Wikimedia APIs and turning responses into table rows.

Parsing is kept in small pure functions (parse_*) so tests can feed them saved
responses without any network.
"""

from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from wikipipe.config import ACTION_API, PAGEVIEWS_API
from wikipipe.http import Client


# --- pageviews (daily, per article) ---------------------------------------------

def views_url(title: str, start: date, end: date) -> str:
    article = quote(title.replace(" ", "_"), safe="")
    return f"{PAGEVIEWS_API}/{article}/daily/{start:%Y%m%d}00/{end:%Y%m%d}00"


def fetch_views_raw(client: Client, title: str, start: date, end: date) -> dict:
    """The API's JSON, or {"items": []} when it has no data for the range (404)."""
    return client.get_json(views_url(title, start, end), allow_404=True) or {"items": []}


def parse_views(raw: dict, page_id: int) -> list[tuple[int, date, int]]:
    rows = []
    for item in raw.get("items", []):
        ts = item["timestamp"]                       # "2026120900"
        rows.append((page_id, date(int(ts[:4]), int(ts[4:6]), int(ts[6:8])), int(item["views"])))
    return rows


# --- edits: RecentChanges (all of English Wikipedia, filtered by us) --------------

RC_PROPS = "title|ids|timestamp|sizes|flags|user"


def rc_pages(client: Client, start: datetime, end: datetime):
    """Yield pages (lists) of article edits between start and end, oldest first."""
    cont = {}
    while True:
        data = client.get_json(ACTION_API, {
            "action": "query", "list": "recentchanges", "rcnamespace": 0, "rctype": "edit|new",
            "rcdir": "newer", "rcstart": iso(start), "rcend": iso(end), "rcprop": RC_PROPS,
            "rclimit": 500, "format": "json", "maxlag": 5, **cont,
        })
        yield data["query"]["recentchanges"]
        if "continue" not in data:
            return
        cont = data["continue"]


def parse_rc(change: dict) -> dict:
    old, new = change.get("oldlen"), change.get("newlen")
    return {
        "rev_id": change["revid"],
        "page_id": change["pageid"],
        "edited_at": parse_ts(change["timestamp"]),
        "size_after": new,
        "size_delta": (new - old) if old is not None and new is not None else None,
        "is_minor": "minor" in change,
        "is_anon": "anon" in change or "temp" in change,
        "is_bot": "bot" in change,
        "is_new_page": change.get("type") == "new",
        "source": "recentchanges",
    }


# --- edits: revisions API (one article at a time; used for history and long outages) ---

def fetch_revisions(client: Client, page_id: int, since: datetime, until: datetime) -> list[dict]:
    """All revisions of one article between since and until, as edit rows (oldest first)."""
    revs, cont = [], {}
    while True:
        data = client.get_json(ACTION_API, {
            "action": "query", "prop": "revisions", "pageids": page_id,
            "rvprop": "ids|timestamp|size|flags|user", "rvlimit": "max",
            "rvdir": "newer", "rvstart": iso(since), "rvend": iso(until),
            "format": "json", "maxlag": 5, **cont,
        })
        page = data["query"]["pages"].get(str(page_id), {})
        revs += page.get("revisions", [])
        if "continue" not in data:
            break
        cont = data["continue"]
    return parse_revisions(revs, page_id)


def parse_revisions(revs: list[dict], page_id: int) -> list[dict]:
    rows, prev_size = [], None
    for r in revs:                                           # oldest first
        size = r.get("size")
        rows.append({
            "rev_id": r["revid"],
            "page_id": page_id,
            "edited_at": parse_ts(r["timestamp"]),
            "size_after": size,
            # Delta from the previous revision in this batch; unknown for the first one.
            "size_delta": (size - prev_size) if size is not None and prev_size is not None else None,
            "is_minor": "minor" in r,
            "is_anon": "anon" in r or "temp" in r,
            "is_bot": None,                                  # this API doesn't report bot edits
            "is_new_page": r.get("parentid") == 0,
            "source": "revisions",
        })
        prev_size = size
    return rows


# --- time helpers --------------------------------------------------------------------

def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def utc_yesterday(now: datetime | None = None) -> date:
    now = now or datetime.now(timezone.utc)
    return now.date() - timedelta(days=1)
