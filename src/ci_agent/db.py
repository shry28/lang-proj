"""Database helpers: LangGraph checkpointer + idempotent job/action ledger.

Supports:
- PostgreSQL (`postgresql://...`) via `PostgresSaver` (for real durability / Docker Compose / prod).
- SQLite (`sqlite:///...`) via `SqliteSaver` (for zero-Docker local learning and fast pytest runs).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver

from ci_agent.config import Settings, get_settings


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _sqlite_path_from_url(database_url: str) -> str:
    if database_url == "sqlite:///:memory:":
        return ":memory:"
    raw = database_url.removeprefix("sqlite:///")
    path = Path(raw)
    if str(path.parent) not in ("", "."):
        path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def _init_sqlite_ledger(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jobs (
            thread_id TEXT PRIMARY KEY,
            repo TEXT NOT NULL,
            run_id TEXT NOT NULL,
            attempt INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'queued',
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS action_ledger (
            idempotency_key TEXT PRIMARY KEY,
            thread_id TEXT NOT NULL,
            action_type TEXT NOT NULL,
            result_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.commit()


def _init_postgres_ledger(conn: Any) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                thread_id TEXT PRIMARY KEY,
                repo TEXT NOT NULL,
                run_id TEXT NOT NULL,
                attempt INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'queued',
                payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS action_ledger (
                idempotency_key TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                action_type TEXT NOT NULL,
                result_json JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
    conn.commit()


@contextmanager
def open_checkpointer(
    settings: Settings | None = None,
) -> Iterator[BaseCheckpointSaver[Any]]:
    """Open and initialize the configured LangGraph checkpointer."""
    cfg = settings or get_settings()
    if cfg.is_postgres:
        import psycopg
        from langgraph.checkpoint.postgres import PostgresSaver

        with psycopg.connect(cfg.database_url, autocommit=True) as conn:
            checkpointer = PostgresSaver(conn)
            checkpointer.setup()
            yield checkpointer
    else:
        from langgraph.checkpoint.sqlite import SqliteSaver

        db_path = _sqlite_path_from_url(cfg.database_url)
        conn = sqlite3.connect(db_path, check_same_thread=False)
        try:
            checkpointer = SqliteSaver(conn)
            checkpointer.setup()
            yield checkpointer
        finally:
            conn.close()


class LedgerStore:
    """Tracks job lifecycle and prevents duplicate side effects via idempotency keys."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._init_schema()

    def _connect_sqlite(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            _sqlite_path_from_url(self.settings.database_url),
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        if self.settings.is_postgres:
            import psycopg

            with psycopg.connect(self.settings.database_url) as conn:
                _init_postgres_ledger(conn)
        else:
            with closing(self._connect_sqlite()) as conn:
                _init_sqlite_ledger(conn)

    def upsert_job(
        self,
        thread_id: str,
        repo: str,
        run_id: str,
        attempt: int = 1,
        status: str = "queued",
        payload: dict[str, Any] | None = None,
    ) -> None:
        now = _utc_now()
        payload_dict = payload or {}
        if self.settings.is_postgres:
            import psycopg

            with psycopg.connect(self.settings.database_url) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO jobs (thread_id, repo, run_id, attempt, status, payload_json, created_at, updated_at)
                        VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s)
                        ON CONFLICT (thread_id) DO UPDATE SET
                            status = EXCLUDED.status,
                            payload_json = EXCLUDED.payload_json,
                            updated_at = EXCLUDED.updated_at
                        """,
                        (
                            thread_id,
                            repo,
                            run_id,
                            attempt,
                            status,
                            json.dumps(payload_dict),
                            now,
                            now,
                        ),
                    )
                conn.commit()
        else:
            with closing(self._connect_sqlite()) as conn:
                conn.execute(
                    """
                    INSERT INTO jobs (thread_id, repo, run_id, attempt, status, payload_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(thread_id) DO UPDATE SET
                        status = excluded.status,
                        payload_json = excluded.payload_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        thread_id,
                        repo,
                        run_id,
                        attempt,
                        status,
                        json.dumps(payload_dict),
                        now,
                        now,
                    ),
                )
                conn.commit()

    def update_job_status(self, thread_id: str, status: str) -> None:
        now = _utc_now()
        if self.settings.is_postgres:
            import psycopg

            with psycopg.connect(self.settings.database_url) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE jobs SET status = %s, updated_at = %s WHERE thread_id = %s",
                        (status, now, thread_id),
                    )
                conn.commit()
        else:
            with closing(self._connect_sqlite()) as conn:
                conn.execute(
                    "UPDATE jobs SET status = ?, updated_at = ? WHERE thread_id = ?",
                    (status, now, thread_id),
                )
                conn.commit()

    def list_jobs(self, statuses: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        if self.settings.is_postgres:
            import psycopg
            from psycopg.rows import dict_row

            with psycopg.connect(self.settings.database_url, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    if statuses:
                        cur.execute(
                            "SELECT * FROM jobs WHERE status = ANY(%s) ORDER BY updated_at DESC",
                            (list(statuses),),
                        )
                    else:
                        cur.execute("SELECT * FROM jobs ORDER BY updated_at DESC")
                    rows = list(cur.fetchall())
                    for r in rows:
                        if isinstance(r.get("created_at"), datetime):
                            r["created_at"] = r["created_at"].isoformat()
                        if isinstance(r.get("updated_at"), datetime):
                            r["updated_at"] = r["updated_at"].isoformat()
                    return rows
        else:
            with closing(self._connect_sqlite()) as conn:
                if statuses:
                    placeholders = ",".join("?" for _ in statuses)
                    cur = conn.execute(
                        f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY updated_at DESC",
                        statuses,
                    )
                else:
                    cur = conn.execute("SELECT * FROM jobs ORDER BY updated_at DESC")
                rows = []
                for row in cur.fetchall():
                    item = dict(row)
                    item["payload_json"] = json.loads(item["payload_json"])
                    rows.append(item)
                return rows

    def get_action(self, idempotency_key: str) -> dict[str, Any] | None:
        if self.settings.is_postgres:
            import psycopg
            from psycopg.rows import dict_row

            with psycopg.connect(self.settings.database_url, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT result_json FROM action_ledger WHERE idempotency_key = %s",
                        (idempotency_key,),
                    )
                    row = cur.fetchone()
                    return row["result_json"] if row else None
        else:
            with closing(self._connect_sqlite()) as conn:
                cur = conn.execute(
                    "SELECT result_json FROM action_ledger WHERE idempotency_key = ?",
                    (idempotency_key,),
                )
                row = cur.fetchone()
                return json.loads(row["result_json"]) if row else None

    def record_action(
        self,
        idempotency_key: str,
        thread_id: str,
        action_type: str,
        result: dict[str, Any],
    ) -> None:
        now = _utc_now()
        if self.settings.is_postgres:
            import psycopg

            with psycopg.connect(self.settings.database_url) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO action_ledger (idempotency_key, thread_id, action_type, result_json, created_at)
                        VALUES (%s, %s, %s, %s::jsonb, %s)
                        ON CONFLICT (idempotency_key) DO NOTHING
                        """,
                        (idempotency_key, thread_id, action_type, json.dumps(result), now),
                    )
                conn.commit()
        else:
            with closing(self._connect_sqlite()) as conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO action_ledger (idempotency_key, thread_id, action_type, result_json, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (idempotency_key, thread_id, action_type, json.dumps(result), now),
                )
                conn.commit()
