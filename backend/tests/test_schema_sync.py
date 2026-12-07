from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.openai_agent import get_runtime_tools
from app.tools import ToolService
from app.schema_sync import (
    SchemaSyncService,
    _snapshot_fingerprint,
    classify_relationship_metrics,
    extract_warehouse_relationships,
)
from semantic.warehouse_query_compiler import WarehouseQueryCompiler


BACKEND_ROOT = Path(__file__).resolve().parents[1]


def snapshot_from_manifest(manifest: dict) -> dict:
    tables = []
    for table in manifest.get("tables", []):
        columns = []
        for index, column in enumerate(table.get("columns", []), start=1):
            columns.append(
                {
                    "name": column["physical_name"],
                    "data_type": column.get("pg_type") or "text",
                    "normalized_type": column.get("pg_type") or "text",
                    "nullable": bool(column.get("nullable", True)),
                    "comment": column.get("description") or "",
                    "ordinal_position": index,
                }
            )
        tables.append(
            {
                "schema": table["schema"],
                "name": table["physical_name"],
                "object_type": table.get("object_type") or "table",
                "comment": table.get("description") or "",
                "columns": columns,
                "primary_key": table.get("primary_key"),
                "unique_constraints": table.get("unique_constraints") or [],
                "foreign_keys": table.get("foreign_keys") or [],
                "unique_indexes": table.get("unique_indexes") or [],
            }
        )
    schemas = sorted({item["schema"] for item in tables})
    return {
        "scanned_at": "2026-09-09T10:00:00+00:00",
        "database": "dh_demo",
        "schemas": schemas,
        "counts": {
            "schemas": len(schemas),
            "objects": len(tables),
            "tables": len(tables),
            "views": 0,
            "columns": sum(len(item["columns"]) for item in tables),
        },
        "tables": tables,
    }


def write_minimal_metadata(
    root: Path, manifest: dict, warehouse: dict, semantic: dict | None = None
) -> None:
    (root / "knowledge").mkdir(parents=True)
    (root / "semantic").mkdir(parents=True)
    (root / "rag/index").mkdir(parents=True)
    for filename in (
        "relationships.md",
        "data_model.md",
        "business_rules.md",
        "scope_and_policy.md",
    ):
        (root / "knowledge" / filename).write_text(
            f"# {filename}\n", encoding="utf-8"
        )
    (root / "knowledge/schema_manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    (root / "semantic/semantic_model.json").write_text(
        json.dumps(
            semantic or {"query_policy": {"max_rows": 100}, "marts": []}
        ),
        encoding="utf-8",
    )
    (root / "semantic/warehouse_model.json").write_text(
        json.dumps(warehouse), encoding="utf-8"
    )
    (root / "rag/index/chunks.json").write_text(
        json.dumps(
            {"embedding_provider": "lexical", "chunk_count": 0, "chunks": []}
        ),
        encoding="utf-8",
    )


class RecordingQueryDatabase:
    def __init__(self) -> None:
        self.queries: list[tuple[str, tuple]] = []

    def query(self, query: str, params: tuple = ()) -> list[dict]:
        self.queries.append((query, params))
        return [{"ok": True}]


class SQLiteQueryDatabase:
    """Execute compiler SQL against a real in-memory relational engine."""

    def __init__(self) -> None:
        self.connection_handle = sqlite3.connect(":memory:")
        self.connection_handle.row_factory = sqlite3.Row
        self.connection_handle.execute("ATTACH DATABASE ':memory:' AS test")
        self.queries: list[tuple[str, tuple]] = []

    def execute_script(self, script: str) -> None:
        self.connection_handle.executescript(script)

    def query(self, query: str, params: tuple = ()) -> list[dict]:
        self.queries.append((query, params))
        cursor = self.connection_handle.execute(query.replace("%s", "?"), params)
        return [dict(row) for row in cursor.fetchall()]


class WorkflowCursor:
    def __init__(self) -> None:
        self.relationship_query_index = 0
        self.executed: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None

    def execute(self, query, params=()) -> None:
        query_text = str(query)
        self.executed.append(query_text)
        if not query_text.lstrip().upper().startswith("EXPLAIN"):
            self.relationship_query_index += 1

    def fetchone(self) -> dict:
        if self.relationship_query_index == 1:
            return {"source_rows": 2, "source_non_null": 2, "matched_rows": 2}
        if self.relationship_query_index == 2:
            return {"target_non_null": 2, "target_distinct": 2}
        return {"joined_rows": 2}

    def fetchall(self) -> list[dict]:
        return []


class WorkflowConnection:
    def __init__(self, cursor: WorkflowCursor) -> None:
        self._cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None

    def cursor(self) -> WorkflowCursor:
        return self._cursor


class WorkflowDatabase(RecordingQueryDatabase):
    def __init__(self) -> None:
        super().__init__()
        self.cursor_instance = WorkflowCursor()

    def connection(self) -> WorkflowConnection:
        return WorkflowConnection(self.cursor_instance)


class FakeComposableSQL(str):
    def format(self, **kwargs):
        return FakeComposableSQL(super().format(**kwargs))


class FakePsycopgSQL:
    @staticmethod
    def SQL(value: str) -> FakeComposableSQL:
        return FakeComposableSQL(value)

    @staticmethod
    def Identifier(*parts: str) -> FakeComposableSQL:
        return FakeComposableSQL(
            ".".join('"' + part.replace('"', '""') + '"' for part in parts)
        )


class SchemaSyncScannerTests(unittest.TestCase):
    def test_assemble_snapshot_captures_pk_fk_and_unique(self) -> None:
        snapshot = SchemaSyncService._assemble_snapshot(
            database_name="demo",
            objects=[
                {"schema_name": "sales", "object_name": "orders", "object_type": "table", "table_comment": "Orders"},
                {"schema_name": "sales", "object_name": "customers", "object_type": "table", "table_comment": "Customers"},
            ],
            columns=[
                {"schema_name": "sales", "object_name": "orders", "column_name": "id", "data_type": "integer", "nullable": False, "column_comment": "", "ordinal_position": 1},
                {"schema_name": "sales", "object_name": "orders", "column_name": "customer_id", "data_type": "integer", "nullable": False, "column_comment": "", "ordinal_position": 2},
                {"schema_name": "sales", "object_name": "customers", "column_name": "id", "data_type": "integer", "nullable": False, "column_comment": "", "ordinal_position": 1},
            ],
            constraints=[
                {"schema_name": "sales", "object_name": "orders", "constraint_name": "orders_pkey", "constraint_type": "p", "columns": ["id"], "referenced_schema": None, "referenced_table": None, "referenced_columns": []},
                {"schema_name": "sales", "object_name": "orders", "constraint_name": "orders_customer_fk", "constraint_type": "f", "columns": ["customer_id"], "referenced_schema": "sales", "referenced_table": "customers", "referenced_columns": ["id"]},
                {"schema_name": "sales", "object_name": "customers", "constraint_name": "customers_pkey", "constraint_type": "p", "columns": ["id"], "referenced_schema": None, "referenced_table": None, "referenced_columns": []},
            ],
            indexes=[
                {"schema_name": "sales", "object_name": "customers", "index_name": "customers_pkey", "is_primary": True, "index_definition": "CREATE UNIQUE INDEX customers_pkey ON sales.customers USING btree (id)"}
            ],
        )
        orders = next(item for item in snapshot["tables"] if item["name"] == "orders")
        self.assertEqual(orders["primary_key"]["columns"], ["id"])
        self.assertEqual(orders["foreign_keys"][0]["referenced_table"], "customers")
        self.assertEqual(snapshot["counts"]["columns"], 3)


class SchemaDiffTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = json.loads((BACKEND_ROOT / "knowledge/schema_manifest.json").read_text(encoding="utf-8"))
        self.warehouse = json.loads((BACKEND_ROOT / "semantic/warehouse_model.json").read_text(encoding="utf-8"))
        self.snapshot = snapshot_from_manifest(self.manifest)
        self.service = SchemaSyncService(metadata_root=BACKEND_ROOT)

    def test_diff_detects_new_table_removed_column_and_datatype(self) -> None:
        first = self.snapshot["tables"][0]
        removed = first["columns"].pop()
        first["columns"][0]["data_type"] = "numeric(18,2)"
        self.snapshot["tables"].append(
            {"schema": "dw", "name": "new_table", "object_type": "table", "comment": "", "columns": [], "primary_key": None, "unique_constraints": [], "foreign_keys": [], "unique_indexes": []}
        )
        diff = self.service.compare_schema(self.snapshot, manifest=self.manifest, warehouse=self.warehouse)
        categories = {(item["action"], item["category"], item["object"]) for item in diff["changes"]}
        self.assertIn(("added", "table", "dw.new_table"), categories)
        self.assertIn(("removed", "column", f"{first['schema']}.{first['name']}.{removed['name']}"), categories)
        self.assertTrue(any(item["category"] == "datatype" for item in diff["changes"]))

    def test_diff_flags_broken_governed_join(self) -> None:
        relationship = extract_warehouse_relationships(self.warehouse)[0]
        table = next(
            item for item in self.snapshot["tables"]
            if item["schema"] == relationship["left_schema"] and item["name"] == relationship["left_table"]
        )
        table["columns"] = [item for item in table["columns"] if item["name"] != relationship["left_column"]]
        diff = self.service.compare_schema(self.snapshot, manifest=self.manifest, warehouse=self.warehouse)
        self.assertTrue(any(item["id"] == relationship["id"] for item in diff["broken_relationships"]))

    def test_diff_flags_join_when_endpoint_datatypes_become_incompatible(self) -> None:
        relationship = extract_warehouse_relationships(self.warehouse)[0]
        table = next(
            item
            for item in self.snapshot["tables"]
            if item["schema"] == relationship["left_schema"]
            and item["name"] == relationship["left_table"]
        )
        column = next(
            item
            for item in table["columns"]
            if item["name"] == relationship["left_column"]
        )
        column["data_type"] = "jsonb"
        column["normalized_type"] = "jsonb"
        diff = self.service.compare_schema(
            self.snapshot, manifest=self.manifest, warehouse=self.warehouse
        )
        broken = next(
            item
            for item in diff["broken_relationships"]
            if item["id"] == relationship["id"]
        )
        self.assertIn("Datatype", broken["reason"])

    def test_core_example_flags_join_when_leading_table_column_is_removed(self) -> None:
        manifest = {
            "policy": {"database_schemas": ["sales"]},
            "tables": [
                {
                    "schema": "sales",
                    "physical_name": "orders",
                    "columns": [
                        {"physical_name": "id", "pg_type": "integer"},
                        {"physical_name": "customer_id", "pg_type": "integer"},
                    ],
                },
                {
                    "schema": "sales",
                    "physical_name": "customers",
                    "columns": [{"physical_name": "id", "pg_type": "integer"}],
                },
            ],
        }
        warehouse = {
            "datasets": [
                {
                    "name": "Orders",
                    "from_sql": (
                        "sales.orders o LEFT JOIN sales.customers c "
                        "ON c.id = o.customer_id"
                    ),
                    "dimensions": [],
                    "metrics": [],
                }
            ]
        }
        snapshot = {
            "scanned_at": "2026-09-10T00:00:00+00:00",
            "schemas": ["sales"],
            "tables": [
                {
                    "schema": "sales",
                    "name": "orders",
                    "object_type": "table",
                    "columns": [
                        {"name": "id", "data_type": "integer", "nullable": False},
                        {
                            "name": "customer_code",
                            "data_type": "varchar",
                            "nullable": True,
                        },
                    ],
                },
                {
                    "schema": "sales",
                    "name": "customers",
                    "object_type": "table",
                    "columns": [
                        {"name": "id", "data_type": "integer", "nullable": False},
                        {"name": "code", "data_type": "varchar", "nullable": False},
                    ],
                },
            ],
        }
        diff = self.service.compare_schema(
            snapshot, manifest=manifest, warehouse=warehouse
        )
        self.assertEqual(len(diff["broken_relationships"]), 1)
        relationship = diff["broken_relationships"][0]
        self.assertEqual(relationship["source_table"], "orders")
        self.assertEqual(relationship["target_table"], "customers")


