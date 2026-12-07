from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from rag.ingest import build_index
from rag.retriever import HybridRetriever
from semantic.query_compiler import MartQueryCompiler
from semantic.warehouse_query_compiler import WarehouseQueryCompiler

from .db import Database
from .metadata_runtime import get_metadata_root, metadata_paths


logger = logging.getLogger("dh.schema_sync")

SYSTEM_SCHEMAS = {"information_schema", "pg_catalog", "pg_toast"}
GENERATED_REL_START = "<!-- schema-sync:relationships:start -->"
GENERATED_REL_END = "<!-- schema-sync:relationships:end -->"
GENERATED_MODEL_START = "<!-- schema-sync:model:start -->"
GENERATED_MODEL_END = "<!-- schema-sync:model:end -->"

SQL_IDENTIFIER = r'(?:"(?:[^"]|"")*"|[a-zA-Z_][\w$]*)'
RELATION_REF_RE = re.compile(
    rf"(?P<prefix>^|\bFROM\b|\bJOIN\b)\s*"
    rf"(?P<schema>{SQL_IDENTIFIER})\s*\.\s*(?P<table>{SQL_IDENTIFIER})"
    rf"(?:\s+(?:AS\s+)?(?P<alias>{SQL_IDENTIFIER}))?",
    re.IGNORECASE,
)
ALIAS_COLUMN_RE = re.compile(
    rf"(?P<alias>{SQL_IDENTIFIER})\s*\.\s*(?P<column>{SQL_IDENTIFIER})",
    re.IGNORECASE,
)
JOIN_EQUALITY_RE = re.compile(
    rf"(?P<left_alias>{SQL_IDENTIFIER})\s*\.\s*(?P<left_column>{SQL_IDENTIFIER})\s*=\s*"
    rf"(?P<right_alias>{SQL_IDENTIFIER})\s*\.\s*(?P<right_column>{SQL_IDENTIFIER})",
    re.IGNORECASE,
)

# Tokens that may legally follow an unaliased relation. The previous parser
# treated e.g. GROUP in ``FROM dw.fact GROUP BY`` as an alias and, more
# importantly, ignored the leading relation because warehouse ``from_sql``
# fragments intentionally omit the outer FROM keyword.
SQL_ALIAS_STOP_WORDS = {
    "all",
    "and",
    "as",
    "cross",
    "except",
    "fetch",
    "for",
    "full",
    "group",
    "having",
    "inner",
    "intersect",
    "join",
    "left",
    "limit",
    "offset",
    "on",
    "order",
    "outer",
    "qualify",
    "right",
    "union",
    "using",
    "where",
    "window",
}


class SchemaSyncError(RuntimeError):
    pass


class RelationshipValidationError(SchemaSyncError):
    pass


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


def _atomic_write_json(path: Path, payload: Any) -> None:
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _mask_sql_literals(value: str) -> str:
    """Mask comments and string literals while preserving character offsets."""

    patterns = (
        re.compile(r"'(?:''|[^'])*'", re.DOTALL),
        re.compile(r"--[^\n]*(?:\n|$)"),
        re.compile(r"/\*.*?\*/", re.DOTALL),
    )
    masked = value
    for pattern in patterns:
        masked = pattern.sub(lambda match: " " * len(match.group(0)), masked)
    return masked


def _decode_sql_identifier(value: str | None) -> str:
    token = str(value or "")
    if token.startswith('"') and token.endswith('"'):
        return token[1:-1].replace('""', '"')
    # PostgreSQL folds unquoted identifiers to lower case.
    return token.lower()


def _render_sql_identifier(value: str) -> str:
    """Render a physical PostgreSQL identifier safely in governed SQL."""

    if re.fullmatch(r"[a-z_][a-z0-9_$]*", value) and value.lower() not in SQL_ALIAS_STOP_WORDS:
        return value
    return '"' + value.replace('"', '""') + '"'


def _quote_sql_identifier(value: str) -> str:
    """Always quote DB-scanned identifiers used in newly generated SQL."""

    return '"' + str(value).replace('"', '""') + '"'


def _relation_refs(value: str) -> list[dict[str, Any]]:
    masked = _mask_sql_literals(value)
    refs: list[dict[str, Any]] = []
    for match in RELATION_REF_RE.finditer(masked):
        schema = _decode_sql_identifier(match.group("schema"))
        table = _decode_sql_identifier(match.group("table"))
        alias_token = match.group("alias")
        alias = _decode_sql_identifier(alias_token) if alias_token else table
        if (
            alias_token
            and not alias_token.startswith('"')
            and alias.lower() in SQL_ALIAS_STOP_WORDS
        ):
            alias = table
        refs.append(
            {
                "schema": schema,
                "table": table,
                "alias": alias,
                "prefix": str(match.group("prefix") or "").upper(),
                "position": match.start(),
                "qualified_start": match.start("schema"),
                "qualified_end": match.end("table"),
            }
        )
    return refs


def _qualified_column_refs(value: str) -> list[dict[str, Any]]:
    masked = _mask_sql_literals(value)
    return [
        {
            "alias": _decode_sql_identifier(match.group("alias")),
            "column": _decode_sql_identifier(match.group("column")),
            "start": match.start(),
            "end": match.end(),
        }
        for match in ALIAS_COLUMN_RE.finditer(masked)
    ]


def _join_equalities(value: str) -> list[dict[str, Any]]:
    masked = _mask_sql_literals(value)
    return [
        {
            "left_alias": _decode_sql_identifier(match.group("left_alias")),
            "left_column": _decode_sql_identifier(match.group("left_column")),
            "right_alias": _decode_sql_identifier(match.group("right_alias")),
            "right_column": _decode_sql_identifier(match.group("right_column")),
            "start": match.start(),
            "end": match.end(),
        }
        for match in JOIN_EQUALITY_RE.finditer(masked)
    ]


def _snapshot_fingerprint(snapshot: dict[str, Any]) -> str:
    canonical = {
        "database": snapshot.get("database"),
        "schemas": snapshot.get("schemas") or [],
        "tables": snapshot.get("tables") or [],
    }
    encoded = json.dumps(
        canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def normalize_pg_type(value: str | None) -> str:
    """Normalize PostgreSQL display synonyms so varchar != character varying noise disappears."""

    text = " ".join(str(value or "").strip().lower().split())
    replacements = (
        (r"^character varying", "varchar"),
        (r"^character\b", "char"),
        (r"^timestamp without time zone", "timestamp"),
        (r"^timestamp with time zone", "timestamptz"),
        (r"^time without time zone", "time"),
        (r"^time with time zone", "timetz"),
        (r"^double precision$", "float8"),
        (r"^real$", "float4"),
        (r"^integer$", "int4"),
        (r"^bigint$", "int8"),
        (r"^smallint$", "int2"),
        (r"^boolean$", "bool"),
        (r"^decimal", "numeric"),
    )
    for pattern, replacement in replacements:
        text = re.sub(pattern, replacement, text)
    return text


def type_family(value: str | None) -> str:
    normalized = normalize_pg_type(value)
    if normalized.startswith(("varchar", "char", "text", "citext")):
        return "text"
    if normalized.startswith(("int2", "int4", "int8", "numeric", "float4", "float8", "money")):
        return "numeric"
    if normalized.startswith(("date", "timestamp", "timestamptz")):
        return "date_time"
    if normalized.startswith(("time", "timetz")):
        return "time"
    if normalized.startswith("bool"):
        return "boolean"
    if normalized.startswith(("uuid",)):
        return "uuid"
    return normalized.split("(", 1)[0]


def are_types_compatible(left: str | None, right: str | None) -> bool:
    return bool(type_family(left)) and type_family(left) == type_family(right)


def semantic_type(value: str | None) -> str:
    family = type_family(value)
    if family == "numeric":
        return "number"
    if family in {"date_time", "time"}:
        return "date"
    if family == "boolean":
        return "boolean"
    return "string"


def _table_key(schema: str, table: str) -> str:
    return f"{schema}.{table}"


def _column_key(schema: str, table: str, column: str) -> str:
    return f"{schema}.{table}.{column}"


def _safe_metadata_name(value: str, *, prefix: str = "field") -> str:
    """Return a stable SQL-safe logical name without inventing semantics."""

    token = re.sub(r"[^a-zA-Z0-9_]+", "_", str(value)).strip("_").lower()
    if not token:
        token = hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:10]
    if not re.match(r"[a-zA-Z_]", token):
        token = f"{prefix}_{token}"
    return token


def _physical_dataset_base_name(schema: str, table: str) -> str:
    return f"Physical__{_safe_metadata_name(schema)}__{_safe_metadata_name(table)}"


def _relationship_dataset_base_name(
    source_table: str, target_table: str, relationship_id: str
) -> str:
    return (
        f"Relationship__{_safe_metadata_name(source_table)}"
        f"__{_safe_metadata_name(target_table)}__{relationship_id[:8]}"
    )


def _object_map(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        _table_key(item["schema"], item["name"]): item
        for item in snapshot.get("tables", [])
    }


def _column_names(table: dict[str, Any]) -> set[str]:
    return {str(item["name"]) for item in table.get("columns", [])}


def _column_map(table: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(item["name"]): item for item in table.get("columns", [])}


def _constraint_signature(items: Iterable[dict[str, Any]]) -> set[tuple[Any, ...]]:
    result: set[tuple[Any, ...]] = set()
    for item in items:
        result.add(
            (
                tuple(item.get("columns") or []),
                item.get("referenced_schema"),
                item.get("referenced_table"),
                tuple(item.get("referenced_columns") or []),
            )
        )
    return result


