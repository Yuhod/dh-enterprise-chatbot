from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
import json
import logging
from typing import Any, Iterator, Sequence

from .config import settings


logger = logging.getLogger("dh.ai_query")


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


class Database:
    """Small DB adapter. psycopg is imported lazily so pure unit tests stay light."""

    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn or settings.db_dsn

    @contextmanager
    def connection(self) -> Iterator[Any]:
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(
                    "SELECT set_config('statement_timeout', %s, true)",
                    (str(settings.query_timeout_ms),),
                )
            yield conn

    def query(self, sql: str, params: Sequence[Any] | None = None) -> list[dict[str, Any]]:
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params or ())
                rows = cur.fetchmany(settings.max_rows)
                return [
                    {key: _json_value(value) for key, value in dict(row).items()}
                    for row in rows
                ]

    def log(
        self,
        *,
        user_id: str,
        question: str,
        tool_name: str | None,
        status: str,
        duration_ms: int,
        row_count: int,
        generated_sql: str | None = None,
        error_message: str | None = None,
    ) -> None:
        logger.info(
            json.dumps(
                {
                    "user_id": user_id,
                    "question": question,
                    "generated_sql": generated_sql,
                    "tool_name": tool_name,
                    "status": status,
                    "duration_ms": duration_ms,
                    "row_count": row_count,
                    "error_message": error_message,
                },
                ensure_ascii=False,
            )
        )
