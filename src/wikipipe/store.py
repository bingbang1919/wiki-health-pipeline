"""Idempotent writes. Every feed re-fetches overlapping windows, so every write is an
upsert on the natural key: re-running anything never creates duplicates."""

EDIT_COLS = ["rev_id", "page_id", "edited_at", "size_after", "size_delta",
             "is_minor", "is_anon", "is_bot", "is_new_page", "source"]


def insert_edits(conn, rows: list[dict], run_id: int | None) -> int:
    """Insert edits, skipping ones already stored (same rev_id). Returns rows new to the table."""
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE IF NOT EXISTS edits_in (LIKE edits INCLUDING DEFAULTS) ON COMMIT DROP")
        cur.execute("TRUNCATE edits_in")
        with cur.copy(f"COPY edits_in ({', '.join(EDIT_COLS)}, run_id) FROM STDIN") as copy:
            for r in rows:
                copy.write_row([r[c] for c in EDIT_COLS] + [run_id])
        cur.execute(f"""
            INSERT INTO edits ({', '.join(EDIT_COLS)}, run_id)
            SELECT DISTINCT ON (rev_id) {', '.join(EDIT_COLS)}, run_id FROM edits_in
            ON CONFLICT (rev_id) DO NOTHING""")
        return cur.rowcount


def upsert_views(conn, rows: list[tuple]) -> tuple[int, int]:
    """Upsert (page_id, day, views) rows. A re-fetched day with a changed count is
    updated; an unchanged one is left alone. Returns (inserted, updated)."""
    if not rows:
        return 0, 0
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE IF NOT EXISTS views_in (page_id BIGINT, day DATE, views INTEGER) ON COMMIT DROP")
        cur.execute("TRUNCATE views_in")
        with cur.copy("COPY views_in (page_id, day, views) FROM STDIN") as copy:
            for r in rows:
                copy.write_row(r)
        cur.execute("""
            INSERT INTO daily_views (page_id, day, views)
            SELECT DISTINCT ON (page_id, day) page_id, day, views FROM views_in
            ON CONFLICT (page_id, day) DO UPDATE
                SET views = EXCLUDED.views, fetched_at = now()
                WHERE daily_views.views <> EXCLUDED.views
            RETURNING (xmax = 0) AS inserted""")
        flags = [r["inserted"] for r in cur.fetchall()]
    return sum(flags), len(flags) - sum(flags)
