# Wikipedia Health-Article Pipeline

A data pipeline that bulk-loads ten years of daily Wikipedia pageviews for health articles, then keeps ingesting new **edits** to those articles every hour, with no one pushing a button. The articles are chosen to match the health-misinformation topics of my CS 452 project ([health-claim-review](https://github.com/bingbang1919/health-claim-review)): vaccines, alternative cancer treatments, detox, fluoride and related conspiracy theories.

Source: **Wikimedia**, the challenge option. History and the live feed are different entities with different schemas (daily pageviews vs. individual edits), joined on the article.

## Architecture

```mermaid
flowchart LR
    subgraph Seed["One-time seed (my laptop)"]
        W[wikipipe watchlist<br/>categories + claim catalog<br/>→ config/watchlist.json] --> F[wikipipe seed fetch<br/>Pageviews API, once per article<br/>→ data/raw/*.json]
        F --> L[wikipipe seed load<br/>COPY + upsert]
    end
    subgraph Live["Unattended (GitHub Actions)"]
        H[hourly cron :17<br/>wikipipe ingest edits<br/>RecentChanges API] 
        D[daily cron<br/>wikipipe ingest views<br/>Pageviews API]
    end
    L --> DB[(Neon Postgres<br/>articles · daily_views<br/>edits · ingest_runs)]
    H --> DB
    D --> DB
    DB --> G[Grafana Cloud<br/>dashboard]
```

| Stage | Choice | Why |
|---|---|---|
| Source | Wikimedia: Pageviews REST API (history) + RecentChanges Action API (live) | Approved challenge option, free, no key. |
| Seed | Python script: download each article's full daily history once to `data/raw/`, then bulk-load with `COPY` | Follows the seeding etiquette: the API is hit once; reloading (local, then Neon) reads from disk. |
| Ingestion | GitHub Actions scheduled workflows: edits hourly, pageviews daily | Free for a public repo, runs while my laptop sleeps, version-controlled, secrets built in. |
| Buffer | None: direct writes | Fine at this volume (a few edits per hour). |
| Store | PostgreSQL: Docker locally, **Neon** (free hosted Postgres) in production | Same SQL everywhere; upserts on natural keys; small enough for the free tier (see capacity). |
| Liveness | Grafana Cloud (free) on `queries/dashboard.sql` | Heartbeat table + hourly edits chart + the seed/trickle join. |

## Data model

- `articles`: the watchlist, keyed by Wikipedia's stable `page_id` (survives renames). `claim_slugs` links articles to claims in the cs452 claim catalog.
- `daily_views`: primary key `(page_id, day)`. Human pageviews per article per day since 2015-07-01.
- `edits`: primary key `rev_id`. One row per edit to a watchlist article: time, size change, minor/anonymous/bot flags. No usernames or edit summaries are stored.
- `ingest_runs`: one row per job run, **including runs that found nothing**: window covered, edits scanned and matched, rows inserted, API requests, errors.

The two feeds don't share a schema: pageviews arrive as daily counts per title; edits arrive as events with a page ID. The watchlist maps both to `page_id`, which is the join key.

## Requirements

**Idempotency.** Every write is an upsert on the natural key: edits `ON CONFLICT (rev_id) DO NOTHING`; pageviews `ON CONFLICT (page_id, day) DO UPDATE` only when the count changed. Each hourly run deliberately re-reads the last 5 minutes of the previous window, and the daily job re-fetches the last 7 days, so overlap is normal and harmless. Tests check that a repeated run adds nothing.

**Gaps and failures.**
- *Seed → trickle gap:* pageviews are published about a day late. The seed runs through yesterday; the daily job then fills each new day once Wikimedia publishes it (it probes one article first and skips cheaply until the day exists). Edits start with a 30-day backfill (`wikipipe seed edits`), since RecentChanges only keeps 30 days.
- *API down at 3 a.m.:* **backfill, not skip.** The edits job stores a cursor in `ingest_runs` and only advances it as far as it has fully saved (after every page of 500 changes). The next run starts from the cursor, so a failed or missed hour is picked up automatically. Outages longer than 48 hours switch to per-article catch-up through the revisions API (scanning days of all-Wikipedia edits would take thousands of requests). Temporary errors (HTTP 429, 5xx, timeouts, `maxlag`) are retried with backoff, honoring `Retry-After`.
- *Runs that fetch nothing* are logged as `ok` with zero rows. Health articles get a few edits an hour, so empty hours are normal.
- *Overlapping runs:* GitHub Actions `concurrency` groups queue a new run behind a running one, and a Postgres advisory lock is a second guard (a second run logs itself as `skipped`).

**Secrets.** `DATABASE_URL` lives only in `.env` (git-ignored) and in a GitHub Actions repository secret. No keys are needed for Wikimedia.

**Cost.** $0: GitHub Actions is free for public repos, Neon and Grafana Cloud free tiers, Wikimedia APIs free. Nothing is billed by the hour, so nothing needs deleting after the follow-up check.

**Rate limits.** Wikimedia's 2026 limits are 10 requests/minute for clients without contact info in the User-Agent, 200/minute with it. The User-Agent includes this repo's URL, and the client sends one request at a time at `WIKI_REQUESTS_PER_MINUTE` (default 150). The hourly edits job needs about 15 requests; the daily views job and the seed need one request per article (753, about 5 minutes).

## Setup

Requirements: Python 3.10+, Docker Desktop.

```bash
cp .env.example .env
docker compose up -d
python3 -m venv .venv.nosync
source .venv.nosync/bin/activate
pip install -e ".[dev]"
```

(The venv ends in `.nosync` so iCloud Desktop sync doesn't hide its files.)

## Seed (once)

```bash
wikipipe watchlist        # optional: rebuild config/watchlist.json (already committed)
wikipipe init             # create tables, load the watchlist
wikipipe seed fetch       # download raw pageview history to data/raw/ (resumable)
wikipipe seed load        # bulk-load the saved files
wikipipe seed edits       # backfill the last 30 days of edits
wikipipe status
```

## Deploy

1. Create a free Neon project. Copy its **direct** (not pooled) connection string: the advisory lock needs a normal session.
2. Load the seed into Neon from the saved files (no API calls):
   ```bash
   DATABASE_URL='<neon url>' wikipipe init
   DATABASE_URL='<neon url>' wikipipe seed load
   DATABASE_URL='<neon url>' wikipipe seed edits
   ```
3. On GitHub: Settings → Secrets and variables → Actions → add secret `DATABASE_URL`. Optional variables `WIKI_USER_AGENT` and `WIKI_REQUESTS_PER_MINUTE` override the defaults.
4. The workflows in `.github/workflows/` start on their own; use "Run workflow" to trigger one immediately.
5. Grafana Cloud: add a PostgreSQL data source with the Neon connection details and build panels from `queries/dashboard.sql`.

## Commands

| Command | What it does |
|---|---|
| `wikipipe watchlist` | Build `config/watchlist.json` from `config/watchlist_sources.json` (categories + claim-linked articles) |
| `wikipipe init` | Create tables and upsert the watchlist (safe to repeat) |
| `wikipipe seed fetch` | Download each article's daily pageviews since 2015-07-01 to `data/raw/pageviews/`, skipping files already saved |
| `wikipipe seed load` | Bulk-load the saved files into `daily_views` |
| `wikipipe seed edits` | Backfill the last 30 days of edits per article |
| `wikipipe ingest edits` | Hourly job: edits since the last cursor |
| `wikipipe ingest views` | Daily job: pageviews through yesterday (skips if not yet published or already current) |
| `wikipipe status` | Recent runs, row counts, freshness, database size |

## Tests

```bash
docker compose exec db psql -U wiki -d wiki -c "CREATE DATABASE wiki_test"
TEST_DATABASE_URL=postgresql://wiki:wiki_local_only@localhost:5434/wiki_test pytest -q
```

Parsing and retry tests need no database. Ingestion tests use a fake API against a real Postgres: filtering to the watchlist, no duplicates on overlapping runs, a failed run being backfilled by the next, empty runs still logged, pageview corrections updating rows. They also run in GitHub Actions on every push.
