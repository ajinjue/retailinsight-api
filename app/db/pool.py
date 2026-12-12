"""PostgreSQL access through the Supabase transaction pooler.

The pool is created and opened on first use, never at import or startup, so the app starts
(and /health answers) without contacting the database. Prepared statements are disabled
because the transaction pooler does not support them. Each connection checkout runs in one
transaction with a transaction-local statement timeout.

This connection bypasses RLS: only app/db/repositories may run queries, and every repository
function takes the verified user_id.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import errors as pg_errors
from psycopg_pool import ConnectionPool, PoolTimeout

from app.config import Settings
from app.errors import ServiceUnavailableError

logger = logging.getLogger(__name__)

POOL_MIN_SIZE = 1
POOL_MAX_SIZE = 4


class Database:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._pool: ConnectionPool | None = None
        self._lock = threading.Lock()

    @property
    def is_open(self) -> bool:
        return self._pool is not None

    def _get_pool(self) -> ConnectionPool:
        with self._lock:
            if self._pool is None:
                s = self._settings
                pool: ConnectionPool = ConnectionPool(
                    s.database_url.get_secret_value(),
                    min_size=POOL_MIN_SIZE,
                    max_size=POOL_MAX_SIZE,
                    open=False,
                    timeout=s.db_pool_timeout_s,
                    kwargs={
                        "prepare_threshold": None,
                        # libpq takes whole seconds (and treats values below 2 as 2).
                        "connect_timeout": max(2, math.ceil(s.db_connect_timeout_s)),
                        "autocommit": False,
                    },
                    name="retailinsight",
                )
                # wait=False: connections are made in the background; a caller waits at
                # most db_pool_timeout_s for one in connection().
                pool.open(wait=False)
                self._pool = pool
            return self._pool

    @contextmanager
    def connection(
        self, *, wait_s: float | None = None, statement_timeout_s: float | None = None
    ) -> Iterator[psycopg.Connection]:
        """Yield a connection inside a transaction; map database failures to a 503.

        wait_s and statement_timeout_s shorten the settings' limits (used at shutdown).
        """
        statement_s = statement_timeout_s or self._settings.db_statement_timeout_s
        statement_timeout_ms = str(int(statement_s * 1000))
        try:
            with self._get_pool().connection(timeout=wait_s) as conn:
                conn.execute(
                    "select set_config('statement_timeout', %s, true)", (statement_timeout_ms,)
                )
                yield conn
        except PoolTimeout as exc:
            logger.warning("database connection not available in time")
            raise ServiceUnavailableError from exc
        except pg_errors.QueryCanceled as exc:
            logger.warning("database statement timed out")
            raise ServiceUnavailableError from exc
        except psycopg.OperationalError as exc:
            logger.warning("database operational error: %s", type(exc).__name__)
            raise ServiceUnavailableError from exc

    def close(self, timeout_s: float | None = None) -> None:
        with self._lock:
            if self._pool is not None:
                self._pool.close(timeout=timeout_s or self._settings.db_pool_timeout_s)
                self._pool = None