def _relationship_id(
    dataset: str,
    left_schema: str,
    left_table: str,
    left_column: str,
    right_schema: str,
    right_table: str,
    right_column: str,
) -> str:
    raw = "|".join(
        (
            dataset,
            left_schema,
            left_table,
            left_column,
            right_schema,
            right_table,
            right_column,
        )
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def extract_warehouse_relationships(payload: dict[str, Any]) -> list[dict[str, Any]]:
    relationships: list[dict[str, Any]] = []
    for dataset in payload.get("datasets", []):
        # These JOINs are executable, but their review lifecycle is governed by
        # admin_confirmed_relationships. Treating them as authored JOINs would
        # duplicate them in Admin UI and make a manual edit replace the derived
        # dataset instead of the persisted approval.
        if dataset.get("origin") == "schema_sync_relationship":
            continue
        dataset_name = str(dataset.get("name") or "")
        from_sql = str(dataset.get("from_sql") or "")
        refs = _relation_refs(from_sql)

        def resolve(alias: str, position: int) -> dict[str, Any] | None:
            candidates = [
                item
                for item in refs
                if item["alias"] == alias and item["position"] <= position
            ]
            return max(candidates, key=lambda item: item["position"], default=None)

        seen: set[str] = set()
        for equality in _join_equalities(from_sql):
            left_alias = equality["left_alias"]
            left_column = equality["left_column"]
            right_alias = equality["right_alias"]
            right_column = equality["right_column"]
            left = resolve(left_alias, equality["start"])
            right = resolve(right_alias, equality["start"])
            if left is None or right is None:
                continue
            rel_id = _relationship_id(
                dataset_name,
                left["schema"],
                left["table"],
                left_column,
                right["schema"],
                right["table"],
                right_column,
            )
            if rel_id in seen:
                continue
            seen.add(rel_id)

            # A warehouse from_sql fragment starts with the source relation and
            # adds a target relation with JOIN. SQL authors often write the
            # equality as target.pk = source.fk, so syntax order alone is not a
            # valid business source/target direction.
            joined_refs = [
                item
                for item in refs
                if item["prefix"] == "JOIN" and item["position"] <= equality["start"]
            ]
            nearest_join = max(
                joined_refs, key=lambda item: item["position"], default=None
            )
            source_side = "left"
            if nearest_join and nearest_join["alias"] == left_alias:
                source_side = "right"
            elif nearest_join and nearest_join["alias"] == right_alias:
                source_side = "left"
            source_ref, target_ref = (
                (left, right) if source_side == "left" else (right, left)
            )
            source_column, target_column = (
                (left_column, right_column)
                if source_side == "left"
                else (right_column, left_column)
            )
            relationships.append(
                {
                    "id": rel_id,
                    "dataset": dataset_name,
                    "left_alias": left_alias,
                    "left_schema": left["schema"],
                    "left_table": left["table"],
                    "left_column": left_column,
                    "right_alias": right_alias,
                    "right_schema": right["schema"],
                    "right_table": right["table"],
                    "right_column": right_column,
                    "condition": f"{left_alias}.{left_column} = {right_alias}.{right_column}",
                    "source_side": source_side,
                    "source_schema": source_ref["schema"],
                    "source_table": source_ref["table"],
                    "source_column": source_column,
                    "target_schema": target_ref["schema"],
                    "target_table": target_ref["table"],
                    "target_column": target_column,
                }
            )
    return relationships


def classify_relationship_metrics(
    *,
    datatype_compatible: bool,
    source_rows: int,
    source_non_null: int,
    matched_rows: int,
    target_non_null: int,
    target_distinct: int,
    joined_rows: int,
) -> dict[str, Any]:
    match_rate = round(100.0 * matched_rows / source_non_null, 2) if source_non_null else 0.0
    uniqueness = round(100.0 * target_distinct / target_non_null, 2) if target_non_null else 0.0
    explosion = round(joined_rows / source_rows, 4) if source_rows else 1.0

    checks: list[dict[str, Any]] = []
    checks.append(
        {
            "code": "datatype",
            "label": "Kiểu dữ liệu tương thích",
            "status": "pass" if datatype_compatible else "error",
            "value": datatype_compatible,
        }
    )

    match_status = "pass" if match_rate >= 95.0 else "warning" if match_rate >= 50.0 else "error"
    checks.append(
        {
            "code": "match_rate",
            "label": "Tỷ lệ dữ liệu source tìm được target",
            "status": match_status,
            "value": match_rate,
            "display": f"{match_rate:.2f}%",
        }
    )

    unique_status = "pass" if uniqueness >= 99.9 else "warning" if uniqueness >= 99.0 else "error"
    checks.append(
        {
            "code": "target_uniqueness",
            "label": "Target key không duplicate nghiêm trọng",
            "status": unique_status,
            "value": uniqueness,
            "display": f"{uniqueness:.2f}% unique",
        }
    )

    explosion_status = "pass" if explosion <= 1.05 else "warning" if explosion <= 1.10 else "error"
    checks.append(
        {
            "code": "row_explosion",
            "label": "Không có row explosion",
            "status": explosion_status,
            "value": explosion,
            "display": f"x{explosion:.4f}",
        }
    )

    return {
        "match_rate_pct": match_rate,
        "target_uniqueness_pct": uniqueness,
        "row_explosion_ratio": explosion,
        "source_rows": source_rows,
        "source_non_null": source_non_null,
        "matched_rows": matched_rows,
        "target_non_null": target_non_null,
        "target_distinct": target_distinct,
        "joined_rows": joined_rows,
        "checks": checks,
        "can_confirm": all(item["status"] != "error" for item in checks),
    }


class SchemaSyncService:
    """Admin-controlled database structure synchronization for the AI metadata files."""

    def __init__(
        self,
        db: Database | None = None,
        metadata_root: str | Path | None = None,
    ) -> None:
        self._verify_live_database = db is not None
        self.db = db or Database()
        self.root = Path(metadata_root).resolve() if metadata_root else get_metadata_root()
        self.paths = metadata_paths(self.root)
        self.state_path = self.root / "schema_sync" / "state.json"
        self.backup_root = self.root / "schema_sync" / "backup"
        self.staging_root = self.root / "schema_sync" / "staging"
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ state
    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {
                "last_scan": None,
                "last_diff": None,
                "validations": {},
                "pending_relationships": [],
                "confirmed_relationships": [],
                "last_apply": None,
            }
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SchemaSyncError(f"Không thể đọc schema sync state: {exc}") from exc
        payload.setdefault("validations", {})
        payload.setdefault("pending_relationships", [])
        payload.setdefault("confirmed_relationships", [])
        return payload

    def _save_state(self, state: dict[str, Any]) -> None:
        try:
            _atomic_write_json(self.state_path, state)
        except OSError as exc:
            raise SchemaSyncError(f"Không thể lưu schema sync state: {exc}") from exc

    def _load_json(self, key: str, root: Path | None = None) -> dict[str, Any]:
        paths = metadata_paths(root or self.root)
        path = paths[key]
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SchemaSyncError(f"Không thể đọc {path.name}: {exc}") from exc

    # --------------------------------------------------------------- scanner
    @staticmethod
    def _assemble_snapshot(
        *,
        database_name: str,
        objects: list[dict[str, Any]],
        columns: list[dict[str, Any]],
        constraints: list[dict[str, Any]],
        indexes: list[dict[str, Any]],
        scanned_at: str | None = None,
    ) -> dict[str, Any]:
        table_map: dict[str, dict[str, Any]] = {}
        for row in objects:
            schema = str(row["schema_name"])
            name = str(row["object_name"])
            key = _table_key(schema, name)
            table_map[key] = {
                "schema": schema,
                "name": name,
                "object_type": str(row["object_type"]),
                "comment": row.get("table_comment") or "",
                "columns": [],
                "primary_key": None,
                "unique_constraints": [],
                "foreign_keys": [],
                "unique_indexes": [],
            }

        for row in columns:
            key = _table_key(str(row["schema_name"]), str(row["object_name"]))
            table = table_map.get(key)
            if table is None:
                continue
            table["columns"].append(
                {
                    "name": str(row["column_name"]),
                    "data_type": str(row["data_type"]),
                    "normalized_type": normalize_pg_type(str(row["data_type"])),
                    "nullable": bool(row["nullable"]),
                    "comment": row.get("column_comment") or "",
                    "ordinal_position": int(row["ordinal_position"]),
                }
            )

        for row in constraints:
            key = _table_key(str(row["schema_name"]), str(row["object_name"]))
            table = table_map.get(key)
            if table is None:
                continue
            item = {
                "name": str(row["constraint_name"]),
                "columns": list(row.get("columns") or []),
            }
            kind = str(row["constraint_type"])
            if kind == "p":
                table["primary_key"] = item
            elif kind == "u":
                table["unique_constraints"].append(item)
            elif kind == "f":
                item.update(
                    {
                        "referenced_schema": row.get("referenced_schema"),
                        "referenced_table": row.get("referenced_table"),
                        "referenced_columns": list(row.get("referenced_columns") or []),
                    }
                )
                table["foreign_keys"].append(item)

        for row in indexes:
            key = _table_key(str(row["schema_name"]), str(row["object_name"]))
            table = table_map.get(key)
            if table is None:
                continue
            table["unique_indexes"].append(
                {
                    "name": str(row["index_name"]),
                    "is_primary": bool(row.get("is_primary")),
                    "definition": str(row.get("index_definition") or ""),
                }
            )

        tables = sorted(table_map.values(), key=lambda item: (item["schema"], item["name"]))
        for table in tables:
            table["columns"] = sorted(table["columns"], key=lambda item: item["ordinal_position"])
            table["unique_constraints"] = sorted(table["unique_constraints"], key=lambda item: item["name"])
            table["foreign_keys"] = sorted(table["foreign_keys"], key=lambda item: item["name"])
            table["unique_indexes"] = sorted(table["unique_indexes"], key=lambda item: item["name"])

        schemas = sorted({item["schema"] for item in tables})
        return {
            "scanned_at": scanned_at or _now_iso(),
            "database": database_name,
            "schemas": schemas,
            "counts": {
                "schemas": len(schemas),
                "objects": len(tables),
                "tables": sum(item["object_type"] in {"table", "partitioned_table", "foreign_table"} for item in tables),
                "views": sum(item["object_type"] in {"view", "materialized_view"} for item in tables),
                "columns": sum(len(item["columns"]) for item in tables),
            },
            "tables": tables,
        }

    def _read_database_snapshot(self) -> dict[str, Any]:
        object_sql = """
            SELECT
                n.nspname AS schema_name,
                c.relname AS object_name,
                CASE c.relkind
                    WHEN 'r' THEN 'table'
                    WHEN 'p' THEN 'partitioned_table'
                    WHEN 'v' THEN 'view'
                    WHEN 'm' THEN 'materialized_view'
                    WHEN 'f' THEN 'foreign_table'
                END AS object_type,
                pg_catalog.obj_description(c.oid, 'pg_class') AS table_comment
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            JOIN information_schema.schemata s ON s.schema_name = n.nspname
            WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
              AND n.nspname NOT LIKE 'pg_%'
              AND n.nspname <> 'information_schema'
            ORDER BY n.nspname, c.relname
        """
        column_sql = """
            SELECT
                n.nspname AS schema_name,
                c.relname AS object_name,
                a.attname AS column_name,
                pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
                NOT a.attnotnull AS nullable,
                pg_catalog.col_description(c.oid, a.attnum) AS column_comment,
                a.attnum AS ordinal_position
            FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
              AND a.attnum > 0
              AND NOT a.attisdropped
              AND n.nspname NOT LIKE 'pg_%'
              AND n.nspname <> 'information_schema'
            ORDER BY n.nspname, c.relname, a.attnum
        """
        constraint_sql = """
            SELECT
                n.nspname AS schema_name,
                c.relname AS object_name,
                con.conname AS constraint_name,
                con.contype AS constraint_type,
                ARRAY(
                    SELECT a.attname
                    FROM unnest(con.conkey) WITH ORDINALITY AS ck(attnum, ord)
                    JOIN pg_catalog.pg_attribute a
                      ON a.attrelid = con.conrelid AND a.attnum = ck.attnum
                    ORDER BY ck.ord
                ) AS columns,
                rn.nspname AS referenced_schema,
                rc.relname AS referenced_table,
                CASE WHEN con.contype = 'f' THEN ARRAY(
                    SELECT a.attname
                    FROM unnest(con.confkey) WITH ORDINALITY AS fk(attnum, ord)
                    JOIN pg_catalog.pg_attribute a
                      ON a.attrelid = con.confrelid AND a.attnum = fk.attnum
                    ORDER BY fk.ord
                ) ELSE ARRAY[]::text[] END AS referenced_columns
            FROM pg_catalog.pg_constraint con
            JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_catalog.pg_class rc ON rc.oid = con.confrelid
            LEFT JOIN pg_catalog.pg_namespace rn ON rn.oid = rc.relnamespace
            WHERE con.contype IN ('p', 'u', 'f')
              AND n.nspname NOT LIKE 'pg_%'
              AND n.nspname <> 'information_schema'
            ORDER BY n.nspname, c.relname, con.conname
        """
        index_sql = """
            SELECT
                n.nspname AS schema_name,
                c.relname AS object_name,
                i.relname AS index_name,
                ix.indisprimary AS is_primary,
                pg_catalog.pg_get_indexdef(ix.indexrelid) AS index_definition
            FROM pg_catalog.pg_index ix
            JOIN pg_catalog.pg_class c ON c.oid = ix.indrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_class i ON i.oid = ix.indexrelid
            WHERE ix.indisunique
              AND n.nspname NOT LIKE 'pg_%'
              AND n.nspname <> 'information_schema'
            ORDER BY n.nspname, c.relname, i.relname
        """

        try:
            with self.db.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT current_database() AS database")
                    database_name = str(cur.fetchone()["database"])
                    cur.execute(object_sql)
                    objects = [dict(row) for row in cur.fetchall()]
                    cur.execute(column_sql)
                    columns = [dict(row) for row in cur.fetchall()]
                    cur.execute(constraint_sql)
                    constraints = [dict(row) for row in cur.fetchall()]
                    cur.execute(index_sql)
                    indexes = [dict(row) for row in cur.fetchall()]
        except Exception as exc:
            logger.exception("Schema scan failed")
            raise SchemaSyncError(f"Scan Database thất bại: {exc}") from exc

        snapshot = self._assemble_snapshot(
            database_name=database_name,
            objects=objects,
            columns=columns,
            constraints=constraints,
            indexes=indexes,
        )
        snapshot["fingerprint"] = _snapshot_fingerprint(snapshot)
        return snapshot

    def scan_database_schema(self) -> dict[str, Any]:
        snapshot = self._read_database_snapshot()
        manifest = self._load_json("schema_manifest")
        warehouse = self._load_json("warehouse_model")
        state = self._load_state()
        confirmed_relationships = state.get("confirmed_relationships") or warehouse.get(
            "admin_confirmed_relationships"
        ) or []
        diff = self.compare_schema(
            snapshot,
            manifest=manifest,
            warehouse=warehouse,
            confirmed_relationships=confirmed_relationships,
        )

        state["last_scan"] = snapshot
        state["last_diff"] = diff
        state["validations"] = {}
        state["pending_relationships"] = []
        state["confirmed_relationships"] = confirmed_relationships
        self._save_state(state)
        return self.get_changes()

    # ------------------------------------------------------------------- diff
    @staticmethod
    def _manifest_tables(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for table in manifest.get("tables", []):
            schema = str(table.get("schema") or "")
            name = str(table.get("physical_name") or "")
            if schema and name:
                result[_table_key(schema, name)] = table
        return result

    @staticmethod
    def _change(
        *,
        action: str,
        category: str,
        object_name: str,
        detail: str,
        severity: str = "info",
        relationship: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        raw = f"{action}|{category}|{object_name}|{detail}"
        payload = {
            "id": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16],
            "action": action,
            "category": category,
            "object": object_name,
            "detail": detail,
            "severity": severity,
        }
        if relationship is not None:
            payload["relationship"] = relationship
        return payload

    def compare_schema(
        self,
        snapshot: dict[str, Any],
        *,
        manifest: dict[str, Any] | None = None,
        warehouse: dict[str, Any] | None = None,
        confirmed_relationships: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        manifest = manifest or self._load_json("schema_manifest")
        warehouse = warehouse or self._load_json("warehouse_model")
        current = _object_map(snapshot)
        baseline = self._manifest_tables(manifest)
        changes: list[dict[str, Any]] = []

        baseline_schemas = set(manifest.get("policy", {}).get("database_schemas") or [])
        current_schemas = set(snapshot.get("schemas") or [])
        for schema in sorted(current_schemas - baseline_schemas):
            changes.append(
                self._change(
                    action="added",
                    category="schema",
                    object_name=schema,
                    detail=f"Schema mới: {schema}",
                )
            )
        for schema in sorted(baseline_schemas - current_schemas):
            changes.append(
                self._change(
                    action="removed",
                    category="schema",
                    object_name=schema,
                    detail=f"Schema không còn tồn tại: {schema}",
                    severity="warning",
                )
            )

        for key in sorted(current.keys() - baseline.keys()):
            obj = current[key]
            changes.append(
                self._change(
                    action="added",
                    category="table",
                    object_name=key,
                    detail=f"{obj['object_type']} mới với {len(obj['columns'])} cột",
                )
            )
        for key in sorted(baseline.keys() - current.keys()):
            changes.append(
                self._change(
                    action="removed",
                    category="table",
                    object_name=key,
                    detail="Object đã bị xóa hoặc không còn visible với database reader",
                    severity="warning",
                )
            )

        for key in sorted(current.keys() & baseline.keys()):
            new_table = current[key]
            old_table = baseline[key]
            if (
                "object_type" in old_table
                and old_table.get("object_type") != new_table.get("object_type")
            ):
                changes.append(
                    self._change(
                        action="changed",
                        category="object_type",
                        object_name=key,
                        detail=(
                            f"Object type: {old_table.get('object_type')} → "
                            f"{new_table.get('object_type')}"
                        ),
                        severity="warning",
                    )
                )
            if (
                "database_comment" in old_table
                and str(old_table.get("database_comment") or "")
                != str(new_table.get("comment") or "")
            ):
                changes.append(
                    self._change(
                        action="changed",
                        category="table_comment",
                        object_name=key,
                        detail="Table comment đã thay đổi",
                    )
                )
            new_columns = {item["name"]: item for item in new_table.get("columns", [])}
            old_columns = {
                str(item.get("physical_name")): item
                for item in old_table.get("columns", [])
                if item.get("physical_name")
            }
            for column in sorted(new_columns.keys() - old_columns.keys()):
                changes.append(
                    self._change(
                        action="added",
                        category="column",
                        object_name=f"{key}.{column}",
                        detail=f"Column mới ({new_columns[column]['data_type']})",
                    )
                )
            for column in sorted(old_columns.keys() - new_columns.keys()):
                changes.append(
                    self._change(
                        action="removed",
                        category="column",
                        object_name=f"{key}.{column}",
                        detail="Column đã bị xóa",
                        severity="warning",
                    )
                )
            for column in sorted(new_columns.keys() & old_columns.keys()):
                old_type = normalize_pg_type(str(old_columns[column].get("pg_type") or ""))
                new_type = normalize_pg_type(str(new_columns[column].get("data_type") or ""))
                if old_type and new_type and old_type != new_type:
                    changes.append(
                        self._change(
                            action="changed",
                            category="datatype",
                            object_name=f"{key}.{column}",
                            detail=f"Datatype: {old_columns[column].get('pg_type')} → {new_columns[column]['data_type']}",
                            severity="warning",
                        )
                    )
                old_nullable = old_columns[column].get("nullable")
                if old_nullable is not None and bool(old_nullable) != bool(new_columns[column]["nullable"]):
                    changes.append(
                        self._change(
                            action="changed",
                            category="nullable",
                            object_name=f"{key}.{column}",
                            detail=f"Nullable: {bool(old_nullable)} → {bool(new_columns[column]['nullable'])}",
                        )
                    )
                if (
                    "database_comment" in old_columns[column]
                    and str(old_columns[column].get("database_comment") or "")
                    != str(new_columns[column].get("comment") or "")
                ):
                    changes.append(
                        self._change(
                            action="changed",
                            category="column_comment",
                            object_name=f"{key}.{column}",
                            detail="Column comment đã thay đổi",
                        )
                    )

            # Constraint diff only becomes authoritative after the first Admin Apply.
            if "primary_key" in old_table:
                old_pk = old_table.get("primary_key") or None
                new_pk = new_table.get("primary_key") or None
                old_cols = tuple((old_pk or {}).get("columns") or [])
                new_cols = tuple((new_pk or {}).get("columns") or [])
                if old_cols != new_cols:
                    changes.append(
                        self._change(
                            action="changed",
                            category="primary_key",
                            object_name=key,
                            detail=f"Primary Key: {list(old_cols)} → {list(new_cols)}",
                            severity="warning",
                        )
                    )
            if "foreign_keys" in old_table:
                old_fk = _constraint_signature(old_table.get("foreign_keys") or [])
                new_fk = _constraint_signature(new_table.get("foreign_keys") or [])
                if old_fk != new_fk:
                    changes.append(
                        self._change(
                            action="changed",
                            category="foreign_key",
                            object_name=key,
                            detail="Foreign Key đã thay đổi",
                            severity="warning",
                        )
                    )
            if "unique_constraints" in old_table:
                old_unique = _constraint_signature(
                    old_table.get("unique_constraints") or []
                )
                new_unique = _constraint_signature(
                    new_table.get("unique_constraints") or []
                )
                if old_unique != new_unique:
                    changes.append(
                        self._change(
                            action="changed",
                            category="unique_constraint",
                            object_name=key,
                            detail="Unique constraint đã thay đổi",
                            severity="warning",
                        )
                    )

        # A removed FK signature invalidates a governed JOIN that used those
        # endpoints even when legacy columns remain present and type-compatible.
        # PostgreSQL retaining the old columns is not evidence that the old
        # business relationship is still authoritative.
        removed_fk_endpoints: set[tuple[str, str, str, str, str, str]] = set()
        for key in sorted(current.keys() & baseline.keys()):
            old_table = baseline[key]
            if "foreign_keys" not in old_table:
                continue
            new_table = current[key]
            removed_signatures = _constraint_signature(
                old_table.get("foreign_keys") or []
            ) - _constraint_signature(new_table.get("foreign_keys") or [])
            for columns, ref_schema, ref_table, ref_columns in removed_signatures:
                if not ref_schema or not ref_table:
                    continue
                for source_column, target_column in zip(columns, ref_columns):
                    removed_fk_endpoints.add(
                        (
                            str(old_table.get("schema") or new_table["schema"]),
                            str(old_table.get("physical_name") or new_table["name"]),
                            str(source_column),
                            str(ref_schema),
                            str(ref_table),
                            str(target_column),
                        )
                    )

        broken_relationships: list[dict[str, Any]] = []
        for relationship in extract_warehouse_relationships(warehouse):
            left_key = _table_key(relationship["left_schema"], relationship["left_table"])
            right_key = _table_key(relationship["right_schema"], relationship["right_table"])
            left_table = current.get(left_key)
            right_table = current.get(right_key)
            left_column = (
                _column_map(left_table).get(relationship["left_column"])
                if left_table
                else None
            )
            right_column = (
                _column_map(right_table).get(relationship["right_column"])
                if right_table
                else None
            )
            endpoints_exist = bool(left_column and right_column)
            datatype_compatible = bool(
                endpoints_exist
                and are_types_compatible(
                    left_column.get("data_type"), right_column.get("data_type")
                )
            )
            endpoint = (
                relationship["source_schema"],
                relationship["source_table"],
                relationship["source_column"],
                relationship["target_schema"],
                relationship["target_table"],
                relationship["target_column"],
            )
            reverse_endpoint = (
                endpoint[3], endpoint[4], endpoint[5], endpoint[0], endpoint[1], endpoint[2]
            )
            fk_drift = endpoint in removed_fk_endpoints or reverse_endpoint in removed_fk_endpoints
            if endpoints_exist and datatype_compatible and not fk_drift:
                continue
            broken = dict(relationship)
            broken["needs_review"] = True
            if fk_drift:
                broken["reason"] = (
                    "Foreign Key dùng bởi JOIN đã thay đổi. Các column cũ còn tồn tại "
                    "nhưng relationship phải được Admin kiểm tra và xác nhận lại."
                )
                broken["drift_category"] = "foreign_key"
            elif endpoints_exist:
                broken["reason"] = (
                    "Datatype hai vế JOIN không còn tương thích: "
                    f"{left_column.get('data_type')} ↔ {right_column.get('data_type')}."
                )
            else:
                broken["reason"] = (
                    "Table hoặc column của join path không còn tồn tại trong schema scan hiện tại."
                )
            broken_relationships.append(broken)
            changes.append(
                self._change(
                    action="changed",
                    category="relationship",
                    object_name=relationship["dataset"],
                    detail=(
                        f"Join cần Admin review: "
                        f"{left_key}.{relationship['left_column']} → "
                        f"{right_key}.{relationship['right_column']}"
                    ),
                    severity="error",
                    relationship=broken,
                )
            )

        # Manual business relationships are not part of warehouse SQL, so keep
        # them in the same drift workflow from their persisted Admin-confirmed
        # metadata. Governed replacements are already represented by warehouse.
        for item in confirmed_relationships or []:
            if item.get("replaces") and (item.get("replaces") or {}).get("dataset"):
                continue
            source = item.get("source") or {}
            target = item.get("target") or {}
            left_key = _table_key(str(source.get("schema") or ""), str(source.get("table") or ""))
            right_key = _table_key(str(target.get("schema") or ""), str(target.get("table") or ""))
            left_table = current.get(left_key)
            right_table = current.get(right_key)
            left_column = (
                _column_map(left_table).get(str(source.get("column")))
                if left_table
                else None
            )
            right_column = (
                _column_map(right_table).get(str(target.get("column")))
                if right_table
                else None
            )
            endpoints_exist = bool(left_column and right_column)
            datatype_compatible = bool(
                endpoints_exist
                and are_types_compatible(
                    left_column.get("data_type"), right_column.get("data_type")
                )
            )
            if endpoints_exist and datatype_compatible:
                continue
            broken = {
                "id": item.get("id"),
                "dataset": "Business relationship",
                "kind": "manual_confirmed",
                "needs_review": True,
                "left_schema": source.get("schema"),
                "left_table": source.get("table"),
                "left_column": source.get("column"),
                "right_schema": target.get("schema"),
                "right_table": target.get("table"),
                "right_column": target.get("column"),
                "source_side": "left",
                "source_schema": source.get("schema"),
                "source_table": source.get("table"),
                "source_column": source.get("column"),
                "target_schema": target.get("schema"),
                "target_table": target.get("table"),
                "target_column": target.get("column"),
                "reason": (
                    "Relationship nghiệp vụ đã xác nhận không còn hợp lệ với schema hiện tại"
                    + (
                        " do datatype hai vế không tương thích."
                        if endpoints_exist
                        else " vì table/column không còn tồn tại."
                    )
                ),
            }
            broken_relationships.append(broken)
            changes.append(
                self._change(
                    action="changed",
                    category="relationship",
                    object_name="Business relationship",
                    detail=(
                        f"Relationship không còn hợp lệ: {left_key}.{source.get('column')} → "
                        f"{right_key}.{target.get('column')}"
                    ),
                    severity="error",
                    relationship=broken,
                )
            )

        counts: dict[str, int] = {}
        for item in changes:
            counts[item["category"]] = counts.get(item["category"], 0) + 1
        return {
            "scanned_at": snapshot.get("scanned_at"),
            "change_count": len(changes),
            "counts_by_category": counts,
            "changes": changes,
            "broken_relationships": broken_relationships,
        }

    def get_changes(self) -> dict[str, Any]:
        state = self._load_state()
        snapshot = state.get("last_scan")
        diff = state.get("last_diff")
        if snapshot and not diff:
            diff = self.compare_schema(
                snapshot, confirmed_relationships=state.get("confirmed_relationships") or []
            )
        pending = state.get("pending_relationships") or []
        broken = (diff or {}).get("broken_relationships") or []
        replaced_ids = {
            item.get("replaces_relationship_id")
            for item in pending
            if item.get("replaces_relationship_id")
        }
        unresolved = [item for item in broken if item.get("id") not in replaced_ids]
        warehouse: dict[str, Any] = {}
        try:
            warehouse = self._load_json("warehouse_model")
            governed_relationships = extract_warehouse_relationships(warehouse)
        except SchemaSyncError:
            governed_relationships = []
        confirmed = state.get("confirmed_relationships") or warehouse.get(
            "admin_confirmed_relationships"
        ) or []
        managed_relationships = list(governed_relationships)
        for item in confirmed:
            old = item.get("replaces") or {}
            if old.get("dataset"):
                # The current governed relation is already included above.
                continue
            source = item.get("source") or {}
            target = item.get("target") or {}
            managed_relationships.append(
                {
                    "id": item.get("id"),
                    "dataset": "Business relationship",
                    "kind": "manual_confirmed",
                    "left_schema": source.get("schema"),
                    "left_table": source.get("table"),
                    "left_column": source.get("column"),
                    "right_schema": target.get("schema"),
                    "right_table": target.get("table"),
                    "right_column": target.get("column"),
                    "source_side": "left",
                    "source_schema": source.get("schema"),
                    "source_table": source.get("table"),
                    "source_column": source.get("column"),
                    "target_schema": target.get("schema"),
                    "target_table": target.get("table"),
                    "target_column": target.get("column"),
                }
            )
        metadata_impact: dict[str, Any] | None = None
        if snapshot and warehouse:
            try:
                metadata_impact = self._preview_metadata_impact(
                    snapshot,
                    manifest=self._load_json("schema_manifest"),
                    semantic=self._load_json("semantic_model"),
                    warehouse=warehouse,
                    pending=pending,
                )
            except SchemaSyncError as exc:
                metadata_impact = {"error": str(exc)}
        return {
            "last_scan": snapshot,
            "diff": diff,
            "pending_relationships": pending,
            "confirmed_relationships": confirmed,
            "managed_relationships": managed_relationships,
            "unresolved_relationships": unresolved,
            "metadata_impact": metadata_impact,
            "can_apply": bool(snapshot)
            and not unresolved
            and not bool((metadata_impact or {}).get("error")),
            "last_apply": state.get("last_apply"),
        }

    # ----------------------------------------------------- relationship check
    def _find_table(self, snapshot: dict[str, Any], schema: str, table: str) -> dict[str, Any]:
        item = _object_map(snapshot).get(_table_key(schema, table))
        if item is None:
            raise RelationshipValidationError(f"Không tìm thấy table/view {schema}.{table} trong lần scan gần nhất.")
        return item

    @staticmethod
    def _find_column(table: dict[str, Any], column: str) -> dict[str, Any]:
        for item in table.get("columns", []):
            if item.get("name") == column:
                return item
        raise RelationshipValidationError(
            f"Không tìm thấy column {table['schema']}.{table['name']}.{column} trong lần scan gần nhất."
        )

    def test_relationship(
        self,
        *,
        source_schema: str,
        source_table: str,
        source_column: str,
        target_schema: str,
        target_table: str,
        target_column: str,
        replaces_relationship_id: str | None = None,
    ) -> dict[str, Any]:
        state = self._load_state()
        snapshot = state.get("last_scan")
        if not snapshot:
            raise RelationshipValidationError("Hãy Scan Database trước khi kiểm tra relationship.")

        source_meta = self._find_table(snapshot, source_schema, source_table)
        target_meta = self._find_table(snapshot, target_schema, target_table)
        source_col = self._find_column(source_meta, source_column)
        target_col = self._find_column(target_meta, target_column)
        datatype_compatible = are_types_compatible(source_col["data_type"], target_col["data_type"])

        from psycopg import sql

        source_ident = sql.Identifier(source_schema, source_table)
        target_ident = sql.Identifier(target_schema, target_table)
        source_col_ident = sql.Identifier(source_column)
        target_col_ident = sql.Identifier(target_column)

        source_match_sql = sql.SQL(
            """
            SELECT
                COUNT(*)::bigint AS source_rows,
                COUNT(*) FILTER (WHERE s.{source_col} IS NOT NULL)::bigint AS source_non_null,
                COUNT(*) FILTER (
                    WHERE s.{source_col} IS NOT NULL
                      AND EXISTS (
                          SELECT 1
                          FROM {target_table} t
                          WHERE t.{target_col} = s.{source_col}
                      )
                )::bigint AS matched_rows
            FROM {source_table} s
            """
        ).format(
            source_col=source_col_ident,
            target_col=target_col_ident,
            source_table=source_ident,
            target_table=target_ident,
        )
        target_sql = sql.SQL(
            """
            SELECT
                COUNT(*) FILTER (WHERE {target_col} IS NOT NULL)::bigint AS target_non_null,
                COUNT(DISTINCT {target_col}) FILTER (WHERE {target_col} IS NOT NULL)::bigint AS target_distinct
            FROM {target_table}
            """
        ).format(target_col=target_col_ident, target_table=target_ident)
        explosion_sql = sql.SQL(
            """
            SELECT COUNT(*)::bigint AS joined_rows
            FROM {source_table} s
            LEFT JOIN {target_table} t
              ON t.{target_col} = s.{source_col}
            """
        ).format(
            source_table=source_ident,
            target_table=target_ident,
            target_col=target_col_ident,
            source_col=source_col_ident,
        )

        try:
            with self.db.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(source_match_sql)
                    source_metrics = dict(cur.fetchone())
                    cur.execute(target_sql)
                    target_metrics = dict(cur.fetchone())
                    cur.execute(explosion_sql)
                    explosion_metrics = dict(cur.fetchone())
        except Exception as exc:
            logger.exception("Relationship validation query failed")
            raise RelationshipValidationError(f"Kiểm tra relationship thất bại: {exc}") from exc

        metrics = classify_relationship_metrics(
            datatype_compatible=datatype_compatible,
            source_rows=int(source_metrics["source_rows"] or 0),
            source_non_null=int(source_metrics["source_non_null"] or 0),
            matched_rows=int(source_metrics["matched_rows"] or 0),
            target_non_null=int(target_metrics["target_non_null"] or 0),
            target_distinct=int(target_metrics["target_distinct"] or 0),
            joined_rows=int(explosion_metrics["joined_rows"] or 0),
        )
        validation_id = uuid.uuid4().hex
        result = {
            "validation_id": validation_id,
            "validated_at": _now_iso(),
            "scan_fingerprint": snapshot.get("fingerprint")
            or _snapshot_fingerprint(snapshot),
            "source": {
                "schema": source_schema,
                "table": source_table,
                "column": source_column,
                "data_type": source_col["data_type"],
            },
            "target": {
                "schema": target_schema,
                "table": target_table,
                "column": target_column,
                "data_type": target_col["data_type"],
            },
            "replaces_relationship_id": replaces_relationship_id,
            **metrics,
        }
        state.setdefault("validations", {})[validation_id] = result
        # Avoid unbounded operational state growth.
        state["validations"] = dict(list(state["validations"].items())[-50:])
        self._save_state(state)
        return result

    def save_relationship(self, validation_id: str) -> dict[str, Any]:
        state = self._load_state()
        validation = (state.get("validations") or {}).get(validation_id)
        if not validation:
            raise RelationshipValidationError("Kết quả kiểm tra không còn hợp lệ. Hãy bấm Kiểm tra lại.")
        snapshot = state.get("last_scan")
        if not snapshot or validation.get("scan_fingerprint") != (
            snapshot.get("fingerprint") or _snapshot_fingerprint(snapshot)
        ):
            raise RelationshipValidationError(
                "Cấu trúc database đã được quét lại sau lần kiểm tra. Hãy bấm Kiểm tra lại."
            )
        if not validation.get("can_confirm"):
            raise RelationshipValidationError(
                "Relationship đang có lỗi nghiêm trọng; không thể Xác nhận trước khi chọn mapping khác."
            )

        replacement_id = validation.get("replaces_relationship_id")
        replacement: dict[str, Any] | None = None
        if replacement_id:
            warehouse = self._load_json("warehouse_model")
            replacement = next(
                (item for item in extract_warehouse_relationships(warehouse) if item["id"] == replacement_id),
                None,
            )
            if replacement is None:
                confirmed_items = state.get("confirmed_relationships") or warehouse.get(
                    "admin_confirmed_relationships", []
                )
                confirmed = next(
                    (
                        item
                        for item in confirmed_items
                        if item.get("id") == replacement_id
                    ),
                    None,
                )
                if confirmed is not None:
                    old_source = confirmed.get("source") or {}
                    old_target = confirmed.get("target") or {}
                    replacement = {
                        "kind": "manual",
                        "manual_relationship_id": confirmed.get("id"),
                        "left_schema": old_source.get("schema"),
                        "left_table": old_source.get("table"),
                        "left_column": old_source.get("column"),
                        "right_schema": old_target.get("schema"),
                        "right_table": old_target.get("table"),
                        "right_column": old_target.get("column"),
                        "source_side": "left",
                    }
                else:
                    raise RelationshipValidationError(
                        "Relationship cần thay thế đã thay đổi. Hãy Scan Database và kiểm tra lại."
                    )

        pending = {
            "id": hashlib.sha256(
                f"{validation['source']}|{validation['target']}|{replacement_id}".encode("utf-8")
            ).hexdigest()[:16],
            "confirmed_at": _now_iso(),
            "scan_fingerprint": validation.get("scan_fingerprint"),
            "source": validation["source"],
            "target": validation["target"],
            "replaces_relationship_id": replacement_id,
            "replaces": replacement,
            "validation": {
                "match_rate_pct": validation["match_rate_pct"],
                "target_uniqueness_pct": validation["target_uniqueness_pct"],
                "row_explosion_ratio": validation["row_explosion_ratio"],
                "checks": validation["checks"],
            },
        }
        items = state.setdefault("pending_relationships", [])
        if replacement_id:
            items[:] = [item for item in items if item.get("replaces_relationship_id") != replacement_id]
        else:
            items[:] = [item for item in items if item.get("id") != pending["id"]]
        items.append(pending)
        self._save_state(state)
        return pending

    # --------------------------------------------------------- metadata merge
    @staticmethod
    def _merge_manifest(manifest: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
        old_tables = SchemaSyncService._manifest_tables(manifest)
        merged_tables: list[dict[str, Any]] = []
        next_sequence = max((int(item.get("sequence") or 0) for item in manifest.get("tables", [])), default=0) + 1
        technical_columns = 0

        for scanned in snapshot.get("tables", []):
            key = _table_key(scanned["schema"], scanned["name"])
            old = deepcopy(old_tables.get(key) or {})
            old_columns = {
                str(item.get("physical_name")): item
                for item in old.get("columns", [])
                if item.get("physical_name")
            }
            is_new_table = not bool(old)
            table = old
            if not table:
                table = {
                    "sequence": next_sequence,
                    "business_name": scanned["name"],
                    "detail_sheet": None,
                }
                next_sequence += 1
            table["physical_name"] = scanned["name"]
            table["schema"] = scanned["schema"]
            table["object_type"] = scanned["object_type"]
            if is_new_table:
                table["table_type"] = (
                    "View"
                    if scanned["object_type"] in {"view", "materialized_view"}
                    else "Table"
                )
            table["database_comment"] = scanned.get("comment") or ""
            if (is_new_table or not table.get("description")) and scanned.get("comment"):
                table["description"] = scanned["comment"]
            table.setdefault("description", "")

            columns: list[dict[str, Any]] = []
            for scanned_column in scanned.get("columns", []):
                existing = deepcopy(old_columns.get(scanned_column["name"]) or {})
                is_new_column = not bool(existing)
                existing.setdefault("business_name", scanned_column["name"])
                existing["physical_name"] = scanned_column["name"]
                existing["pg_type"] = scanned_column["data_type"]
                existing["nullable"] = scanned_column["nullable"]
                existing["database_comment"] = scanned_column.get("comment") or ""
                if (
                    (is_new_column or not existing.get("description"))
                    and scanned_column.get("comment")
                ):
                    existing["description"] = scanned_column["comment"]
                existing.setdefault("description", "")
                existing.setdefault("rule", "")
                existing.setdefault("origin", "database_scan")
                existing["ordinal_position"] = scanned_column["ordinal_position"]
                if existing.get("technical_extension"):
                    technical_columns += 1
                columns.append(existing)
            table["columns"] = columns
            table["primary_key"] = deepcopy(scanned.get("primary_key"))
            table["foreign_keys"] = deepcopy(scanned.get("foreign_keys") or [])
            table["unique_constraints"] = deepcopy(scanned.get("unique_constraints") or [])
            table["unique_indexes"] = deepcopy(scanned.get("unique_indexes") or [])
            merged_tables.append(table)

        merged = deepcopy(manifest)
        merged["tables"] = merged_tables
        merged.setdefault("policy", {})["database_schemas"] = list(snapshot.get("schemas") or [])
        merged["last_schema_scan_at"] = snapshot.get("scanned_at")
        schema_counts = {
            schema: sum(item.get("schema") == schema for item in merged_tables)
            for schema in snapshot.get("schemas", [])
        }
        merged["counts"] = {
            "tables": len(merged_tables),
            "dw_tables": sum(item.get("schema") == "dw" for item in merged_tables),
            "mart_tables": sum(item.get("schema") == "mart" for item in merged_tables),
            "objects_by_schema": schema_counts,
            "columns": sum(len(item.get("columns", [])) for item in merged_tables),
            "technical_columns": technical_columns,
            "views": sum(item.get("object_type") in {"view", "materialized_view"} for item in merged_tables),
        }
        return merged

    @staticmethod
    def _replace_generated_section(text: str, start: str, end: str, body: str) -> str:
        generated = f"{start}\n{body.strip()}\n{end}"
        if start in text and end in text:
            pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
            return pattern.sub(generated, text)
        return text.rstrip() + "\n\n" + generated + "\n"

    @staticmethod
    def _update_relationships_markdown(
        text: str,
        snapshot: dict[str, Any],
        pending: list[dict[str, Any]],
    ) -> str:
        updated = text
        for mapping in pending:
            old = mapping.get("replaces") or {}
            if old and old.get("kind") != "manual":
                new_left_mapping, new_right_mapping = (
                    SchemaSyncService._mapping_alias_sides(old, mapping)
                )
                old_left = _column_key(old["left_schema"], old["left_table"], old["left_column"])
                old_right = _column_key(old["right_schema"], old["right_table"], old["right_column"])
                new_left = _column_key(
                    new_left_mapping["schema"],
                    new_left_mapping["table"],
                    new_left_mapping["column"],
                )
                new_right = _column_key(
                    new_right_mapping["schema"],
                    new_right_mapping["table"],
                    new_right_mapping["column"],
                )
                updated = updated.replace(old_left, new_left).replace(old_right, new_right)

        fk_lines: list[str] = []
        for table in snapshot.get("tables", []):
            for fk in table.get("foreign_keys", []):
                source_cols = ", ".join(fk.get("columns") or [])
                target_cols = ", ".join(fk.get("referenced_columns") or [])
                fk_lines.append(
                    f"- `{table['schema']}.{table['name']}({source_cols})` → "
                    f"`{fk.get('referenced_schema')}.{fk.get('referenced_table')}({target_cols})` "
                    f"(`{fk.get('name')}`)"
                )

        manual_lines: list[str] = []
        for item in pending:
            validation = item.get("validation") or {}
            source = item["source"]
            target = item["target"]
            manual_lines.append(
                f"- `{source['schema']}.{source['table']}.{source['column']}` → "
                f"`{target['schema']}.{target['table']}.{target['column']}` — "
                f"Admin xác nhận; match {validation.get('match_rate_pct', 0):.2f}%, "
                f"target unique {validation.get('target_uniqueness_pct', 0):.2f}%, "
                f"row explosion x{validation.get('row_explosion_ratio', 1):.4f}."
            )

        body = [
            "## Database relationships hiện hành (Schema Sync)",
            "",
            f"Snapshot: `{snapshot.get('scanned_at')}`. Phần này do Admin xác nhận/scanner cập nhật và được ưu tiên nếu khác với mô tả cũ phía trên.",
            "",
            "### Foreign Key từ PostgreSQL",
            *(fk_lines or ["- Không có Foreign Key nào được scanner phát hiện."]),
            "",
            "### Relationship do Admin xác nhận",
            *(manual_lines or ["- Chưa có relationship thủ công mới trong lần Apply này."]),
        ]
        return SchemaSyncService._replace_generated_section(
            updated, GENERATED_REL_START, GENERATED_REL_END, "\n".join(body)
        )

    @staticmethod
    def _update_model_markdown(
        text: str,
        snapshot: dict[str, Any],
        semantic: dict[str, Any],
        warehouse: dict[str, Any],
    ) -> str:
        schemas = ", ".join(f"`{item}`" for item in snapshot.get("schemas", [])) or "—"
        counts = snapshot.get("counts", {})
        active_marts = {str(item.get("name")) for item in semantic.get("marts", [])}

        # Remove a stale Mart section only when the governed semantic config no
        # longer contains that Mart. Keep the existing business prose for all
        # still-valid Marts.
        sections = re.split(r"(?=^##\s+)", text, flags=re.MULTILINE)
        retained: list[str] = []
        for section in sections:
            heading = re.match(r"^##\s+([^\n]+)", section)
            if heading and heading.group(1).strip().startswith("Mart_"):
                if heading.group(1).strip() not in active_marts:
                    continue
            retained.append(section)
        updated = "".join(retained)

        scope_sentence = (
            f"Database hiện hành có **{counts.get('objects', 0)}** table/view trên các schema {schemas}, "
            f"với **{counts.get('columns', 0)}** cột. Danh sách physical object, column, datatype và "
            "constraint hiện hành nằm trong `schema_manifest.json`."
        )
        updated = re.sub(
            r"Schema `dw` chứa đầy đủ.*?`schema_manifest\.json`\.",
            scope_sentence,
            updated,
            count=1,
            flags=re.DOTALL,
        )
        dataset_names = [str(item.get("name")) for item in warehouse.get("datasets", [])]
        dataset_text = ", ".join(f"`{name}`" for name in dataset_names) or "không còn dataset governed nào"
        updated = re.sub(
            r"Các dataset hiện có:.*?\.",
            f"Các dataset hiện hành: {dataset_text}.",
            updated,
            count=1,
            flags=re.DOTALL,
        )

        body = "\n".join(
            [
                "## Database Structure Snapshot (Schema Sync)",
                "",
                f"Snapshot: `{snapshot.get('scanned_at')}`.",
                f"Schema hiện hành: {schemas}.",
                f"Physical objects: **{counts.get('objects', 0)}**; columns: **{counts.get('columns', 0)}**.",
                "Danh sách table/column chi tiết và constraint hiện hành nằm trong `schema_manifest.json`.",
            ]
        )
        return SchemaSyncService._replace_generated_section(
            updated, GENERATED_MODEL_START, GENERATED_MODEL_END, body
        )

    @staticmethod
    def _update_scope_text(text: str, snapshot: dict[str, Any]) -> str:
        counts = snapshot.get("counts", {})
        text = re.sub(
            r"toàn bộ\s+\d+\s+bảng\s+và\s+\d+\s+cột",
            f"toàn bộ {counts.get('objects', 0)} object và {counts.get('columns', 0)} cột",
            text,
            flags=re.IGNORECASE,
        )
        schemas = ", ".join(f"`{item}`" for item in snapshot.get("schemas", []))
        if schemas:
            text = re.sub(
                r"PostgreSQL chỉ có hai schema ứng dụng:\s*`dw`\s*và\s*`mart`;",
                f"PostgreSQL hiện có các schema ứng dụng được scanner xác nhận: {schemas};",
                text,
                flags=re.IGNORECASE,
            )
        return text

    @staticmethod
    def _alias_map(from_sql: str) -> dict[str, dict[str, str]]:
        return {
            item["alias"]: {"schema": item["schema"], "table": item["table"]}
            for item in _relation_refs(from_sql)
        }

    @staticmethod
    def _replace_table_reference(
        from_sql: str,
        *,
        alias: str,
        old_schema: str,
        old_table: str,
        new_schema: str,
        new_table: str,
    ) -> str:
        candidates = [
            item
            for item in _relation_refs(from_sql)
            if item["alias"] == alias
            and item["schema"] == old_schema
            and item["table"] == old_table
        ]
        if len(candidates) != 1:
            raise SchemaSyncError(
                f"Không thể xác định duy nhất table reference cho alias {alias} trong warehouse model."
            )
        match = candidates[0]
        replacement = (
            f"{_render_sql_identifier(new_schema)}."
            f"{_render_sql_identifier(new_table)}"
        )
        return (
            from_sql[: match["qualified_start"]]
            + replacement
            + from_sql[match["qualified_end"] :]
        )

    @staticmethod
    def _mapping_alias_sides(
        old: dict[str, Any], mapping: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        source = mapping["source"]
        target = mapping["target"]
        source_key = (source.get("schema"), source.get("table"))
        target_key = (target.get("schema"), target.get("table"))
        old_left = (old.get("left_schema"), old.get("left_table"))
        old_right = (old.get("right_schema"), old.get("right_table"))
        direct = source_key == old_left and target_key == old_right
        reverse = source_key == old_right and target_key == old_left
        if direct and not reverse:
            return source, target
        if reverse and not direct:
            return target, source
        if old.get("source_side") == "right":
            return target, source
        return source, target

    @staticmethod
    def _replace_qualified_column(
        expression: str, *, alias: str, old_column: str, new_column: str
    ) -> str:
        refs = [
            item
            for item in _qualified_column_refs(expression)
            if item["alias"] == alias and item["column"] == old_column
        ]
        replacement = (
            f"{_render_sql_identifier(alias)}."
            f"{_render_sql_identifier(new_column)}"
        )
        updated = expression
        for item in reversed(refs):
            updated = updated[: item["start"]] + replacement + updated[item["end"] :]
        return updated

    @staticmethod
    def _replace_warehouse_relationship(
        warehouse: dict[str, Any], mapping: dict[str, Any]
    ) -> None:
        old = mapping.get("replaces")
        if not old or old.get("kind") == "manual":
            return
        dataset = next(
            (item for item in warehouse.get("datasets", []) if item.get("name") == old.get("dataset")),
            None,
        )
        if dataset is None:
            raise SchemaSyncError(f"Không tìm thấy dataset {old.get('dataset')} để cập nhật join.")
        from_sql = str(dataset.get("from_sql") or "")
        new_left, new_right = SchemaSyncService._mapping_alias_sides(old, mapping)

        if (old["left_schema"], old["left_table"]) != (
            new_left["schema"],
            new_left["table"],
        ):
            from_sql = SchemaSyncService._replace_table_reference(
                from_sql,
                alias=old["left_alias"],
                old_schema=old["left_schema"],
                old_table=old["left_table"],
                new_schema=new_left["schema"],
                new_table=new_left["table"],
            )
        if (old["right_schema"], old["right_table"]) != (
            new_right["schema"],
            new_right["table"],
        ):
            from_sql = SchemaSyncService._replace_table_reference(
                from_sql,
                alias=old["right_alias"],
                old_schema=old["right_schema"],
                old_table=old["right_table"],
                new_schema=new_right["schema"],
                new_table=new_right["table"],
            )

        equalities = []
        for item in _join_equalities(from_sql):
            direct = (
                item["left_alias"],
                item["left_column"],
                item["right_alias"],
                item["right_column"],
            ) == (
                old["left_alias"],
                old["left_column"],
                old["right_alias"],
                old["right_column"],
            )
            reverse = (
                item["left_alias"],
                item["left_column"],
                item["right_alias"],
                item["right_column"],
            ) == (
                old["right_alias"],
                old["right_column"],
                old["left_alias"],
                old["left_column"],
            )
            if direct or reverse:
                equalities.append(item)
        if len(equalities) != 1:
            raise SchemaSyncError(
                f"Không thể thay join condition trong dataset {old['dataset']}."
            )
        equality = equalities[0]
        replacement = (
            f"{_render_sql_identifier(old['left_alias'])}."
            f"{_render_sql_identifier(new_left['column'])} = "
            f"{_render_sql_identifier(old['right_alias'])}."
            f"{_render_sql_identifier(new_right['column'])}"
        )
        from_sql = (
            from_sql[: equality["start"]]
            + replacement
            + from_sql[equality["end"] :]
        )
        dataset["from_sql"] = from_sql

        # If a governed field directly exposed the old join key, keep that
        # field usable with the Admin-confirmed replacement key. This is a
        # narrow, explicit substitution inside the same governed dataset; no
        # new business metric or arbitrary SQL is created.
        replacements = (
            (old["left_alias"], old["left_column"], new_left["column"]),
            (old["right_alias"], old["right_column"], new_right["column"]),
        )
        for field_group in ("dimensions", "metrics"):
            for item in dataset.get(field_group, []):
                expression = str(item.get("expression") or "")
                for alias, old_column, new_column in replacements:
                    expression = SchemaSyncService._replace_qualified_column(
                        expression,
                        alias=alias,
                        old_column=old_column,
                        new_column=new_column,
                    )
                item["expression"] = expression

    @staticmethod
    def _expression_valid(
        expression: str,
        aliases: dict[str, dict[str, str]],
        snapshot_map: dict[str, dict[str, Any]],
    ) -> bool:
        for item in _qualified_column_refs(expression):
            ref = aliases.get(item["alias"])
            if ref is None:
                continue
            table = snapshot_map.get(_table_key(ref["schema"], ref["table"]))
            if table is None or item["column"] not in _column_names(table):
                return False
        return True

    @staticmethod
    def _unique_metadata_name(base: str, used: set[str], salt: str) -> str:
        candidate = base
        if candidate in used:
            suffix = hashlib.sha256(salt.encode("utf-8")).hexdigest()[:8]
            candidate = f"{base}__{suffix}"
        counter = 2
        while candidate in used:
            candidate = f"{base}__{counter}"
            counter += 1
        used.add(candidate)
        return candidate

    @staticmethod
    def _physical_field(
        column: dict[str, Any], *, alias: str | None, used_names: set[str]
    ) -> dict[str, Any]:
        physical_name = str(column["name"])
        logical_name = SchemaSyncService._unique_metadata_name(
            _safe_metadata_name(physical_name), used_names, physical_name
        )
        rendered = _quote_sql_identifier(physical_name)
        expression = f"{alias}.{rendered}" if alias else rendered
        family = type_family(column.get("data_type"))
        if family not in {"text", "numeric", "date_time", "time", "boolean", "uuid"}:
            # Unknown PostgreSQL/domain/JSON types are still safely selectable,
            # filterable and groupable through text without guessing semantics.
            expression = f"CAST({expression} AS text)"
        return {
            "name": logical_name,
            "expression": expression,
            "type": semantic_type(column.get("data_type")),
            "physical_column": physical_name,
            "source_type": column.get("data_type"),
            "origin": "schema_sync_physical",
        }

    @staticmethod
    def _reconcile_queryable_metadata(
        semantic: dict[str, Any],
        warehouse: dict[str, Any],
        snapshot: dict[str, Any],
        old_manifest: dict[str, Any],
        confirmed_relationships: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Materialize new physical metadata and approved JOINs for compilers.

        This intentionally creates dimensions only. A database name or datatype
        is not enough evidence for a business metric/KPI.
        """

        snapshot_map = _object_map(snapshot)
        old_tables = SchemaSyncService._manifest_tables(old_manifest)
        changed_columns: dict[str, list[dict[str, Any]]] = {}
        new_table_keys: set[str] = set()
        for key, scanned in snapshot_map.items():
            old = old_tables.get(key)
            if old is None:
                new_table_keys.add(key)
                changed_columns[key] = list(scanned.get("columns", []))
                continue
            old_names = {
                str(item.get("physical_name"))
                for item in old.get("columns", [])
                if item.get("physical_name")
            }
            added = [
                item
                for item in scanned.get("columns", [])
                if str(item.get("name")) not in old_names
            ]
            if added:
                changed_columns[key] = added

        datasets = list(warehouse.get("datasets", []))
        generated_physical: dict[tuple[str, str], dict[str, Any]] = {}
        generated_relationship: dict[str, dict[str, Any]] = {}
        authored_datasets: list[dict[str, Any]] = []
        for dataset in datasets:
            if dataset.get("origin") == "schema_sync_physical":
                generated_physical[
                    (
                        str(dataset.get("physical_schema") or ""),
                        str(dataset.get("physical_table") or ""),
                    )
                ] = dataset
            elif dataset.get("origin") == "schema_sync_relationship":
                generated_relationship[str(dataset.get("relationship_id") or "")] = dataset
            else:
                authored_datasets.append(dataset)

        used_dataset_names = {str(item.get("name")) for item in authored_datasets}
        report = {
            "added_datasets": [],
            "updated_datasets": [],
            "added_fields": [],
            "added_semantic_fields": [],
            "executable_relationship_datasets": [],
        }

        # Existing generated physical datasets keep tracking their table. A new
        # dataset is created only for a newly discovered table or a table that
        # gained columns, avoiding an unexpected first-run expansion of all DB
        # objects already governed by the baseline catalog.
        physical_keys = {
            (schema, table)
            for schema, table in generated_physical
            if _table_key(schema, table) in snapshot_map
        }
        physical_keys.update(
            (snapshot_map[key]["schema"], snapshot_map[key]["name"])
            for key in set(changed_columns) | new_table_keys
        )
        reconciled_physical: list[dict[str, Any]] = []
        for schema, table_name in sorted(physical_keys):
            scanned = snapshot_map[_table_key(schema, table_name)]
            existing = generated_physical.get((schema, table_name))
            if existing:
                dataset_name = str(existing["name"])
                used_dataset_names.add(dataset_name)
            else:
                dataset_name = SchemaSyncService._unique_metadata_name(
                    _physical_dataset_base_name(schema, table_name),
                    used_dataset_names,
                    f"{schema}.{table_name}",
                )
                report["added_datasets"].append(dataset_name)
            used_fields: set[str] = set()
            dimensions = [
                SchemaSyncService._physical_field(
                    column, alias="src", used_names=used_fields
                )
                for column in scanned.get("columns", [])
            ]
            dataset = {
                "name": dataset_name,
                "description_vi": (
                    f"Physical dataset an toàn cho {schema}.{table_name}; "
                    "không gán KPI hoặc business semantics tự động."
                ),
                "from_sql": (
                    f"{_quote_sql_identifier(schema)}."
                    f"{_quote_sql_identifier(table_name)} src"
                ),
                "dimensions": dimensions,
                "metrics": [],
                "origin": "schema_sync_physical",
                "physical_schema": schema,
                "physical_table": table_name,
                "physical_object": f"{schema}.{table_name}",
            }
            reconciled_physical.append(dataset)
            if existing:
                report["updated_datasets"].append(dataset_name)
            added_names = {
                str(item.get("name"))
                for item in changed_columns.get(_table_key(schema, table_name), [])
            }
            report["added_fields"].extend(
                f"{dataset_name}.{item['name']}"
                for item in dimensions
                if item.get("physical_column") in added_names
            )

        # If an authored dataset is a direct single-table query, expose the new
        # columns there as well. Complex joins/subqueries are left untouched;
        # their grain and outer aliases cannot be inferred safely.
        for dataset in authored_datasets:
            from_sql = str(dataset.get("from_sql") or "")
            refs = _relation_refs(from_sql)
            if len(refs) != 1 or re.search(r"\bJOIN\b", _mask_sql_literals(from_sql), re.IGNORECASE):
                continue
            ref = refs[0]
            key = _table_key(ref["schema"], ref["table"])
            if key not in changed_columns:
                continue
            dimensions = dataset.setdefault("dimensions", [])
            existing_physical = {
                str(item.get("physical_column"))
                for item in dimensions
                if item.get("physical_column")
            }
            existing_names = {str(item.get("name")) for item in dimensions}
            existing_expressions = {
                str(item.get("expression") or "").lower() for item in dimensions
            }
            for column in changed_columns[key]:
                rendered_expression = f"{ref['alias']}.{_quote_sql_identifier(str(column['name']))}"
                if (
                    str(column["name"]) in existing_physical
                    or rendered_expression.lower() in existing_expressions
                ):
                    continue
                field = SchemaSyncService._physical_field(
                    column, alias=ref["alias"], used_names=existing_names
                )
                dimensions.append(field)
                report["added_fields"].append(
                    f"{dataset.get('name')}.{field['name']}"
                )

        # semantic_model remains authoritative for known physical marts. Add a
        # safe dimension only when that Mart's own table gained a column.
        for mart in semantic.get("marts", []):
            physical = str(mart.get("physical_object") or "")
            if "." not in physical:
                continue
            schema, table_name = physical.split(".", 1)
            key = _table_key(schema, table_name)
            if key not in changed_columns:
                continue
            dimensions = mart.setdefault("dimensions", [])
            existing_names = {str(item.get("name")) for item in dimensions}
            existing_columns = {str(item.get("column")) for item in dimensions}
            for column in changed_columns[key]:
                physical_name = str(column["name"])
                if physical_name in existing_columns:
                    continue
                logical_name = SchemaSyncService._unique_metadata_name(
                    _safe_metadata_name(physical_name), existing_names, physical_name
                )
                rendered = _quote_sql_identifier(physical_name)
                family = type_family(column.get("data_type"))
                column_expression = (
                    rendered
                    if family in {"text", "numeric", "date_time", "time", "boolean", "uuid"}
                    else f"CAST({rendered} AS text)"
                )
                dimensions.append(
                    {
                        "name": logical_name,
                        "column": column_expression,
                        "type": semantic_type(column.get("data_type")),
                        "physical_column": physical_name,
                        "source_type": column.get("data_type"),
                        "origin": "schema_sync_physical",
                    }
                )
                report["added_semantic_fields"].append(
                    f"{mart.get('name')}.{logical_name}"
                )

        # A manual relationship that does not replace an authored JOIN gets its
        # own governed dataset. This is the executable counterpart of the
        # relationship document/RAG record.
        reconciled_relationships: list[dict[str, Any]] = []
        for relationship in confirmed_relationships:
            replaced = relationship.get("replaces") or {}
            if replaced.get("dataset"):
                continue
            source = relationship.get("source") or {}
            target = relationship.get("target") or {}
            relationship_id = str(relationship.get("id") or "")
            source_key = _table_key(str(source.get("schema") or ""), str(source.get("table") or ""))
            target_key = _table_key(str(target.get("schema") or ""), str(target.get("table") or ""))
            source_table = snapshot_map.get(source_key)
            target_table = snapshot_map.get(target_key)
            if not relationship_id or not source_table or not target_table:
                raise SchemaSyncError(
                    f"Relationship đã xác nhận {relationship_id or '<unknown>'} không còn endpoint hợp lệ."
                )
            source_column = _column_map(source_table).get(str(source.get("column") or ""))
            target_column = _column_map(target_table).get(str(target.get("column") or ""))
            if not source_column or not target_column or not are_types_compatible(
                source_column.get("data_type"), target_column.get("data_type")
            ):
                raise SchemaSyncError(
                    f"Relationship đã xác nhận {relationship_id} chưa hợp lệ với schema staged."
                )

            existing = generated_relationship.get(relationship_id)
            if existing:
                dataset_name = str(existing["name"])
                used_dataset_names.add(dataset_name)
            else:
                dataset_name = SchemaSyncService._unique_metadata_name(
                    _relationship_dataset_base_name(
                        str(source["table"]), str(target["table"]), relationship_id
                    ),
                    used_dataset_names,
                    relationship_id,
                )
                report["added_datasets"].append(dataset_name)

            used_fields: set[str] = set()
            dimensions: list[dict[str, Any]] = []
            for column in source_table.get("columns", []):
                field = SchemaSyncService._physical_field(
                    column, alias="src", used_names=used_fields
                )
                field["relationship_side"] = "source"
                dimensions.append(field)
            for column in target_table.get("columns", []):
                physical_name = str(column["name"])
                preferred = _safe_metadata_name(physical_name)
                if preferred in used_fields:
                    preferred = (
                        f"{_safe_metadata_name(str(target['table']))}__{preferred}"
                    )
                field = SchemaSyncService._physical_field(
                    column, alias="tgt", used_names=set()
                )
                field["name"] = SchemaSyncService._unique_metadata_name(
                    preferred, used_fields, f"target:{physical_name}"
                )
                field["relationship_side"] = "target"
                dimensions.append(field)

            dataset = {
                "name": dataset_name,
                "description_vi": (
                    "Dataset JOIN được tạo từ relationship đã được Admin kiểm tra và xác nhận."
                ),
                "from_sql": (
                    f"{_quote_sql_identifier(str(source['schema']))}."
                    f"{_quote_sql_identifier(str(source['table']))} src LEFT JOIN "
                    f"{_quote_sql_identifier(str(target['schema']))}."
                    f"{_quote_sql_identifier(str(target['table']))} tgt ON "
                    f"tgt.{_quote_sql_identifier(str(target['column']))} = "
                    f"src.{_quote_sql_identifier(str(source['column']))}"
                ),
                "dimensions": dimensions,
                "metrics": [],
                "origin": "schema_sync_relationship",
                "relationship_id": relationship_id,
                "relationship": {
                    "source": deepcopy(source),
                    "target": deepcopy(target),
                },
            }
            reconciled_relationships.append(dataset)
            report["executable_relationship_datasets"].append(dataset_name)

        warehouse["datasets"] = (
            authored_datasets + reconciled_physical + reconciled_relationships
        )
        return report

    @staticmethod
    def _prune_warehouse_model(
        warehouse: dict[str, Any], snapshot: dict[str, Any]
    ) -> dict[str, Any]:
        snapshot_map = _object_map(snapshot)
        kept: list[dict[str, Any]] = []
        removed_datasets: list[str] = []
        removed_fields: list[str] = []
        for dataset in warehouse.get("datasets", []):
            from_sql = str(dataset.get("from_sql") or "")
            aliases = SchemaSyncService._alias_map(from_sql)
            missing_table = any(
                _table_key(ref["schema"], ref["table"]) not in snapshot_map
                for ref in aliases.values()
            )
            if missing_table or not SchemaSyncService._expression_valid(from_sql, aliases, snapshot_map):
                removed_datasets.append(str(dataset.get("name")))
                continue

            for field_key in ("dimensions", "metrics"):
                valid_items = []
                for item in dataset.get(field_key, []):
                    expression = str(item.get("expression") or "")
                    if SchemaSyncService._expression_valid(expression, aliases, snapshot_map):
                        valid_items.append(item)
                    else:
                        removed_fields.append(f"{dataset.get('name')}.{item.get('name')}")
                dataset[field_key] = valid_items
            if dataset.get("time_dimension") and dataset["time_dimension"] not in {
                item.get("name") for item in dataset.get("dimensions", [])
            }:
                dataset.pop("time_dimension", None)
            if not dataset.get("dimensions") and not dataset.get("metrics"):
                removed_datasets.append(str(dataset.get("name")))
                continue
            kept.append(dataset)
        warehouse["datasets"] = kept
        return {"removed_datasets": removed_datasets, "removed_fields": removed_fields}

    @staticmethod
    def _prune_semantic_model(
        semantic: dict[str, Any],
        snapshot: dict[str, Any],
        old_manifest: dict[str, Any],
    ) -> dict[str, Any]:
        snapshot_map = _object_map(snapshot)
        old_tables = SchemaSyncService._manifest_tables(old_manifest)
        kept: list[dict[str, Any]] = []
        removed_marts: list[str] = []
        removed_fields: list[str] = []
        for mart in semantic.get("marts", []):
            physical = str(mart.get("physical_object") or "")
            if "." not in physical:
                removed_marts.append(str(mart.get("name")))
                continue
            schema, table_name = physical.split(".", 1)
            scanned = snapshot_map.get(_table_key(schema, table_name))
            if scanned is None:
                removed_marts.append(str(mart.get("name")))
                continue
            current_columns = _column_names(scanned)
            old = old_tables.get(_table_key(schema, table_name)) or {}
            old_columns = {
                str(item.get("physical_name"))
                for item in old.get("columns", [])
                if item.get("physical_name")
            }
            removed_columns = old_columns - current_columns

            scanned_columns = {item["name"]: item for item in scanned.get("columns", [])}
            valid_dimensions = []
            for item in mart.get("dimensions", []):
                column_name = str(
                    item.get("physical_column") or item.get("column") or ""
                )
                column_meta = scanned_columns.get(column_name)
                if column_meta is None:
                    removed_fields.append(f"{mart.get('name')}.{item.get('name')}")
                    continue
                item["type"] = semantic_type(column_meta.get("data_type"))
                valid_dimensions.append(item)
            mart["dimensions"] = valid_dimensions
            valid_filters = []
            for item in mart.get("filter_fields", []):
                if str(item.get("column") or "") in current_columns:
                    valid_filters.append(item)
                else:
                    removed_fields.append(f"{mart.get('name')}.{item.get('name')}")
            mart["filter_fields"] = valid_filters

            valid_metrics = []
            for item in mart.get("metrics", []):
                expression = str(item.get("expression") or "")
                broken = any(
                    re.search(rf"\b{re.escape(column)}\b", expression, flags=re.IGNORECASE)
                    for column in removed_columns
                )
                if broken:
                    removed_fields.append(f"{mart.get('name')}.{item.get('name')}")
                else:
                    valid_metrics.append(item)
            mart["metrics"] = valid_metrics
            dimension_names = {item.get("name") for item in mart.get("dimensions", [])}
            mart["grain"] = [item for item in mart.get("grain", []) if item in dimension_names]
            kept.append(mart)
        semantic["marts"] = kept
        return {"removed_marts": removed_marts, "removed_fields": removed_fields}

    @staticmethod
    def _merge_confirmed_relationships(
        confirmed: list[dict[str, Any]], pending: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        merged = list(confirmed)
        for mapping in pending:
            old = mapping.get("replaces") or {}
            manual_id = (
                old.get("manual_relationship_id")
                if old.get("kind") == "manual"
                else None
            )
            dataset_slot = (
                (old.get("dataset"), old.get("left_alias"), old.get("right_alias"))
                if old.get("dataset")
                else None
            )
            filtered = []
            for existing in merged:
                existing_old = existing.get("replaces") or {}
                existing_slot = (
                    (
                        existing_old.get("dataset"),
                        existing_old.get("left_alias"),
                        existing_old.get("right_alias"),
                    )
                    if existing_old.get("dataset")
                    else None
                )
                if manual_id and existing.get("id") == manual_id:
                    continue
                if dataset_slot and existing_slot == dataset_slot:
                    continue
                if (
                    not mapping.get("replaces_relationship_id")
                    and existing.get("id") == mapping.get("id")
                ):
                    continue
                filtered.append(existing)
            merged = filtered
            merged.append(mapping)
        return merged

    def _preview_metadata_impact(
        self,
        snapshot: dict[str, Any],
        *,
        manifest: dict[str, Any],
        semantic: dict[str, Any],
        warehouse: dict[str, Any],
        pending: list[dict[str, Any]],
    ) -> dict[str, Any]:
        preview_semantic = deepcopy(semantic)
        preview_warehouse = deepcopy(warehouse)
        for mapping in pending:
            self._replace_warehouse_relationship(preview_warehouse, mapping)
        preview_confirmed = self._merge_confirmed_relationships(
            list(preview_warehouse.get("admin_confirmed_relationships") or []),
            pending,
        )
        additions = self._reconcile_queryable_metadata(
            preview_semantic,
            preview_warehouse,
            snapshot,
            manifest,
            preview_confirmed,
        )
        semantic_report = self._prune_semantic_model(
            preview_semantic, snapshot, manifest
        )
        warehouse_report = self._prune_warehouse_model(
            preview_warehouse, snapshot
        )
        semantic_report["added_fields"] = additions["added_semantic_fields"]
        warehouse_report.update(
            {
                "added_datasets": additions["added_datasets"],
                "updated_datasets": additions["updated_datasets"],
                "added_fields": additions["added_fields"],
                "executable_relationship_datasets": additions[
                    "executable_relationship_datasets"
                ],
            }
        )
        return {
            "semantic": semantic_report,
            "warehouse": warehouse_report,
        }

    def _assert_snapshot_current(self, snapshot: dict[str, Any]) -> None:
        expected = snapshot.get("fingerprint")
        if not expected:
            # Synthetic snapshots used by offline/unit tooling do not have a
            # fingerprint. The production service is constructed with its
            # live Database instance and must force a fresh Scan when upgrading
            # from an older state format.
            if self._verify_live_database:
                raise SchemaSyncError(
                    "Lần Scan gần nhất chưa có fingerprint an toàn. "
                    "Hãy Scan Database lại trước khi Apply."
                )
            return
        current = self._read_database_snapshot()
        if current.get("fingerprint") != expected:
            raise SchemaSyncError(
                "Cấu trúc database đã thay đổi sau lần Scan gần nhất. "
                "Hãy Scan Database lại, review và xác nhận relationship trước khi Apply."
            )

    def _validate_governed_queries(self, stage: Path) -> None:
        """Ask PostgreSQL to plan every staged governed dataset before commit."""

        paths = metadata_paths(stage)
        semantic = json.loads(paths["semantic_model"].read_text(encoding="utf-8"))
        warehouse = json.loads(paths["warehouse_model"].read_text(encoding="utf-8"))
        mart_compiler = MartQueryCompiler(paths["semantic_model"])
        warehouse_compiler = WarehouseQueryCompiler(paths["warehouse_model"])
        compiled: list[tuple[str, str]] = []

        for mart in semantic.get("marts", []):
            dimensions = [str(item["name"]) for item in mart.get("dimensions", [])]
            metrics = [str(item["name"]) for item in mart.get("metrics", [])]
            if not dimensions and not metrics:
                raise SchemaSyncError(
                    f"Mart {mart.get('name')} không còn field hợp lệ sau khi đồng metadata."
                )
            query, _, _ = mart_compiler.compile(
                {
                    "mart": mart["name"],
                    "dimensions": dimensions,
                    "metrics": metrics,
                    "limit": 1,
                }
            )
            compiled.append((f"mart:{mart['name']}", query))

        for dataset in warehouse.get("datasets", []):
            dimensions = [
                str(item["name"]) for item in dataset.get("dimensions", [])
            ]
            metrics = [str(item["name"]) for item in dataset.get("metrics", [])]
            if not dimensions and not metrics:
                raise SchemaSyncError(
                    f"Dataset {dataset.get('name')} không còn field hợp lệ sau khi refresh metadata."
                )
            query, _, _ = warehouse_compiler.compile(
                {
                    "dataset": dataset["name"],
                    "dimensions": dimensions,
                    "metrics": metrics,
                    "limit": 1,
                }
            )
            compiled.append((f"warehouse:{dataset['name']}", query))

        try:
            with self.db.connection() as conn:
                with conn.cursor() as cur:
                    for label, query in compiled:
                        try:
                            cur.execute("EXPLAIN " + query)
                            cur.fetchall()
                        except Exception as exc:
                            raise SchemaSyncError(
                                f"Metadata staged làm query {label} không còn hợp lệ: {exc}"
                            ) from exc
        except SchemaSyncError:
            raise
        except Exception as exc:
            raise SchemaSyncError(
                f"Không thể kiểm tra query metadata staged với PostgreSQL: {exc}"
            ) from exc

    def _build_stage(
        self,
        stage: Path,
        snapshot: dict[str, Any],
        pending: list[dict[str, Any]],
        document_relationships: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        active_paths = metadata_paths(self.root)
        stage_paths = metadata_paths(stage)
        for relative in ("knowledge", "semantic"):
            shutil.copytree(self.root / relative, stage / relative, dirs_exist_ok=True)
        (stage / "rag" / "index").mkdir(parents=True, exist_ok=True)

        old_manifest = json.loads(active_paths["schema_manifest"].read_text(encoding="utf-8"))
        manifest = self._merge_manifest(old_manifest, snapshot)
        semantic = json.loads(active_paths["semantic_model"].read_text(encoding="utf-8"))
        warehouse = json.loads(active_paths["warehouse_model"].read_text(encoding="utf-8"))

        for mapping in pending:
            self._replace_warehouse_relationship(warehouse, mapping)

        approved_relationships = (
            document_relationships
            if document_relationships is not None
            else pending
        )
        # Persist Admin approvals in a structured metadata file as well as the
        # human-readable relationship document. The compiler ignores this
        # additive key, while RAG indexes it and state can be reconstructed if
        # the operational state file is ever lost.
        warehouse["admin_confirmed_relationships"] = deepcopy(
            approved_relationships
        )

        additions = self._reconcile_queryable_metadata(
            semantic,
            warehouse,
            snapshot,
            old_manifest,
            approved_relationships,
        )
        semantic_report = self._prune_semantic_model(semantic, snapshot, old_manifest)
        warehouse_report = self._prune_warehouse_model(warehouse, snapshot)
        semantic_report["added_fields"] = additions["added_semantic_fields"]
        warehouse_report.update(
            {
                "added_datasets": additions["added_datasets"],
                "updated_datasets": additions["updated_datasets"],
                "added_fields": additions["added_fields"],
                "executable_relationship_datasets": additions[
                    "executable_relationship_datasets"
                ],
            }
        )

        # Every broken governed join from the scan must be replaced explicitly.
        staged_relationships = extract_warehouse_relationships(warehouse)
        staged_map = _object_map(snapshot)
        still_broken = []
        for rel in staged_relationships:
            left = staged_map.get(_table_key(rel["left_schema"], rel["left_table"]))
            right = staged_map.get(_table_key(rel["right_schema"], rel["right_table"]))
            if not left or not right:
                still_broken.append(rel)
                continue
            left_column = _column_map(left).get(rel["left_column"])
            right_column = _column_map(right).get(rel["right_column"])
            if not left_column or not right_column:
                still_broken.append(rel)
                continue
            if not are_types_compatible(
                left_column.get("data_type"), right_column.get("data_type")
            ):
                still_broken.append(rel)
        if still_broken:
            names = ", ".join(
                f"{item['dataset']}:{item['condition']}" for item in still_broken[:5]
            )
            raise SchemaSyncError(f"Vẫn còn join path không hợp lệ sau mapping: {names}")

        _atomic_write_json(stage_paths["schema_manifest"], manifest)
        _atomic_write_json(stage_paths["semantic_model"], semantic)
        _atomic_write_json(stage_paths["warehouse_model"], warehouse)

        relationships_text = active_paths["relationships"].read_text(encoding="utf-8")
        _atomic_write_text(
            stage_paths["relationships"],
            self._update_relationships_markdown(
                relationships_text, snapshot, document_relationships if document_relationships is not None else pending
            ),
        )
        data_model_text = active_paths["data_model"].read_text(encoding="utf-8")
        _atomic_write_text(
            stage_paths["data_model"],
            self._update_model_markdown(data_model_text, snapshot, semantic, warehouse),
        )
        for key in ("business_rules", "scope_and_policy"):
            path = active_paths[key]
            if path.exists():
                _atomic_write_text(
                    stage_paths[key],
                    self._update_scope_text(path.read_text(encoding="utf-8"), snapshot),
                )

        current_index = json.loads(active_paths["rag_index"].read_text(encoding="utf-8"))
        embedding_provider = str(current_index.get("embedding_provider") or "lexical")
        index = build_index(
            stage / "knowledge",
            stage / "semantic",
            stage_paths["rag_index"],
            embedding_provider,
        )

        # Validate every runtime loader before touching active metadata.
        HybridRetriever.from_file(stage_paths["rag_index"])
        MartQueryCompiler(stage_paths["semantic_model"])
        WarehouseQueryCompiler(stage_paths["warehouse_model"])
        if snapshot.get("fingerprint"):
            self._validate_governed_queries(stage)

        return {
            "embedding_provider": embedding_provider,
            "rag_chunk_count": int(index.get("chunk_count") or 0),
            "semantic": semantic_report,
            "warehouse": warehouse_report,
        }

    def _commit_stage(self, stage: Path) -> tuple[Path, list[str]]:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        backup = self.backup_root / timestamp
        relative_files = [
            Path("knowledge/schema_manifest.json"),
            Path("knowledge/relationships.md"),
            Path("knowledge/data_model.md"),
            Path("knowledge/business_rules.md"),
            Path("knowledge/scope_and_policy.md"),
            Path("semantic/semantic_model.json"),
            Path("semantic/warehouse_model.json"),
            Path("rag/index/chunks.json"),
        ]
        existing_files = [path for path in relative_files if (self.root / path).exists()]
        for relative in existing_files:
            target = backup / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.root / relative, target)

        committed: list[Path] = []
        try:
            for relative in relative_files:
                source = stage / relative
                if not source.exists():
                    continue
                target = self.root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                temp = target.with_name(f".{target.name}.schema-sync-new")
                shutil.copy2(source, temp)
                os.replace(temp, target)
                committed.append(relative)
        except Exception:
            logger.exception("Schema metadata commit failed; restoring backup")
            for relative in committed:
                backup_file = backup / relative
                target = self.root / relative
                if backup_file.exists():
                    shutil.copy2(backup_file, target)
                else:
                    target.unlink(missing_ok=True)
            raise
        return backup, [str(item).replace("\\", "/") for item in committed]

    def _restore_backup(self, backup: Path, updated_files: list[str]) -> None:
        for relative_text in updated_files:
            relative = Path(relative_text)
            source = backup / relative
            target = self.root / relative
            if source.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            else:
                target.unlink(missing_ok=True)

    def apply_schema_changes(self) -> dict[str, Any]:
        with self._lock:
            state = self._load_state()
            snapshot = state.get("last_scan")
            diff = state.get("last_diff")
            if not snapshot:
                raise SchemaSyncError("Chưa có kết quả Scan Database để Apply.")
            self._assert_snapshot_current(snapshot)
            broken = (diff or {}).get("broken_relationships") or []
            pending = state.get("pending_relationships") or []
            expected_fingerprint = snapshot.get("fingerprint") or _snapshot_fingerprint(
                snapshot
            )
            if any(
                item.get("scan_fingerprint") != expected_fingerprint
                for item in pending
            ):
                raise SchemaSyncError(
                    "Có relationship được xác nhận từ lần scan cũ. "
                    "Hãy Kiểm tra và Xác nhận lại trước khi Apply."
                )
            replaced_ids = {
                item.get("replaces_relationship_id")
                for item in pending
                if item.get("replaces_relationship_id")
            }
            unresolved = [item for item in broken if item.get("id") not in replaced_ids]
            if unresolved:
                raise SchemaSyncError(
                    "Còn relationship chưa được Admin kiểm tra và xác nhận; chưa thể Cập nhật cho AI."
                )

            if state.get("confirmed_relationships"):
                confirmed = list(state["confirmed_relationships"])
            else:
                confirmed = list(
                    self._load_json("warehouse_model").get(
                        "admin_confirmed_relationships", []
                    )
                )
            merged_confirmed = self._merge_confirmed_relationships(
                confirmed, pending
            )

            stage = self.staging_root / uuid.uuid4().hex
            stage.mkdir(parents=True, exist_ok=False)
            try:
                report = self._build_stage(
                    stage, snapshot, pending, document_relationships=merged_confirmed
                )
                backup, updated_files = self._commit_stage(stage)
            except Exception:
                shutil.rmtree(stage, ignore_errors=True)
                raise
            shutil.rmtree(stage, ignore_errors=True)

            # The current scan is now the active baseline; recompute to show zero
            # structural drift after a successful apply.
            new_manifest = self._load_json("schema_manifest")
            new_warehouse = self._load_json("warehouse_model")
            new_diff = self.compare_schema(
                snapshot,
                manifest=new_manifest,
                warehouse=new_warehouse,
                confirmed_relationships=merged_confirmed,
            )
            applied_at = _now_iso()
            result = {
                "status": "applied",
                "applied_at": applied_at,
                "updated_files": updated_files,
                "backup_path": str(backup.relative_to(self.root)).replace("\\", "/"),
                **report,
            }
            state["last_diff"] = new_diff
            state["last_apply"] = result
            state["validations"] = {}
            state["pending_relationships"] = []
            state["confirmed_relationships"] = merged_confirmed
            try:
                self._save_state(state)
            except Exception:
                logger.exception("Schema sync state write failed; restoring active metadata backup")
                self._restore_backup(backup, updated_files)
                raise
            return result
