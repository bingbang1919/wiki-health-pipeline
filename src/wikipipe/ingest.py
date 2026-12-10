"""The scheduled jobs.

edits (hourly): read every article edit on English Wikipedia since the last cursor
    from RecentChanges, keep the ones to watchlist articles. The cursor only moves as
    far as was fully stored, so after a failure (API down at 3 a.m.) the next run
    backfills the gap. Each run starts a few minutes before the cursor; the overlap
    is harmless because edits are deduplicated on rev_id.

views (daily): Wikimedia publishes a day's pageviews the following day. Once
    yesterday is available, re-fetch the last VIEWS_REFETCH_DAYS days per article
    (more if a gap opened) and upsert.

Every run writes an ingest_runs row, including runs that found nothing new.
"""

from datetime import datetime, timedelta, timezone

from wikipipe import db, store, wiki
from wikipipe.config import PAGEVIEWS_START, RC_MAX_CATCHUP_HOURS, VIEWS_REFETCH_DAYS
from wikipipe.http import Client
from wikipipe.seed import catch_up_edits

OVERLAP = timedelta(minutes=5)       # re-read the end of the previous window
SETTLE = timedelta(minutes=2)        # don't read the last 2 minutes; RecentChanges can lag slightly
FIRST_RUN_WINDOW = timedelta(hours=1)


def last_edits_cursor(conn):
    row = conn.execute(
        "SELECT max(cursor_to) AS c FROM ingest_runs WHERE job IN ('edits', 'seed_edits')").fetchone()
    return row["c"]


def run_edits(conn, client: Client, trigger: str = "manual", now: datetime | None = None) -> dict:
    now = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    with db.job_lock(conn, "edits") as got:
        if not got:
            run_id = db.start_run(conn, "edits", trigger)
            db.finish_run(conn, run_id, "skipped", note="another edits run is still in progress")
            return {"status": "skipped"}

        cursor = last_edits_cursor(conn)
        end = now - SETTLE
        start = (cursor - OVERLAP) if cursor else (end - FIRST_RUN_WINDOW)
        run_id = db.start_run(conn, "edits", trigger, cursor_from=start)
        watch = {a["page_id"] for a in db.watchlist(conn)}

        try:
            if end - start > timedelta(hours=RC_MAX_CATCHUP_HOURS):
                # A long outage: scanning all of Wikipedia's edits for days would take
                # thousands of requests, so catch up per article instead.
                new = catch_up_edits(conn, client, start, end, "edits", trigger, run_id=run_id)
                db.finish_run(conn, run_id, "ok", cursor_to=end,
                              note=f"long gap ({end - start}); caught up per article")
                return {"status": "ok", "new": new, "catch_up": True}

            scanned = matched = new = 0
            for page in wiki.rc_pages(client, start, end):
                rows = [wiki.parse_rc(c) for c in page if c.get("pageid") in watch and c.get("revid")]
                scanned += len(page)
                matched += len(rows)
                new += store.insert_edits(conn, rows, run_id)
                conn.commit()
                # Progress is saved after every page: a crash mid-run loses nothing.
                progress = wiki.parse_ts(page[-1]["timestamp"]) if page else start
                db.update_run(conn, run_id, cursor_to=progress, edits_scanned=scanned,
                              edits_matched=matched, rows_inserted=new, api_requests=client.requests_made)
            db.finish_run(conn, run_id, "ok", cursor_to=end, edits_scanned=scanned, edits_matched=matched,
                          rows_inserted=new, api_requests=client.requests_made)
            return {"status": "ok", "scanned": scanned, "matched": matched, "new": new,
                    "window": (start, end)}
        except Exception as exc:
            conn.rollback()
            db.finish_run(conn, run_id, "failed", api_requests=client.requests_made, error=repr(exc)[:1000])
            raise


def run_views(conn, client: Client, trigger: str = "manual", now: datetime | None = None) -> dict:
    yesterday = wiki.utc_yesterday(now)
    with db.job_lock(conn, "views") as got:
        if not got:
            run_id = db.start_run(conn, "views", trigger)
            db.finish_run(conn, run_id, "skipped", note="another views run is still in progress")
            return {"status": "skipped"}

        articles = conn.execute("""
            SELECT a.page_id, a.title, max(v.day) AS last_day
            FROM articles a LEFT JOIN daily_views v USING (page_id)
            GROUP BY a.page_id, a.title ORDER BY a.page_id""").fetchall()
        newest = max((a["last_day"] for a in articles if a["last_day"]), default=None)
        run_id = db.start_run(conn, "views", trigger)

        if newest and newest >= yesterday:
            db.finish_run(conn, run_id, "skipped", note=f"already have {yesterday}")
            return {"status": "skipped", "reason": "current"}

        # Is yesterday published yet? Check one busy article before fetching them all.
        probe = max(articles, key=lambda a: a["last_day"] or PAGEVIEWS_START)
        if not wiki.parse_views(wiki.fetch_views_raw(client, probe["title"], yesterday, yesterday), 0):
            db.finish_run(conn, run_id, "skipped", api_requests=client.requests_made,
                          note=f"{yesterday} not published yet")
            return {"status": "skipped", "reason": "not published"}

        inserted = updated = 0
        try:
            for a in articles:
                if a["last_day"]:
                    start = min(a["last_day"] + timedelta(days=1), yesterday - timedelta(days=VIEWS_REFETCH_DAYS - 1))
                else:
                    start = PAGEVIEWS_START               # new to the watchlist: full history
                raw = wiki.fetch_views_raw(client, a["title"], start, yesterday)
                ins, upd = store.upsert_views(conn, wiki.parse_views(raw, a["page_id"]))
                conn.commit()
                inserted, updated = inserted + ins, updated + upd
        except Exception as exc:
            conn.rollback()
            db.finish_run(conn, run_id, "failed", rows_inserted=inserted, rows_updated=updated,
                          api_requests=client.requests_made, error=repr(exc)[:1000])
            raise
        db.finish_run(conn, run_id, "ok", rows_inserted=inserted, rows_updated=updated,
                      api_requests=client.requests_made, note=f"through {yesterday}")
        return {"status": "ok", "inserted": inserted, "updated": updated}
