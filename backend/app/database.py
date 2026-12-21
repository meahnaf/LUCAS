from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import positive_int, required


def open_pool() -> ConnectionPool:
    pool = ConnectionPool(
        required("DATABASE_URL"),
        min_size=0,
        max_size=positive_int("DB_POOL_SIZE", 5),
        timeout=3,
        max_waiting=32,
        check=ConnectionPool.check_connection,
        kwargs={
            "row_factory": dict_row,
            "connect_timeout": 5,
            "options": "-c statement_timeout=15000 -c lock_timeout=5000",
        },
        open=False,
    )
    pool.open()
    return pool


def database_ready(pool: ConnectionPool) -> bool:
    with pool.connection() as conn:
        return conn.execute(
            """
            SELECT to_regclass('public.documents') IS NOT NULL
                AND to_regclass('public.document_chunks') IS NOT NULL
                AND to_regclass('public.storage_cleanup') IS NOT NULL AS ready
            """
        ).fetchone()["ready"]