class WarehouseRelationshipParsingTests(unittest.TestCase):
    def test_leading_relation_is_parsed_and_business_direction_is_normalized(self) -> None:
        warehouse = {
            "datasets": [
                {
                    "name": "Orders",
                    "from_sql": (
                        "sales.orders o LEFT JOIN sales.customers c "
                        "ON c.id = o.customer_id"
                    ),
                }
            ]
        }
        relationship = extract_warehouse_relationships(warehouse)[0]
        self.assertEqual(relationship["source_side"], "right")
        self.assertEqual(relationship["source_table"], "orders")
        self.assertEqual(relationship["target_table"], "customers")
        self.assertEqual(
            SchemaSyncService._alias_map(warehouse["datasets"][0]["from_sql"]),
            {
                "o": {"schema": "sales", "table": "orders"},
                "c": {"schema": "sales", "table": "customers"},
            },
        )

    def test_replacement_preserves_alias_meaning_when_source_is_sql_right_side(self) -> None:
        warehouse = {
            "datasets": [
                {
                    "name": "Orders",
                    "from_sql": (
                        "sales.orders o LEFT JOIN sales.customers c "
                        "ON c.id = o.customer_id"
                    ),
                    "dimensions": [
                        {"name": "customer", "expression": "c.id"},
                        {"name": "order_customer", "expression": "o.customer_id"},
                    ],
                    "metrics": [],
                }
            ]
        }
        old = extract_warehouse_relationships(warehouse)[0]
        SchemaSyncService._replace_warehouse_relationship(
            warehouse,
            {
                "replaces": old,
                "source": {
                    "schema": "sales",
                    "table": "orders",
                    "column": "customer_code",
                },
                "target": {
                    "schema": "sales",
                    "table": "customers",
                    "column": "code",
                },
            },
        )
        dataset = warehouse["datasets"][0]
        self.assertIn("sales.orders o", dataset["from_sql"])
        self.assertIn("sales.customers c", dataset["from_sql"])
        self.assertIn("c.code = o.customer_code", dataset["from_sql"])
        self.assertEqual(dataset["dimensions"][0]["expression"], "c.code")
        self.assertEqual(
            dataset["dimensions"][1]["expression"], "o.customer_code"
        )

    def test_unaliased_relation_does_not_use_group_keyword_as_alias(self) -> None:
        aliases = SchemaSyncService._alias_map(
            "(SELECT id FROM sales.orders GROUP BY id) x "
            "LEFT JOIN sales.customers c ON c.id = x.id"
        )
        self.assertNotIn("group", aliases)
        self.assertEqual(aliases["orders"]["table"], "orders")

    def test_quoted_postgres_identifiers_remain_valid_after_mapping(self) -> None:
        warehouse = {
            "datasets": [
                {
                    "name": "Quoted",
                    "from_sql": (
                        '"Sales.Schema"."Order Items" o '
                        'LEFT JOIN "Sales.Schema"."Customers" c '
                        'ON c."Customer ID" = o."Customer ID"'
                    ),
                    "dimensions": [],
                    "metrics": [],
                }
            ]
        }
        old = extract_warehouse_relationships(warehouse)[0]
        SchemaSyncService._replace_warehouse_relationship(
            warehouse,
            {
                "replaces": old,
                "source": {
                    "schema": "Sales.Schema",
                    "table": "Order Items",
                    "column": "Customer Code",
                },
                "target": {
                    "schema": "Sales.Schema",
                    "table": "Customers",
                    "column": "Code",
                },
            },
        )
        self.assertIn(
            'c."Code" = o."Customer Code"',
            warehouse["datasets"][0]["from_sql"],
        )

    def test_merge_preserves_business_description_and_tracks_database_comment(self) -> None:
        manifest = {
            "policy": {"database_schemas": ["sales"]},
            "counts": {},
            "tables": [
                {
                    "sequence": 1,
                    "business_name": "Đơn hàng",
                    "physical_name": "orders",
                    "schema": "sales",
                    "table_type": "Fact",
                    "description": "Mô tả nghiệp vụ đã duyệt",
                    "columns": [
                        {
                            "business_name": "Mã đơn",
                            "physical_name": "id",
                            "pg_type": "integer",
                            "description": "Định nghĩa nghiệp vụ của mã đơn",
                        }
                    ],
                }
            ],
        }
        snapshot = {
            "scanned_at": "2026-09-10T00:00:00+00:00",
            "schemas": ["sales"],
            "tables": [
                {
                    "schema": "sales",
                    "name": "orders",
                    "object_type": "table",
                    "comment": "DBA technical table comment",
                    "columns": [
                        {
                            "name": "id",
                            "data_type": "integer",
                            "nullable": False,
                            "comment": "DBA technical column comment",
                            "ordinal_position": 1,
                        }
                    ],
                    "primary_key": None,
                    "foreign_keys": [],
                    "unique_constraints": [],
                    "unique_indexes": [],
                }
            ],
        }
        merged = SchemaSyncService._merge_manifest(manifest, snapshot)
        table = merged["tables"][0]
        self.assertEqual(table["description"], "Mô tả nghiệp vụ đã duyệt")
        self.assertEqual(table["database_comment"], "DBA technical table comment")
        self.assertEqual(table["table_type"], "Fact")
        self.assertEqual(
            table["columns"][0]["description"],
            "Định nghĩa nghiệp vụ của mã đơn",
        )
        self.assertEqual(
            table["columns"][0]["database_comment"],
            "DBA technical column comment",
        )


class SnapshotFreshnessTests(unittest.TestCase):
    def test_apply_guard_rejects_database_changed_after_scan(self) -> None:
        service = SchemaSyncService(metadata_root=BACKEND_ROOT)
        scanned = {"database": "demo", "schemas": ["sales"], "tables": []}
        scanned["fingerprint"] = _snapshot_fingerprint(scanned)
        changed = {
            "database": "demo",
            "schemas": ["sales"],
            "tables": [{"schema": "sales", "name": "orders", "columns": []}],
        }
        changed["fingerprint"] = _snapshot_fingerprint(changed)
        service._read_database_snapshot = lambda: changed  # type: ignore[method-assign]
        with self.assertRaisesRegex(Exception, "đã thay đổi"):
            service._assert_snapshot_current(scanned)


