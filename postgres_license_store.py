"""Durable PostgreSQL license storage for production deployments.

The store creates its small ``licenses`` table on startup, so a fresh Neon or
Render PostgreSQL database works without a separate migration step.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone

from license_store import EMAIL_PATTERN, LicenseStoreError


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS licenses (
    email TEXT PRIMARY KEY,
    license_key TEXT NOT NULL,
    product_key TEXT,
    status TEXT NOT NULL CHECK (status IN ('active', 'cancelled')),
    activated_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cancelled_at TEXT
)
"""

UPSERT_ACTIVE_SQL = """
INSERT INTO licenses (
    email, license_key, product_key, status, activated_at, updated_at, cancelled_at
)
VALUES (?, ?, ?, 'active', ?, ?, NULL)
ON CONFLICT (email) DO UPDATE SET
    license_key = excluded.license_key,
    product_key = excluded.product_key,
    status = 'active',
    updated_at = excluded.updated_at,
    cancelled_at = NULL
"""

DEACTIVATE_SQL = """
UPDATE licenses
SET status = 'cancelled', cancelled_at = ?, updated_at = ?
WHERE email = ?
"""


class PostgresLicenseStore:
    """License store using a PostgreSQL connection URL.

    ``connection_factory`` and ``parameter_style`` are injectable so the same
    SQL path can be exercised with SQLite in tests without a live database.
    """

    backend = "postgres"

    def __init__(
        self,
        database_url=None,
        *,
        connection_factory=None,
        parameter_style="pyformat",
    ):
        if connection_factory is None:
            database_url = (database_url or "").strip()
            if not database_url:
                raise LicenseStoreError(
                    "DATABASE_URL is required for PostgreSQL license storage."
                )
            try:
                import psycopg
            except ImportError as exc:
                raise LicenseStoreError(
                    "PostgreSQL license storage requires psycopg. "
                    "Install the project requirements (psycopg[binary])."
                ) from exc
            connection_factory = lambda: psycopg.connect(
                database_url, connect_timeout=10
            )
            parameter_style = "pyformat"

        self._connection_factory = connection_factory
        self._parameter_style = parameter_style
        self._schema_lock = threading.Lock()
        self._schema_ready = False
        with self._schema_lock:
            self._ensure_schema()

    @staticmethod
    def _normalize_email(email) -> str:
        return (email or "").strip().lower()

    @staticmethod
    def _timestamp() -> str:
        return (
            datetime.now(timezone.utc)
            .replace(microsecond=0)
            .isoformat()
        )

    def _adapt(self, query: str) -> str:
        if self._parameter_style == "pyformat":
            return query.replace("?", "%s")
        return query

    def _execute(self, query: str, params=(), fetch: str = "none"):
        connection = None
        try:
            connection = self._connection_factory()
            with connection:
                cursor = connection.cursor()
                try:
                    cursor.execute(self._adapt(query), params)
                    if fetch == "one":
                        return cursor.fetchone()
                    if fetch == "all":
                        return cursor.fetchall()
                    return cursor.rowcount
                finally:
                    cursor.close()
        except LicenseStoreError:
            raise
        except Exception as exc:
            raise LicenseStoreError(f"License database operation failed: {exc}") from exc
        finally:
            connection_to_close = connection
            if connection_to_close is not None:
                try:
                    connection_to_close.close()
                except Exception:
                    pass

    def _ensure_schema(self) -> None:
        if self._schema_ready:
            return
        self._execute(SCHEMA_SQL)
        self._schema_ready = True

    def activate(self, email, license_key, product_key=None) -> bool:
        email = self._normalize_email(email)
        license_key = (license_key or "").strip()
        if not EMAIL_PATTERN.match(email) or not license_key:
            return False
        now = self._timestamp()
        self._execute(
            UPSERT_ACTIVE_SQL,
            (
                email,
                license_key,
                (product_key or "").strip() or None,
                now,
                now,
            ),
        )
        return True

    def deactivate(self, email) -> bool:
        email = self._normalize_email(email)
        now = self._timestamp()
        updated = self._execute(DEACTIVATE_SQL, (now, now, email))
        return bool(updated)

    def is_active(self, email) -> bool:
        email = self._normalize_email(email)
        row = self._execute(
            "SELECT 1 FROM licenses WHERE email = ? AND status = 'active'",
            (email,),
            fetch="one",
        )
        return row is not None

    def get_license(self, email) -> dict:
        email = self._normalize_email(email)
        row = self._execute(
            """
            SELECT license_key, product_key, status, activated_at, updated_at, cancelled_at
            FROM licenses
            WHERE email = ?
            """,
            (email,),
            fetch="one",
        )
        if row is None:
            return {}
        if isinstance(row, dict):
            return dict(row)
        columns = (
            "license_key",
            "product_key",
            "status",
            "activated_at",
            "updated_at",
            "cancelled_at",
        )
        return dict(zip(columns, row))

    def health(self) -> None:
        """Raise LicenseStoreError if the database cannot answer a simple query."""
        self._execute("SELECT 1", fetch="one")
