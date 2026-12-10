-- Queries for the Grafana dashboard and the demo. Each works in psql as written.
-- In Grafana, replace the fixed intervals with $__timeFilter(...) if you want the time picker.

-- 1. Heartbeat: one row per scheduled run, newest first. Proves runs keep happening
--    on their own (trigger = 'schedule'), even when they find nothing new.
SELECT id, job, trigger, status, started_at, finished_at - started_at AS took,
       edits_scanned, edits_matched, rows_inserted, rows_updated, coalesce(error, note) AS info
FROM ingest_runs
ORDER BY id DESC
LIMIT 24;

-- 2. Liveness chart: per hour, how many English Wikipedia edits were scanned and how
--    many watchlist edits arrived. (Grafana: time series, time column = hour.)
SELECT date_trunc('hour', started_at) AS hour,
       sum(edits_scanned) AS edits_scanned,
       sum(edits_matched) AS watchlist_edits,
       count(*) FILTER (WHERE status = 'ok') AS ok_runs,
       count(*) FILTER (WHERE status = 'failed') AS failed_runs
FROM ingest_runs
WHERE job = 'edits' AND started_at > now() - interval '7 days'
GROUP BY 1 ORDER BY 1;

-- 3. Freshness: how long since the last successful run and the newest data.
SELECT now() - max(finished_at) FILTER (WHERE job = 'edits' AND status = 'ok') AS since_last_edits_run,
       (SELECT now() - max(edited_at) FROM edits) AS since_newest_edit,
       (SELECT max(day) FROM daily_views) AS newest_views_day
FROM ingest_runs;

-- 4. The join (live trickle x historical seed): articles edited in the last 7 days,
--    with this week's views compared to their 10-year average day.
WITH recent_edits AS (
    SELECT page_id, count(*) AS edits_7d, max(edited_at) AS last_edit
    FROM edits WHERE edited_at > now() - interval '7 days'
    GROUP BY page_id
),
history AS (
    SELECT page_id,
           avg(views) FILTER (WHERE day >= current_date - 3650)   AS avg_daily_10y,
           avg(views) FILTER (WHERE day >= current_date - 8)      AS avg_daily_last_week
    FROM daily_views GROUP BY page_id
)
SELECT a.title, e.edits_7d, e.last_edit,
       round(h.avg_daily_last_week) AS views_per_day_now,
       round(h.avg_daily_10y)       AS views_per_day_10y_avg,
       round(h.avg_daily_last_week / nullif(h.avg_daily_10y, 0), 2) AS ratio_to_average,
       a.claim_slugs
FROM recent_edits e
JOIN articles a USING (page_id)
LEFT JOIN history h USING (page_id)
ORDER BY e.edits_7d DESC, ratio_to_average DESC NULLS LAST
LIMIT 25;

-- 5. Attention to the cs452 claim catalog's topics: daily views summed per claim
--    (articles linked to each claim), last 90 days vs. the same 90 days a year earlier.
SELECT claim,
       sum(v.views) FILTER (WHERE v.day > current_date - 90)                                  AS views_last_90d,
       sum(v.views) FILTER (WHERE v.day > current_date - 455 AND v.day <= current_date - 365) AS views_year_before
FROM articles a
CROSS JOIN LATERAL unnest(a.claim_slugs) AS claim
JOIN daily_views v ON v.page_id = a.page_id
GROUP BY claim
ORDER BY views_last_90d DESC NULLS LAST;

-- 6. Size check (capacity planning for Neon's free tier).
SELECT relname AS table, pg_size_pretty(pg_total_relation_size(relid)) AS total_size, n_live_tup AS rows
FROM pg_stat_user_tables ORDER BY pg_total_relation_size(relid) DESC;
