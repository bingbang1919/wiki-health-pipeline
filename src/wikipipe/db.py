"""Database helpers: connecting, creating tables, the watchlist, and the run log."""

import json
import zlib
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

from wikipipe.config import SCHEMA_FILE, WATCHLIST_FILE, database_url


def connect() -> psycopg.Connection:
    return psycopg.connect(database_url(), row_factory=dict_row)


def init(conn) -> int:
    """Create tables (idempotent) and upsert the watchlist. Returns the article count."""
    conn.execute(SCHEMA_FILE.read_text())
    articles = json.loads(WATCHLIST_FILE.read_text())
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO articles (page_id, title, sources, claim_slugs)
               VALUES (%(page_id)s, %(title)s, %(sources)s, %(claim_slugs)s)
               ON CONFLICT (page_id) DO UPDATE
               SET title = EXCLUDED.title, sources = EXCLUDED.sources, claim_slugs = EXCLUDED.claim_slugs""",
            articles,
        )
    conn.commit()
    return len(articles)


def watchlist(conn) -> list[dict]:
    return conn.execute("SELECT page_id, title FROM articles ORDER BY page_id").fetchall()


# --- run log -------------------------------------------------------------------

def start_run(conn, job: str, trigger: str, **fields) -> int:
    # A run killed mid-way (e.g. a GitHub Actions timeout) never records its end.
    # Mark such leftovers as failed so the log stays honest; any cursor progress
    # they saved is still used by the next run.
    conn.execute("""UPDATE ingest_runs SET status = 'failed', finished_at = now(),
                        error = coalesce(error, 'abandoned: process ended without finishing')
                    WHERE job = %s AND status = 'running' AND started_at < now() - interval '3 hours'""", [job])
    cols = ["job", "trigger", *fields]
    row = conn.execute(
        f"INSERT INTO ingest_runs ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id",
        [job, trigger, *fields.values()],
    ).fetchone()
    conn.commit()
    return row["id"]


def update_run(conn, run_id: int, **fields) -> None:
    sets = ", ".join(f"{k} = %s" for k in fields)
    conn.execute(f"UPDATE ingest_runs SET {sets} WHERE id = %s", [*fields.values(), run_id])
    conn.commit()


def finish_run(conn, run_id: int, status: str, **fields) -> None:
    update_run(conn, run_id, status=status, finished_at=_now(conn), **fields)


def _now(conn):
    return conn.execute("SELECT now() AS t").fetchone()["t"]


# --- one job at a time -----------------------------------------------------------

@contextmanager
def job_lock(conn, job: str):
    """Postgres advisory lock so two runs of the same job never overlap (e.g. a slow
    run still going when the next hourly trigger fires). Yields True if acquired."""
    key = zlib.crc32(f"wikipipe:{job}".encode())
    got = conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", [key]).fetchone()["ok"]
    try:
        yield got
    finally:
        if got:
            conn.execute("SELECT pg_advisory_unlock(%s)", [key])
            conn.commit()
