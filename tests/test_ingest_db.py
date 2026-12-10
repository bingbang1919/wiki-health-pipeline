"""Ingestion against a real Postgres (the local Docker one), with a fake API.

Uses the database in TEST_DATABASE_URL, which these tests WIPE. Skipped when unset:
    TEST_DATABASE_URL=postgresql://wiki:wiki_local_only@localhost:5434/wiki_test pytest
"""

import os
from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from wikipipe import ingest
from wikipipe.config import SCHEMA_FILE

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def conn():
    with psycopg.connect(URL, row_factory=dict_row) as c:
        c.execute("DROP TABLE IF EXISTS edits, daily_views, ingest_runs, articles CASCADE")
        c.execute(SCHEMA_FILE.read_text())
        c.execute("INSERT INTO articles (page_id, title, sources) VALUES "
                  "(1, 'Measles', '{catalog}'), (2, 'Vaccine', '{catalog}')")
        c.commit()
        yield c


class FakeClient:
    """Answers RecentChanges with scripted pages; records the windows asked for."""
    min_interval = 0

    def __init__(self, rc_pages=(), views=None, fail_after=None):
        self.rc_pages, self.views, self.fail_after = list(rc_pages), views or {}, fail_after
        self.requests_made, self.windows = 0, []

    def get_json(self, url, params=None, allow_404=False):
        self.requests_made += 1
        if self.fail_after is not None and self.requests_made > self.fail_after:
            raise RuntimeError("API down")
        if params and params.get("list") == "recentchanges":
            self.windows.append((params["rcstart"], params["rcend"]))
            i = int(params.get("rccontinue", 0))
            out = {"query": {"recentchanges": self.rc_pages[i] if i < len(self.rc_pages) else []}}
            if i + 1 < len(self.rc_pages):
                out["continue"] = {"rccontinue": str(i + 1)}
            return out
        title = url.split("/user/")[1].split("/")[0]
        return self.views.get(title)


def rc(revid, pageid, ts):
    return {"type": "edit", "revid": revid, "pageid": pageid, "timestamp": ts, "oldlen": 10, "newlen": 12}


def test_edits_filters_watchlist_and_is_idempotent(conn):
    pages = [[rc(10, 1, "2026-12-10T11:00:00Z"), rc(11, 999, "2026-12-10T11:01:00Z")],
             [rc(12, 2, "2026-12-10T11:30:00Z")]]
    r = ingest.run_edits(conn, FakeClient(pages), now=NOW)
    assert (r["scanned"], r["matched"], r["new"]) == (3, 2, 2)

    # Next run overlaps the previous window and sees the same edits again: no duplicates.
    r2 = ingest.run_edits(conn, FakeClient(pages), now=NOW + timedelta(hours=1))
    assert r2["new"] == 0
    assert conn.execute("SELECT count(*) AS n FROM edits").fetchone()["n"] == 2
    runs = conn.execute("SELECT status FROM ingest_runs ORDER BY id").fetchall()
    assert [x["status"] for x in runs] == ["ok", "ok"]


def test_failed_run_is_backfilled_by_the_next(conn):
    ingest.run_edits(conn, FakeClient([]), now=NOW)                      # sets the cursor
    with pytest.raises(RuntimeError):
        ingest.run_edits(conn, FakeClient(fail_after=0), now=NOW + timedelta(hours=1))
    client = FakeClient([[rc(20, 1, "2026-12-10T12:30:00Z")]])
    r = ingest.run_edits(conn, client, now=NOW + timedelta(hours=2))
    start = client.windows[0][0]
    assert start <= "2026-12-10T11:58:00Z"           # resumed from before the failed hour
    assert r["new"] == 1
    statuses = [x["status"] for x in conn.execute("SELECT status FROM ingest_runs ORDER BY id")]
    assert statuses == ["ok", "failed", "ok"]


def test_empty_run_still_logged(conn):
    r = ingest.run_edits(conn, FakeClient([[]]), now=NOW)
    assert r["new"] == 0
    assert conn.execute("SELECT count(*) AS n FROM ingest_runs WHERE status = 'ok'").fetchone()["n"] == 1


def test_views_topup_upserts_and_skips_when_current(conn):
    conn.execute("INSERT INTO daily_views (page_id, day, views) VALUES (1, '2026-12-08', 5), (2, '2026-12-08', 7)")
    conn.commit()
    item = lambda d, v: {"timestamp": d.strftime("%Y%m%d00"), "views": v}
    views = {"Measles": {"items": [item(date(2026, 12, 8), 6), item(date(2026, 12, 9), 9)]},
             "Vaccine": {"items": [item(date(2026, 12, 8), 7), item(date(2026, 12, 9), 3)]}}
    r = ingest.run_views(conn, FakeClient(views=views), now=NOW)
    assert (r["inserted"], r["updated"]) == (2, 1)    # two new days; Measles' 12-08 corrected 5 -> 6
    assert ingest.run_views(conn, FakeClient(views=views), now=NOW)["status"] == "skipped"


def test_views_waits_until_yesterday_is_published(conn):
    conn.execute("INSERT INTO daily_views (page_id, day, views) VALUES (1, '2026-12-08', 5)")
    conn.commit()
    r = ingest.run_views(conn, FakeClient(views={}), now=NOW)
    assert r == {"status": "skipped", "reason": "not published"}
