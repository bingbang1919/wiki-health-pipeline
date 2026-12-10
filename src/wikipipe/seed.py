"""The one-time historical seed. Two separate steps, following the seeding etiquette:

1. fetch: download each article's full daily pageview history ONCE into
   data/raw/pageviews/<page_id>.json (git-ignored). Already-downloaded articles are
   skipped, so an interrupted fetch just resumes.
2. load: bulk-load those saved files into daily_views with COPY. Can be repeated
   (against a local database, then Neon) without touching the API again.

`seed_edits` backfills the last 30 days of edits per article (revisions API), so the
edits table starts with history instead of empty.
"""

import json
from datetime import datetime, timedelta, timezone

from wikipipe import db, store, wiki
from wikipipe.config import PAGEVIEWS_START, RAW_DIR
from wikipipe.http import Client

VIEWS_DIR = RAW_DIR / "pageviews"


def fetch(conn, client: Client) -> None:
    VIEWS_DIR.mkdir(parents=True, exist_ok=True)
    end = wiki.utc_yesterday()
    articles = db.watchlist(conn)
    todo = [a for a in articles if not (VIEWS_DIR / f"{a['page_id']}.json").exists()]
    minutes = len(todo) * client.min_interval / 60
    print(f"{len(articles)} articles, {len(articles) - len(todo)} already saved; "
          f"fetching {len(todo)} ({PAGEVIEWS_START} to {end}), about {minutes:.0f} min at the current rate limit.")
    run_id = db.start_run(conn, "seed_views", "manual", note=f"fetch to {end}")
    try:
        for i, a in enumerate(todo, 1):
            raw = wiki.fetch_views_raw(client, a["title"], PAGEVIEWS_START, end)
            doc = {"page_id": a["page_id"], "title": a["title"], "end": str(end),
                   "fetched_at": datetime.now(timezone.utc).isoformat(), "items": raw.get("items", [])}
            tmp = VIEWS_DIR / f"{a['page_id']}.json.part"
            tmp.write_text(json.dumps(doc))
            tmp.rename(VIEWS_DIR / f"{a['page_id']}.json")      # never leave a half-written file
            if i % 25 == 0 or i == len(todo):
                print(f"  {i}/{len(todo)}")
    except BaseException as exc:
        db.finish_run(conn, run_id, "failed", api_requests=client.requests_made, error=repr(exc)[:1000])
        raise
    db.finish_run(conn, run_id, "ok", api_requests=client.requests_made)


def load(conn) -> None:
    files = sorted(VIEWS_DIR.glob("*.json"))
    known = {a["page_id"] for a in db.watchlist(conn)}
    run_id = db.start_run(conn, "seed_views", "manual", note=f"load {len(files)} files")
    inserted = updated = 0
    for i, f in enumerate(files, 1):
        doc = json.loads(f.read_text())
        if doc["page_id"] not in known:
            continue                                          # dropped from the watchlist
        ins, upd = store.upsert_views(conn, wiki.parse_views(doc, doc["page_id"]))
        inserted, updated = inserted + ins, updated + upd
        if i % 100 == 0:
            conn.commit()
    conn.commit()
    db.finish_run(conn, run_id, "ok", rows_inserted=inserted, rows_updated=updated)
    print(f"Loaded {len(files)} files: {inserted:,} new rows, {updated:,} updated.")


def seed_edits(conn, client: Client, days: int = 30) -> None:
    until = datetime.now(timezone.utc).replace(microsecond=0)
    since = until - timedelta(days=days)
    n = catch_up_edits(conn, client, since, until, job="seed_edits", trigger="manual")
    print(f"Backfilled {n} edits from {since:%Y-%m-%d} to {until:%Y-%m-%d %H:%M} UTC.")


def catch_up_edits(conn, client: Client, since, until, job: str, trigger: str, run_id: int | None = None) -> int:
    """Fetch edits article by article (revisions API). Used for the seed and for
    outages longer than RecentChanges can cover cheaply."""
    own_run = run_id is None
    if own_run:
        run_id = db.start_run(conn, job, trigger, cursor_from=since)
    articles = db.watchlist(conn)
    print(f"Fetching edits for {len(articles)} articles one by one, "
          f"about {len(articles) * client.min_interval / 60:.0f} min at the current rate limit.")
    new = matched = 0
    for i, a in enumerate(articles, 1):
        rows = wiki.fetch_revisions(client, a["page_id"], since, until)
        matched += len(rows)
        new += store.insert_edits(conn, rows, run_id)
        conn.commit()
        if i % 50 == 0:
            print(f"  {i}/{len(articles)}")
    fields = dict(edits_matched=matched, rows_inserted=new, api_requests=client.requests_made)
    if own_run:
        db.finish_run(conn, run_id, "ok", cursor_to=until, **fields)
    else:
        db.update_run(conn, run_id, **fields)
    return new
