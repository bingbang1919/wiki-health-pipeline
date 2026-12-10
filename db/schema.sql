-- Wikipedia health-article pipeline. Safe to run repeatedly (everything is IF NOT EXISTS).
--
-- Two entities from two different feeds, joined on the article (page_id):
--   daily_views : historical seed (daily per-article pageviews since 2015-07-01), topped up daily
--   edits       : the live trickle (edits to watchlist articles, polled every hour)

-- The watchlist. page_id is Wikipedia's stable page ID: it survives renames, so edits
-- (which report page_id) and pageviews (fetched by title) always join correctly.
CREATE TABLE IF NOT EXISTS articles (
    page_id      BIGINT PRIMARY KEY,
    title        TEXT NOT NULL,
    sources      TEXT[] NOT NULL,              -- why it's on the list: 'category:Vaccines', 'catalog'
    claim_slugs  TEXT[] NOT NULL DEFAULT '{}', -- cs452 claim catalog claims this article relates to
    added_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per ingestion job run, written even when nothing new arrived.
-- This is the heartbeat that proves the pipeline is alive.
CREATE TABLE IF NOT EXISTS ingest_runs (
    id             BIGSERIAL PRIMARY KEY,
    job            TEXT NOT NULL CHECK (job IN ('edits', 'views', 'seed_views', 'seed_edits')),
    trigger        TEXT NOT NULL DEFAULT 'manual',  -- 'schedule' (GitHub Actions cron) or 'manual'
    started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ,
    status         TEXT NOT NULL DEFAULT 'running'
                   CHECK (status IN ('running', 'ok', 'skipped', 'failed')),
    -- edits job: the time window covered. cursor_to is only advanced as far as was
    -- fully processed, so a failed run is resumed (backfilled) by the next one.
    cursor_from    TIMESTAMPTZ,
    cursor_to      TIMESTAMPTZ,
    edits_scanned  INTEGER NOT NULL DEFAULT 0,  -- all article edits on English Wikipedia in the window
    edits_matched  INTEGER NOT NULL DEFAULT 0,  -- of those, edits to watchlist articles
    rows_inserted  INTEGER NOT NULL DEFAULT 0,  -- new rows (re-fetched duplicates don't count)
    rows_updated   INTEGER NOT NULL DEFAULT 0,
    api_requests   INTEGER NOT NULL DEFAULT 0,
    note           TEXT,
    error          TEXT
);

CREATE INDEX IF NOT EXISTS ingest_runs_job_started ON ingest_runs (job, started_at DESC);

CREATE TABLE IF NOT EXISTS daily_views (
    page_id     BIGINT NOT NULL REFERENCES articles(page_id),
    day         DATE NOT NULL,
    views       INTEGER NOT NULL CHECK (views >= 0),   -- human ("user" agent) views, all access methods
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (page_id, day)                          -- dedup key: re-fetching a day updates it
);

CREATE TABLE IF NOT EXISTS edits (
    rev_id       BIGINT PRIMARY KEY,      -- dedup key: same ID from RecentChanges and the revisions API
    page_id      BIGINT NOT NULL REFERENCES articles(page_id),
    edited_at    TIMESTAMPTZ NOT NULL,
    size_after   INTEGER,                 -- page size in bytes after the edit
    size_delta   INTEGER,                 -- bytes added (negative = removed); NULL when unknown
    is_minor     BOOLEAN NOT NULL DEFAULT false,
    is_anon      BOOLEAN NOT NULL DEFAULT false,   -- made by an IP or temporary account, not a registered user
    is_bot       BOOLEAN,                 -- NULL when the source doesn't say (revisions API)
    is_new_page  BOOLEAN NOT NULL DEFAULT false,
    source       TEXT NOT NULL CHECK (source IN ('recentchanges', 'revisions')),
    run_id       BIGINT REFERENCES ingest_runs(id),
    ingested_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS edits_page_time ON edits (page_id, edited_at);
CREATE INDEX IF NOT EXISTS edits_ingested ON edits (ingested_at);