class RuntimeToolCatalogTests(unittest.TestCase):
    def test_model_tool_catalog_comes_from_active_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "knowledge").mkdir(parents=True)
            (root / "semantic").mkdir(parents=True)
            (root / "rag/index").mkdir(parents=True)
            (root / "knowledge/schema_manifest.json").write_text(
                "{}", encoding="utf-8"
            )
            (root / "knowledge/relationships.md").write_text("# rel", encoding="utf-8")
            (root / "rag/index/chunks.json").write_text(
                json.dumps({"chunks": []}), encoding="utf-8"
            )
            (root / "semantic/semantic_model.json").write_text(
                json.dumps(
                    {
                        "query_policy": {"max_rows": 100},
                        "marts": [
                            {
                                "name": "Current_Mart",
                                "dimensions": [{"name": "current_dim"}],
                                "metrics": [{"name": "current_metric"}],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (root / "semantic/warehouse_model.json").write_text(
                json.dumps(
                    {
                        "query_policy": {
                            "max_rows": 100,
                            "allowed_filter_operators": ["eq"],
                        },
                        "datasets": [
                            {
                                "name": "Current_Dataset",
                                "dimensions": [{"name": "current_field"}],
                                "metrics": [],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"METADATA_ROOT": str(root)}):
                tools = {item["name"]: item for item in get_runtime_tools()}
            self.assertEqual(
                tools["execute_query_plan"]["parameters"]["properties"]["source_name"]["enum"],
                ["Current_Mart", "Current_Dataset"],
            )
            self.assertIn("current_metric", tools["execute_query_plan"]["description"])
            self.assertIn(
                "current_field", tools["execute_query_plan"]["description"]
            )


class MetadataImpactPreviewTests(unittest.TestCase):
    def test_preview_reports_governed_assets_removed_by_schema_drift(self) -> None:
        service = SchemaSyncService(metadata_root=BACKEND_ROOT)
        snapshot = {"schemas": ["sales"], "tables": []}
        manifest = {
            "tables": [
                {
                    "schema": "sales",
                    "physical_name": "orders",
                    "columns": [{"physical_name": "id"}],
                }
            ]
        }
        semantic = {
            "marts": [
                {
                    "name": "Orders_Mart",
                    "physical_object": "sales.orders",
                    "dimensions": [{"name": "id", "column": "id"}],
                    "filter_fields": [],
                    "metrics": [],
                    "grain": ["id"],
                }
            ]
        }
        warehouse = {
            "datasets": [
                {
                    "name": "Orders",
                    "from_sql": "sales.orders o",
                    "dimensions": [{"name": "id", "expression": "o.id"}],
                    "metrics": [],
                }
            ]
        }
        impact = service._preview_metadata_impact(
            snapshot,
            manifest=manifest,
            semantic=semantic,
            warehouse=warehouse,
            pending=[],
        )
        self.assertEqual(impact["semantic"]["removed_marts"], ["Orders_Mart"])
        self.assertEqual(impact["warehouse"]["removed_datasets"], ["Orders"])


class RelationshipMetricTests(unittest.TestCase):
    def test_valid_relationship(self) -> None:
        result = classify_relationship_metrics(
            datatype_compatible=True,
            source_rows=1000,
            source_non_null=1000,
            matched_rows=997,
            target_non_null=500,
            target_distinct=500,
            joined_rows=1000,
        )
        self.assertTrue(result["can_confirm"])
        self.assertEqual(result["match_rate_pct"], 99.7)

    def test_duplicate_or_explosion_blocks_confirm(self) -> None:
        result = classify_relationship_metrics(
            datatype_compatible=True,
            source_rows=1000,
            source_non_null=1000,
            matched_rows=1000,
            target_non_null=500,
            target_distinct=200,
            joined_rows=15000,
        )
        self.assertFalse(result["can_confirm"])
        self.assertTrue(any(item["status"] == "error" for item in result["checks"]))


class ApplySafetyTests(unittest.TestCase):
    def test_core_example_replaces_governed_join_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "knowledge").mkdir(parents=True)
            (root / "semantic").mkdir(parents=True)
            (root / "rag/index").mkdir(parents=True)
            manifest = {
                "policy": {"database_schemas": ["sales"]},
                "counts": {},
                "tables": [
                    {
                        "sequence": 1,
                        "business_name": "Orders",
                        "physical_name": "orders",
                        "schema": "sales",
                        "table_type": "Fact",
                        "description": "",
                        "columns": [
                            {
                                "business_name": "id",
                                "physical_name": "id",
                                "pg_type": "integer",
                            },
                            {
                                "business_name": "customer_id",
                                "physical_name": "customer_id",
                                "pg_type": "integer",
                            },
                        ],
                    },
                    {
                        "sequence": 2,
                        "business_name": "Customers",
                        "physical_name": "customers",
                        "schema": "sales",
                        "table_type": "Dimension",
                        "description": "",
                        "columns": [
                            {
                                "business_name": "id",
                                "physical_name": "id",
                                "pg_type": "integer",
                            }
                        ],
                    },
                ],
            }
            warehouse = {
                "version": "1",
                "query_policy": {
                    "max_rows": 100,
                    "allowed_filter_operators": ["eq"],
                },
                "datasets": [
                    {
                        "name": "Orders",
                        "from_sql": (
                            "sales.orders o LEFT JOIN sales.customers c "
                            "ON c.id = o.customer_id"
                        ),
                        "dimensions": [
                            {"name": "order_id", "expression": "o.id"},
                            {"name": "customer_id", "expression": "c.id"},
                        ],
                        "metrics": [],
                    }
                ],
            }
            semantic = {"query_policy": {"max_rows": 100}, "marts": []}
            for filename in (
                "relationships.md",
                "data_model.md",
                "business_rules.md",
                "scope_and_policy.md",
            ):
                (root / "knowledge" / filename).write_text(
                    f"# {filename}\n", encoding="utf-8"
                )
            (root / "knowledge/schema_manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            (root / "semantic/semantic_model.json").write_text(
                json.dumps(semantic), encoding="utf-8"
            )
            (root / "semantic/warehouse_model.json").write_text(
                json.dumps(warehouse), encoding="utf-8"
            )
            (root / "rag/index/chunks.json").write_text(
                json.dumps(
                    {
                        "embedding_provider": "lexical",
                        "chunk_count": 0,
                        "chunks": [],
                    }
                ),
                encoding="utf-8",
            )

            snapshot = {
                "scanned_at": "2026-09-10T00:00:00+00:00",
                "database": "demo",
                "schemas": ["sales"],
                "counts": {
                    "schemas": 1,
                    "objects": 2,
                    "tables": 2,
                    "views": 0,
                    "columns": 4,
                },
                "tables": [
                    {
                        "schema": "sales",
                        "name": "orders",
                        "object_type": "table",
                        "comment": "",
                        "columns": [
                            {
                                "name": "id",
                                "data_type": "integer",
                                "nullable": False,
                                "comment": "",
                                "ordinal_position": 1,
                            },
                            {
                                "name": "customer_code",
                                "data_type": "varchar",
                                "nullable": True,
                                "comment": "",
                                "ordinal_position": 2,
                            },
                        ],
                        "primary_key": None,
                        "foreign_keys": [],
                        "unique_constraints": [],
                        "unique_indexes": [],
                    },
                    {
                        "schema": "sales",
                        "name": "customers",
                        "object_type": "table",
                        "comment": "",
                        "columns": [
                            {
                                "name": "id",
                                "data_type": "integer",
                                "nullable": False,
                                "comment": "",
                                "ordinal_position": 1,
                            },
                            {
                                "name": "code",
                                "data_type": "varchar",
                                "nullable": False,
                                "comment": "",
                                "ordinal_position": 2,
                            },
                        ],
                        "primary_key": None,
                        "foreign_keys": [],
                        "unique_constraints": [],
                        "unique_indexes": [],
                    },
                ],
            }
            service = SchemaSyncService(metadata_root=root)
            relationship = extract_warehouse_relationships(warehouse)[0]
            diff = service.compare_schema(
                snapshot, manifest=manifest, warehouse=warehouse
            )
            pending = {
                "id": "newrelationship1",
                "confirmed_at": "2026-09-10T00:01:00+00:00",
                "scan_fingerprint": _snapshot_fingerprint(snapshot),
                "source": {
                    "schema": "sales",
                    "table": "orders",
                    "column": "customer_code",
                    "data_type": "varchar",
                },
                "target": {
                    "schema": "sales",
                    "table": "customers",
                    "column": "code",
                    "data_type": "varchar",
                },
                "replaces_relationship_id": relationship["id"],
                "replaces": relationship,
                "validation": {
                    "match_rate_pct": 100.0,
                    "target_uniqueness_pct": 100.0,
                    "row_explosion_ratio": 1.0,
                    "checks": [],
                },
            }
            state = service._load_state()
            state["last_scan"] = snapshot
            state["last_diff"] = diff
            state["pending_relationships"] = [pending]
            service._save_state(state)

            result = service.apply_schema_changes()
            self.assertEqual(result["status"], "applied")
            updated_warehouse = json.loads(
                (root / "semantic/warehouse_model.json").read_text(encoding="utf-8")
            )
            self.assertIn(
                "c.code = o.customer_code",
                updated_warehouse["datasets"][0]["from_sql"],
            )
            self.assertEqual(service.get_changes()["diff"]["change_count"], 0)

    def test_apply_builds_rag_and_backup_before_commit(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            shutil.copytree(BACKEND_ROOT / "knowledge", root / "knowledge")
            shutil.copytree(BACKEND_ROOT / "semantic", root / "semantic")
            shutil.copytree(BACKEND_ROOT / "rag/index", root / "rag/index")
            manifest = json.loads((root / "knowledge/schema_manifest.json").read_text(encoding="utf-8"))
            snapshot = snapshot_from_manifest(manifest)
            service = SchemaSyncService(metadata_root=root)
            state = service._load_state()
            state["last_scan"] = snapshot
            state["last_diff"] = service.compare_schema(snapshot)
            service._save_state(state)

            result = service.apply_schema_changes()
            self.assertEqual(result["status"], "applied")
            self.assertTrue((root / result["backup_path"] / "knowledge/schema_manifest.json").exists())
            index = json.loads((root / "rag/index/chunks.json").read_text(encoding="utf-8"))
            self.assertGreater(index["chunk_count"], 0)
            self.assertEqual(service.get_changes()["diff"]["change_count"], 0)

    def test_manual_relationship_persists_across_apply_and_is_rechecked(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            shutil.copytree(BACKEND_ROOT / "knowledge", root / "knowledge")
            shutil.copytree(BACKEND_ROOT / "semantic", root / "semantic")
            shutil.copytree(BACKEND_ROOT / "rag/index", root / "rag/index")
            manifest = json.loads((root / "knowledge/schema_manifest.json").read_text(encoding="utf-8"))
            snapshot = snapshot_from_manifest(manifest)
            source_table = snapshot["tables"][0]
            target_table = snapshot["tables"][1]
            confirmed = {
                "id": "manualrel00000001",
                "confirmed_at": "2026-09-09T10:00:00+00:00",
                "source": {
                    "schema": source_table["schema"],
                    "table": source_table["name"],
                    "column": source_table["columns"][0]["name"],
                    "data_type": source_table["columns"][0]["data_type"],
                },
                "target": {
                    "schema": target_table["schema"],
                    "table": target_table["name"],
                    "column": target_table["columns"][0]["name"],
                    "data_type": target_table["columns"][0]["data_type"],
                },
                "replaces_relationship_id": None,
                "replaces": None,
                "validation": {
                    "match_rate_pct": 100.0,
                    "target_uniqueness_pct": 100.0,
                    "row_explosion_ratio": 1.0,
                    "checks": [],
                },
            }
            service = SchemaSyncService(metadata_root=root)
            state = service._load_state()
            state["last_scan"] = snapshot
            state["confirmed_relationships"] = [confirmed]
            state["last_diff"] = service.compare_schema(
                snapshot, confirmed_relationships=[confirmed]
            )
            service._save_state(state)

            service.apply_schema_changes()
            self.assertEqual(len(service.get_changes()["confirmed_relationships"]), 1)
            relationships_text = (root / "knowledge/relationships.md").read_text(encoding="utf-8")
            self.assertIn(confirmed["source"]["column"], relationships_text)
            warehouse = json.loads(
                (root / "semantic/warehouse_model.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                warehouse["admin_confirmed_relationships"][0]["id"],
                confirmed["id"],
            )
            rag_index = json.loads(
                (root / "rag/index/chunks.json").read_text(encoding="utf-8")
            )
            self.assertTrue(
                any(
                    item.get("kind") == "approved_relationship"
                    and item.get("title") == confirmed["id"]
                    for item in rag_index["chunks"]
                )
            )

            broken_snapshot = json.loads(json.dumps(snapshot))
            source = next(
                item for item in broken_snapshot["tables"]
                if item["schema"] == confirmed["source"]["schema"] and item["name"] == confirmed["source"]["table"]
            )
            source["columns"] = [
                item for item in source["columns"] if item["name"] != confirmed["source"]["column"]
            ]
            diff = service.compare_schema(
                broken_snapshot, confirmed_relationships=service.get_changes()["confirmed_relationships"]
            )
            self.assertTrue(any(item.get("id") == confirmed["id"] for item in diff["broken_relationships"]))


class QueryableMetadataAcceptanceTests(unittest.TestCase):
    @staticmethod
    def _base_manifest() -> dict:
        return {
            "policy": {"database_schemas": ["test"]},
            "counts": {},
            "tables": [
                {
                    "sequence": 1,
                    "business_name": "orders",
                    "physical_name": "orders",
                    "schema": "test",
                    "table_type": "Table",
                    "object_type": "table",
                    "description": "",
                    "columns": [
                        {
                            "business_name": "id",
                            "physical_name": "id",
                            "pg_type": "integer",
                            "nullable": False,
                        },
                        {
                            "business_name": "amount",
                            "physical_name": "amount",
                            "pg_type": "numeric",
                            "nullable": True,
                        },
                    ],
                    "primary_key": {"name": "orders_pkey", "columns": ["id"]},
                    "foreign_keys": [],
                    "unique_constraints": [],
                    "unique_indexes": [],
                }
            ],
        }

    @staticmethod
    def _base_warehouse() -> dict:
        return {
            "version": "1",
            "query_policy": {
                "max_rows": 100,
                "allowed_filter_operators": [
                    "eq", "ne", "gte", "lte", "gt", "lt", "contains"
                ],
            },
            "datasets": [
                {
                    "name": "Orders",
                    "from_sql": "test.orders o",
                    "dimensions": [
                        {"name": "id", "expression": "o.id"},
                        {"name": "amount", "expression": "o.amount"},
                    ],
                    "metrics": [
                        {"name": "order_count", "expression": "COUNT(*)"}
                    ],
                }
            ],
        }

    @staticmethod
    def _base_semantic() -> dict:
        return {
            "query_policy": {"max_rows": 100},
            "marts": [
                {
                    "name": "Orders_Mart",
                    "physical_object": "test.orders",
                    "dimensions": [
                        {"name": "id", "column": "id", "type": "number"},
                        {"name": "amount", "column": "amount", "type": "number"},
                    ],
                    "filter_fields": [],
                    "metrics": [
                        {"name": "order_count", "expression": "COUNT(*)"}
                    ],
                    "grain": ["id"],
                }
            ],
        }

    def _apply_snapshot(
        self, root: Path, manifest: dict, snapshot: dict, *, pending=None
    ) -> dict:
        service = SchemaSyncService(metadata_root=root)
        diff = service.compare_schema(snapshot)
        state = service._load_state()
        state["last_scan"] = snapshot
        state["last_diff"] = diff
        state["pending_relationships"] = list(pending or [])
        service._save_state(state)
        return service.apply_schema_changes()

    def test_new_table_becomes_queryable_in_compiler_runtime_and_db(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest = self._base_manifest()
            write_minimal_metadata(
                root, manifest, self._base_warehouse(), self._base_semantic()
            )
            snapshot = snapshot_from_manifest(manifest)
            snapshot["tables"].append(
                {
                    "schema": "test",
                    "name": "new_table",
                    "object_type": "table",
                    "comment": "",
                    "columns": [
                        {"name": "id", "data_type": "integer", "nullable": False, "comment": "", "ordinal_position": 1},
                        {"name": "code", "data_type": "text", "nullable": True, "comment": "", "ordinal_position": 2},
                        {"name": "note", "data_type": "text", "nullable": True, "comment": "", "ordinal_position": 3},
                    ],
                    "primary_key": {"name": "new_table_pkey", "columns": ["id"]},
                    "foreign_keys": [],
                    "unique_constraints": [],
                    "unique_indexes": [],
                }
            )
            result = self._apply_snapshot(root, manifest, snapshot)
            self.assertIn("Physical__test__new_table", result["warehouse"]["added_datasets"])

            active_manifest = json.loads(
                (root / "knowledge/schema_manifest.json").read_text(encoding="utf-8")
            )
            self.assertTrue(
                any(
                    item["schema"] == "test" and item["physical_name"] == "new_table"
                    for item in active_manifest["tables"]
                )
            )
            compiler = WarehouseQueryCompiler(root / "semantic/warehouse_model.json")
            sql, _, _ = compiler.compile(
                {
                    "dataset": "Physical__test__new_table",
                    "dimensions": ["id", "code", "note"],
                }
            )
            self.assertIn('FROM "test"."new_table" src', sql)

            database = SQLiteQueryDatabase()
            database.execute_script(
                """
                CREATE TABLE test.new_table (id INTEGER, code TEXT, note TEXT);
                INSERT INTO test.new_table VALUES (1, 'R-01', 'accepted');
                """
            )
            with patch.dict(os.environ, {"METADATA_ROOT": str(root)}):
                tools = {item["name"]: item for item in get_runtime_tools()}
                self.assertIn(
                    "Physical__test__new_table",
                    tools["execute_query_plan"]["parameters"]["properties"]["source_name"]["enum"],
                )
                response = ToolService(db=database).query_warehouse(
                    "Physical__test__new_table", dimensions=["id", "code", "note"]
                )
            self.assertEqual(
                response.rows, [{"id": 1, "code": "R-01", "note": "accepted"}]
            )
            self.assertIn('"test"."new_table"', database.queries[-1][0])

    def test_new_column_updates_warehouse_semantic_runtime_and_group_query(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest = self._base_manifest()
            write_minimal_metadata(
                root, manifest, self._base_warehouse(), self._base_semantic()
            )
            snapshot = snapshot_from_manifest(manifest)
            snapshot["tables"][0]["columns"].append(
                {
                    "name": "order_note",
                    "data_type": "text",
                    "nullable": True,
                    "comment": "",
                    "ordinal_position": 3,
                }
            )
            self._apply_snapshot(root, manifest, snapshot)
            warehouse = json.loads(
                (root / "semantic/warehouse_model.json").read_text(encoding="utf-8")
            )
            orders = next(item for item in warehouse["datasets"] if item["name"] == "Orders")
            self.assertIn("order_note", {item["name"] for item in orders["dimensions"]})
            semantic = json.loads(
                (root / "semantic/semantic_model.json").read_text(encoding="utf-8")
            )
            mart = next(item for item in semantic["marts"] if item["name"] == "Orders_Mart")
            self.assertIn("order_note", {item["name"] for item in mart["dimensions"]})

            compiler = WarehouseQueryCompiler(root / "semantic/warehouse_model.json")
            sql, params, _ = compiler.compile(
                {
                    "dataset": "Orders",
                    "dimensions": ["order_note"],
                    "metrics": ["order_count"],
                    "filters": [{"field": "order_note", "operator": "contains", "value": "urgent"}],
                }
            )
            self.assertIn('o."order_note" AS order_note', sql)
            self.assertIn('GROUP BY o."order_note"', sql)
            self.assertEqual(params, ("%urgent%",))

            database = SQLiteQueryDatabase()
            database.execute_script(
                """
                CREATE TABLE test.orders (id INTEGER, amount NUMERIC, order_note TEXT);
                INSERT INTO test.orders VALUES (1, 10, 'urgent'), (2, 20, 'normal');
                """
            )
            with patch.dict(os.environ, {"METADATA_ROOT": str(root)}):
                runtime = {item["name"]: item for item in get_runtime_tools()}
                self.assertIn("order_note", runtime["execute_query_plan"]["description"])
                result = ToolService(db=database).query_warehouse(
                    "Orders",
                    dimensions=["order_note"],
                    metrics=["order_count"],
                )
            self.assertCountEqual(
                result.rows,
                [
                    {"order_note": "normal", "order_count": 1},
                    {"order_note": "urgent", "order_count": 1},
                ],
            )

    def test_new_manual_relationship_becomes_executable_join(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest = self._base_manifest()
            manifest["tables"][0]["columns"].append(
                {"business_name": "customer_code", "physical_name": "customer_code", "pg_type": "text", "nullable": True}
            )
            manifest["tables"].append(
                {
                    "sequence": 2,
                    "business_name": "customers",
                    "physical_name": "customers",
                    "schema": "test",
                    "table_type": "Table",
                    "object_type": "table",
                    "description": "",
                    "columns": [
                        {"business_name": "id", "physical_name": "id", "pg_type": "integer", "nullable": False},
                        {"business_name": "code", "physical_name": "code", "pg_type": "text", "nullable": False},
                    ],
                    "primary_key": {"name": "customers_pkey", "columns": ["id"]},
                    "foreign_keys": [],
                    "unique_constraints": [{"name": "customers_code_key", "columns": ["code"]}],
                    "unique_indexes": [],
                }
            )
            write_minimal_metadata(root, manifest, self._base_warehouse())
            snapshot = snapshot_from_manifest(manifest)
            relationship = {
                "id": "manualjoin000001",
                "confirmed_at": "2026-09-10T00:00:00+00:00",
                "scan_fingerprint": _snapshot_fingerprint(snapshot),
                "source": {"schema": "test", "table": "orders", "column": "customer_code", "data_type": "text"},
                "target": {"schema": "test", "table": "customers", "column": "code", "data_type": "text"},
                "replaces_relationship_id": None,
                "replaces": None,
                "validation": {"match_rate_pct": 100.0, "target_uniqueness_pct": 100.0, "row_explosion_ratio": 1.0, "checks": []},
            }
            self._apply_snapshot(root, manifest, snapshot, pending=[relationship])
            warehouse = json.loads(
                (root / "semantic/warehouse_model.json").read_text(encoding="utf-8")
            )
            joined = next(
                item for item in warehouse["datasets"]
                if item.get("relationship_id") == relationship["id"]
            )
            self.assertIn(
                'LEFT JOIN "test"."customers" tgt ON tgt."code" = src."customer_code"',
                joined["from_sql"],
            )
            compiler = WarehouseQueryCompiler(root / "semantic/warehouse_model.json")
            sql, _, _ = compiler.compile(
                {"dataset": joined["name"], "dimensions": ["customer_code", "code"]}
            )
            self.assertIn('LEFT JOIN "test"."customers"', sql)

            database = SQLiteQueryDatabase()
            database.execute_script(
                """
                CREATE TABLE test.orders (
                    id INTEGER, amount NUMERIC, customer_code TEXT
                );
                CREATE TABLE test.customers (id INTEGER, code TEXT);
                INSERT INTO test.orders VALUES (1, 10, 'C-01');
                INSERT INTO test.customers VALUES (9, 'C-01');
                """
            )
            with patch.dict(os.environ, {"METADATA_ROOT": str(root)}):
                result = ToolService(db=database).query_warehouse(
                    joined["name"], dimensions=["customer_code", "code"]
                )
            self.assertEqual(
                result.rows, [{"customer_code": "C-01", "code": "C-01"}]
            )
            rag = json.loads((root / "rag/index/chunks.json").read_text(encoding="utf-8"))
            self.assertTrue(
                any(item.get("kind") == "approved_relationship" for item in rag["chunks"])
            )

    def test_fk_drift_blocks_apply_even_when_old_columns_still_exist(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest = self._base_manifest()
            orders = manifest["tables"][0]
            orders["columns"].extend(
                [
                    {"business_name": "customer_id", "physical_name": "customer_id", "pg_type": "integer", "nullable": True},
                    {"business_name": "customer_code", "physical_name": "customer_code", "pg_type": "text", "nullable": True},
                ]
            )
            orders["foreign_keys"] = [
                {"name": "orders_customer_fk", "columns": ["customer_id"], "referenced_schema": "test", "referenced_table": "customers", "referenced_columns": ["id"]}
            ]
            manifest["tables"].append(
                {
                    "sequence": 2,
                    "business_name": "customers",
                    "physical_name": "customers",
                    "schema": "test",
                    "table_type": "Table",
                    "object_type": "table",
                    "description": "",
                    "columns": [
                        {"business_name": "id", "physical_name": "id", "pg_type": "integer", "nullable": False},
                        {"business_name": "code", "physical_name": "code", "pg_type": "text", "nullable": False},
                    ],
                    "primary_key": {"name": "customers_pkey", "columns": ["id"]},
                    "foreign_keys": [],
                    "unique_constraints": [{"name": "customers_code_key", "columns": ["code"]}],
                    "unique_indexes": [],
                }
            )
            warehouse = self._base_warehouse()
            warehouse["datasets"][0]["from_sql"] = (
                "test.orders o LEFT JOIN test.customers c ON c.id = o.customer_id"
            )
            warehouse["datasets"][0]["dimensions"].extend(
                [
                    {"name": "customer_id", "expression": "o.customer_id"},
                    {"name": "customer_code", "expression": "o.customer_code"},
                    {"name": "customer", "expression": "c.id"},
                ]
            )
            write_minimal_metadata(root, manifest, warehouse)
            snapshot = snapshot_from_manifest(manifest)
            snapshot["tables"][0]["foreign_keys"] = [
                {"name": "orders_customer_code_fk", "columns": ["customer_code"], "referenced_schema": "test", "referenced_table": "customers", "referenced_columns": ["code"]}
            ]
            service = SchemaSyncService(metadata_root=root)
            diff = service.compare_schema(snapshot)
            governed = extract_warehouse_relationships(warehouse)[0]
            broken = next(item for item in diff["broken_relationships"] if item["id"] == governed["id"])
            self.assertTrue(broken["needs_review"])
            self.assertEqual(broken["drift_category"], "foreign_key")

            state = service._load_state()
            state["last_scan"] = snapshot
            state["last_diff"] = diff
            service._save_state(state)
            with self.assertRaisesRegex(Exception, "chưa được Admin"):
                service.apply_schema_changes()

            replacement = {
                "id": "fkreplacement001",
                "confirmed_at": "2026-09-10T00:00:00+00:00",
                "scan_fingerprint": _snapshot_fingerprint(snapshot),
                "source": {"schema": "test", "table": "orders", "column": "customer_code", "data_type": "text"},
                "target": {"schema": "test", "table": "customers", "column": "code", "data_type": "text"},
                "replaces_relationship_id": governed["id"],
                "replaces": governed,
                "validation": {"match_rate_pct": 100.0, "target_uniqueness_pct": 100.0, "row_explosion_ratio": 1.0, "checks": []},
            }
            state = service._load_state()
            state["pending_relationships"] = [replacement]
            service._save_state(state)
            result = service.apply_schema_changes()
            self.assertEqual(result["status"], "applied")
            active = json.loads(
                (root / "semantic/warehouse_model.json").read_text(encoding="utf-8")
            )
            from_sql = next(item for item in active["datasets"] if item["name"] == "Orders")["from_sql"]
            self.assertIn("c.code = o.customer_code", from_sql)
            self.assertNotIn("c.id = o.customer_id", from_sql)

    def test_e2e_scan_confirm_apply_reload_and_new_chat_query(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest = self._base_manifest()
            manifest["tables"].append(
                {
                    "sequence": 2,
                    "business_name": "customers",
                    "physical_name": "customers",
                    "schema": "test",
                    "table_type": "Table",
                    "object_type": "table",
                    "description": "",
                    "columns": [
                        {"business_name": "code", "physical_name": "code", "pg_type": "text", "nullable": False}
                    ],
                    "primary_key": None,
                    "foreign_keys": [],
                    "unique_constraints": [{"name": "customers_code_key", "columns": ["code"]}],
                    "unique_indexes": [],
                }
            )
            write_minimal_metadata(
                root, manifest, self._base_warehouse(), self._base_semantic()
            )
            snapshot = snapshot_from_manifest(manifest)
            snapshot["tables"][0]["columns"].extend(
                [
                    {"name": "customer_code", "data_type": "text", "nullable": True, "comment": "", "ordinal_position": 3},
                    {"name": "order_note", "data_type": "text", "nullable": True, "comment": "", "ordinal_position": 4},
                ]
            )
            snapshot["tables"].append(
                {
                    "schema": "test",
                    "name": "return_header",
                    "object_type": "table",
                    "comment": "",
                    "columns": [
                        {"name": "return_id", "data_type": "integer", "nullable": False, "comment": "", "ordinal_position": 1},
                        {"name": "note", "data_type": "text", "nullable": True, "comment": "", "ordinal_position": 2},
                    ],
                    "primary_key": {"name": "return_header_pkey", "columns": ["return_id"]},
                    "foreign_keys": [],
                    "unique_constraints": [],
                    "unique_indexes": [],
                }
            )
            snapshot["fingerprint"] = _snapshot_fingerprint(snapshot)
            database = WorkflowDatabase()
            service = SchemaSyncService(db=database, metadata_root=root)
            service._read_database_snapshot = lambda: json.loads(json.dumps(snapshot))  # type: ignore[method-assign]

            scan_result = service.scan_database_schema()
            self.assertGreater(scan_result["diff"]["change_count"], 0)
            with patch.dict(
                sys.modules,
                {"psycopg": SimpleNamespace(sql=FakePsycopgSQL)},
            ):
                validation = service.test_relationship(
                    source_schema="test",
                    source_table="orders",
                    source_column="customer_code",
                    target_schema="test",
                    target_table="customers",
                    target_column="code",
                )
            self.assertTrue(validation["can_confirm"])
            service.save_relationship(validation["validation_id"])
            applied = service.apply_schema_changes()
            self.assertEqual(applied["status"], "applied")
            self.assertTrue(
                any(
                    query.lstrip().upper().startswith("EXPLAIN SELECT")
                    and 'LEFT JOIN "test"."customers"' in query
                    for query in database.cursor_instance.executed
                )
            )

            warehouse = json.loads(
                (root / "semantic/warehouse_model.json").read_text(encoding="utf-8")
            )
            relationship_dataset = next(
                item for item in warehouse["datasets"]
                if item.get("origin") == "schema_sync_relationship"
            )
            query_database = SQLiteQueryDatabase()
            query_database.execute_script(
                """
                CREATE TABLE test.orders (
                    id INTEGER, amount NUMERIC, customer_code TEXT, order_note TEXT
                );
                CREATE TABLE test.customers (code TEXT);
                CREATE TABLE test.return_header (return_id INTEGER, note TEXT);
                INSERT INTO test.orders VALUES (1, 10, 'C-01', 'urgent');
                INSERT INTO test.customers VALUES ('C-01');
                INSERT INTO test.return_header VALUES (7, 'returned');
                """
            )
            with patch.dict(os.environ, {"METADATA_ROOT": str(root)}):
                new_chat_runtime = ToolService(db=query_database)
                table_result = new_chat_runtime.query_warehouse(
                    "Physical__test__return_header", dimensions=["return_id", "note"]
                )
                column_result = new_chat_runtime.query_warehouse(
                    "Orders", dimensions=["order_note"]
                )
                join_result = new_chat_runtime.query_warehouse(
                    relationship_dataset["name"], dimensions=["customer_code", "code"]
                )
            self.assertEqual(table_result.rows[0]["return_id"], 7)
            self.assertEqual(column_result.rows[0]["order_note"], "urgent")
            self.assertEqual(join_result.rows[0]["code"], "C-01")
            self.assertIn('LEFT JOIN "test"."customers"', join_result.sql)


class SecurityContractTests(unittest.TestCase):
    def test_all_schema_admin_routes_require_admin(self) -> None:
        source = (BACKEND_ROOT / "app/main.py").read_text(encoding="utf-8")
        route_names = [
            "admin_schema_scan",
            "admin_schema_changes",
            "admin_schema_relationship_test",
            "admin_schema_relationship_save",
            "admin_schema_apply",
        ]
        for index, name in enumerate(route_names):
            start = source.index(f"def {name}(")
            end = source.find("\n\n@app.", start)
            block = source[start : end if end != -1 else None]
            self.assertIn("Depends(require_admin)", block, name)

    def test_apply_reports_conversation_refresh_on_next_message(self) -> None:
        source = (BACKEND_ROOT / "app/main.py").read_text(encoding="utf-8")
        start = source.index("def admin_schema_apply(")
        end = source.find("\n\n@app.", start)
        block = source[start : end if end != -1 else None]
        self.assertIn(
            'result["conversation_context"] = "refresh_on_next_message"',
            block,
        )


if __name__ == "__main__":
    unittest.main()
