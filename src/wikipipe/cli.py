"""Command line: `wikipipe <command>`. Run `wikipipe -h` for the list."""

import argparse
import os
import sys

from wikipipe import db, ingest, seed, watchlist
from wikipipe.http import Client


def main(argv=None) -> None:
    sys.stdout.reconfigure(line_buffering=True)     # show progress live in logs and CI
    p = argparse.ArgumentParser(prog="wikipipe", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("watchlist", help="build config/watchlist.json from categories and the claim catalog (API)")
    sub.add_parser("init", help="create tables and load the watchlist (safe to repeat)")
    s = sub.add_parser("seed", help="one-time historical seed")
    s.add_argument("step", choices=["fetch", "load", "edits"],
                   help="fetch: download raw pageview history once; load: bulk-load saved files; "
                        "edits: backfill the last 30 days of edits")
    i = sub.add_parser("ingest", help="scheduled jobs")
    i.add_argument("job", choices=["edits", "views"])
    sub.add_parser("status", help="recent runs, row counts, freshness, table sizes")
    args = p.parse_args(argv)

    # GitHub Actions sets GITHUB_EVENT_NAME=schedule for cron-triggered runs.
    trigger = "schedule" if os.environ.get("GITHUB_EVENT_NAME") == "schedule" else "manual"

    if args.cmd == "watchlist":
        watchlist.main()
        return
    with db.connect() as conn:
        if args.cmd == "init":
            print(f"Tables ready; {db.init(conn)} watchlist articles loaded.")
        elif args.cmd == "seed":
            if args.step == "fetch":
                seed.fetch(conn, Client())
            elif args.step == "load":
                seed.load(conn)
            else:
                seed.seed_edits(conn, Client())
        elif args.cmd == "ingest":
            job = ingest.run_edits if args.job == "edits" else ingest.run_views
            result = job(conn, Client(), trigger=trigger)
            print(args.job, result)
        elif args.cmd == "status":
            status(conn)


def status(conn) -> None:
    print("Recent runs:")
    for r in conn.execute("""
        SELECT id, job, trigger, status, to_char(started_at AT TIME ZONE 'UTC', 'MM-DD HH24:MI') AS started,
               round(extract(epoch FROM finished_at - started_at)) AS secs,
               edits_scanned, edits_matched, rows_inserted, rows_updated, api_requests,
               coalesce(error, note, '') AS info
        FROM ingest_runs ORDER BY id DESC LIMIT 12""").fetchall():
        print(f"  #{r['id']:<4} {r['started']} UTC  {r['job']:<10} {r['trigger']:<8} {r['status']:<7} "
              f"{r['secs'] or 0:>5}s  scanned {r['edits_scanned']:>6}  matched {r['edits_matched']:>4}  "
              f"new {r['rows_inserted']:>8}  upd {r['rows_updated']:>5}  req {r['api_requests']:>4}  {r['info'][:60]}")
    c = conn.execute("""
        SELECT (SELECT count(*) FROM articles) AS articles,
               (SELECT count(*) FROM daily_views) AS views_rows,
               (SELECT min(day) FROM daily_views) AS first_day,
               (SELECT max(day) FROM daily_views) AS last_day,
               (SELECT count(*) FROM edits) AS edits,
               (SELECT max(edited_at) FROM edits) AS last_edit,
               (SELECT max(finished_at) FROM ingest_runs WHERE job = 'edits' AND status = 'ok') AS last_ok,
               pg_size_pretty(pg_database_size(current_database())) AS db_size""").fetchone()
    print(f"\nArticles {c['articles']:,} · daily_views {c['views_rows']:,} rows ({c['first_day']} to {c['last_day']}) "
          f"· edits {c['edits']:,} (latest {c['last_edit']}) · last good edits run {c['last_ok']} · database {c['db_size']}")


if __name__ == "__main__":
    sys.exit(main())
