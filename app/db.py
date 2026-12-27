"""Postgres access: one connection pool, plain SQL, and the start-up seed."""
import json
from contextlib import contextmanager
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from . import config
from .guardrails import text_gives_instructions

ROOT = Path(__file__).resolve().parent.parent

pool = ConnectionPool(
    config.DATABASE_URL,
    min_size=1,
    max_size=config.DB_POOL_SIZE,
    open=False,
    check=ConnectionPool.check_connection,   # replaces connections a sleeping database dropped
    kwargs={"row_factory": dict_row},
)


@contextmanager
def tx():
    """A transaction: commits when the block ends, rolls back if it raises."""
    with pool.connection() as conn:
        yield conn


def one(sql: str, params=()) -> dict | None:
    with tx() as conn:
        return conn.execute(sql, params).fetchone()


def many(sql: str, params=()) -> list[dict]:
    with tx() as conn:
        return conn.execute(sql, params).fetchall()


def start() -> None:
    """Open the pool, create tables, load the dataset once."""
    pool.open(wait=True, timeout=60)
    with tx() as conn:
        # If two processes start together, the second waits here instead of seeding twice.
        conn.execute("SELECT pg_advisory_xact_lock(4242)")
        conn.execute((ROOT / "app" / "schema.sql").read_text(encoding="utf-8"))
        if conn.execute("SELECT count(*) AS n FROM dishes").fetchone()["n"] == 0:
            _seed(conn)


def _seed(conn) -> None:
    restaurants = json.loads((ROOT / "data" / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((ROOT / "data" / "dishes.json").read_text(encoding="utf-8"))
    for r in restaurants:
        r["text_flagged"] = text_gives_instructions(r["description"])
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO restaurants VALUES (%(id)s, %(name)s, %(city)s, %(cuisine)s, %(description)s,
               %(text_flagged)s, %(lat)s, %(lng)s, %(rating)s, %(open_hours)s, %(is_open)s, %(price_band)s)""",
            restaurants,
        )
        cur.executemany(
            """INSERT INTO dishes VALUES (%(id)s, %(restaurant_id)s, %(name)s, %(veg_type)s, %(jain_friendly)s,
               %(spice_level)s, %(allergens)s, %(price)s, %(prep_minutes)s, %(rating)s)""",
            dishes,
        )
