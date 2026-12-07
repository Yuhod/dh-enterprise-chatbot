from __future__ import annotations

import json
import unittest
from pathlib import Path

from rag.retriever import HybridRetriever
from semantic.query_compiler import MartQueryCompiler
from semantic.plan_validator import BusinessPlanValidator
from semantic.validator import SemanticValidationError
from semantic.warehouse_query_compiler import WarehouseQueryCompiler
from app.tools import ToolService


ROOT = Path(__file__).resolve().parents[1]


class FullScopeTests(unittest.TestCase):
    def test_manifest_has_full_canonical_scope(self):
        manifest = json.loads((ROOT / "knowledge" / "schema_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["counts"]["tables"], 49)
        self.assertEqual(manifest["counts"]["dw_tables"], 45)
        self.assertEqual(manifest["counts"]["mart_tables"], 4)
        self.assertEqual(manifest["counts"]["columns"], 267)
        self.assertTrue(any(table["business_name"] == "Fact_Artist_Assignment" for table in manifest["tables"]))

    def test_rag_retrieves_roi_and_table_columns(self):
        retriever = HybridRetriever.from_file(ROOT / "rag" / "index" / "chunks.json")
        roi = retriever.search("ROI được định nghĩa như thế nào", top_k=3)
        table = retriever.search("Mart Resource Channel có những cột nào", top_k=3)
        self.assertTrue(any(hit.title == "roi_pct" for hit in roi))
        self.assertTrue(any(hit.title == "Mart_Resource_Channel" for hit in table))

    def test_rag_retrieves_warehouse_dataset(self):
        retriever = HybridRetriever.from_file(ROOT / "rag" / "index" / "chunks.json")
        hits = retriever.search(
            "Top ISRC theo lượt stream trên từng nền tảng", top_k=5
        )
        self.assertTrue(any(hit.title == "Distro_Performance" for hit in hits))

    def test_query_compiler_whitelists_identifiers(self):
        compiler = MartQueryCompiler(ROOT / "semantic" / "semantic_model.json")
        sql, params, source = compiler.compile(
            {
                "mart": "Mart_Resource_Channel",
                "dimensions": ["project", "metric_month"],
                "metrics": ["revenue", "views"],
                "filters": [{"field": "project", "operator": "eq", "value": "Deep House"}],
                "order_by": [{"field": "revenue", "direction": "desc"}],
                "limit": 10,
            }
        )
        self.assertEqual(source, "mart.mart_resource_channel")
        self.assertIn("GROUP BY project, metric_month", sql)
        self.assertEqual(params, ("Deep House",))

    def test_query_compiler_blocks_unknown_field(self):
        compiler = MartQueryCompiler(ROOT / "semantic" / "semantic_model.json")
        with self.assertRaises(SemanticValidationError):
            compiler.compile({"mart": "Mart_Resource_Channel", "dimensions": ["password"], "metrics": []})

    def test_mart_compiler_supports_recent_months_derived_metric_and_having(self):
        compiler = MartQueryCompiler(ROOT / "semantic" / "semantic_model.json")
        sql, params, source = compiler.compile(
            {
                "mart": "Mart_Team_Usage",
                "dimensions": ["team"],
                "metrics": ["revenue_per_used_resource"],
                "filters": [],
                "metric_filters": [
                    {"metric": "revenue_per_used_resource", "operator": "gt", "value": "0"}
                ],
                "order_by": [
                    {"field": "revenue_per_used_resource", "direction": "desc"}
                ],
                "last_n_months": 6,
                "limit": 10,
            }
        )
        self.assertEqual(source, "mart.mart_team_usage")
        self.assertIn("interval '1 month'", sql)
        self.assertIn("HAVING", sql)
        self.assertIn("SUM(revenue) / NULLIF(SUM(usage_resources), 0)", sql)
        self.assertEqual(params, (6, "0"))

    def test_warehouse_compiler_builds_safe_distro_query(self):
        compiler = WarehouseQueryCompiler(ROOT / "semantic" / "warehouse_model.json")
        sql, params, source = compiler.compile(
            {
                "dataset": "Distro_Performance",
                "dimensions": ["platform", "artist", "isrc"],
                "metrics": ["revenue", "streams"],
                "filters": [
                    {"field": "metric_month", "operator": "gte", "value": "2026-07-01"},
                    {"field": "metric_month", "operator": "lte", "value": "2026-09-30"},
                ],
                "metric_filters": [],
                "order_by": [{"field": "revenue", "direction": "desc"}],
                "last_n_months": None,
                "limit": 10,
            }
        )
        self.assertEqual(source, "warehouse:Distro_Performance")
        self.assertIn("fact_revenue_distro", sql)
        self.assertIn("fact_view_stream_distro", sql)
        self.assertIn("FULL OUTER JOIN", sql)
        self.assertEqual(params, ("2026-07-01", "2026-09-30"))

    def test_warehouse_compiler_preaggregates_youtube_facts(self):
        compiler = WarehouseQueryCompiler(ROOT / "semantic" / "warehouse_model.json")
        sql, params, _ = compiler.compile(
            {
                "dataset": "Youtube_Performance",
                "dimensions": ["channel_name"],
                "metrics": ["revenue", "views", "rpm"],
                "filters": [],
                "metric_filters": [],
                "order_by": [{"field": "revenue", "direction": "desc"}],
                "last_n_months": 6,
                "limit": 100,
            }
        )
        self.assertIn("GROUP BY video_id", sql)
        self.assertIn("FULL OUTER JOIN", sql)
        self.assertIn("NULLIF", sql)
        self.assertEqual(params, (6,))

    def test_warehouse_compiler_blocks_unknown_dataset_and_field(self):
        compiler = WarehouseQueryCompiler(ROOT / "semantic" / "warehouse_model.json")
        with self.assertRaises(SemanticValidationError):
            compiler.compile({"dataset": "Raw_SQL", "dimensions": ["password"]})
        with self.assertRaises(SemanticValidationError):
            compiler.compile(
                {"dataset": "Project_Hierarchy", "dimensions": ["password"], "metrics": []}
            )

    def test_every_warehouse_dataset_compiles_representative_query(self):
        config = json.loads(
            (ROOT / "semantic" / "warehouse_model.json").read_text(encoding="utf-8")
        )
        compiler = WarehouseQueryCompiler(ROOT / "semantic" / "warehouse_model.json")
        self.assertEqual(len(config["datasets"]), 13)
        for dataset in config["datasets"]:
            dimensions = [dataset["dimensions"][0]["name"]]
            metrics = [dataset["metrics"][0]["name"]] if dataset["metrics"] else []
            sql, _, source = compiler.compile(
                {
                    "dataset": dataset["name"],
                    "dimensions": dimensions,
                    "metrics": metrics,
                    "filters": [],
                    "metric_filters": [],
                    "order_by": [],
                    "last_n_months": None,
                    "limit": 5,
                }
            )
            self.assertTrue(sql.startswith("SELECT"), dataset["name"])
            self.assertEqual(source, f"warehouse:{dataset['name']}")

    def test_resource_video_and_distribution_sla_join_paths_compile(self):
        compiler = WarehouseQueryCompiler(ROOT / "semantic" / "warehouse_model.json")
        lineage_sql, _, _ = compiler.compile(
            {
                "dataset": "Resource_Video_Lineage",
                "dimensions": ["resource_id", "video_id", "channel_name"],
                "metrics": [],
                "filters": [{"field": "resource_id", "operator": "eq", "value": "DH00001"}],
                "metric_filters": [], "order_by": [], "last_n_months": None, "limit": 100,
            }
        )
        sla_sql, _, _ = compiler.compile(
            {
                "dataset": "Distribution_SLA",
                "dimensions": ["resource_id", "project_name"],
                "metrics": ["avg_distribution_sla_days"],
                "filters": [], "metric_filters": [], "order_by": [],
                "last_n_months": None, "limit": 100,
            }
        )
        self.assertIn("bridge_editing_vid", lineage_sql)
        self.assertIn("fact_purchase_order_detail", sla_sql)
        self.assertIn("po_confirmed_date", sla_sql)

    def test_business_plan_repairs_wrong_source_and_adds_human_names(self):
        validator = BusinessPlanValidator(
            ROOT / "semantic" / "semantic_model.json",
            ROOT / "semantic" / "warehouse_model.json",
        )
        hierarchy = validator.prepare(
            "Các kho thuộc từng dự án con của Classical",
            {
                "source_kind": "mart", "source_name": "Mart_Resource_Channel",
                "dimensions": ["project"], "metrics": [], "filters": [],
                "metric_filters": [], "order_by": [], "limit": 100,
                "last_n_months": None,
            },
        )
        self.assertEqual(hierarchy.source_name, "Project_Hierarchy")
        self.assertIn("repository_name", hierarchy.dimensions)
        lineage = validator.prepare(
            "Từ DH00040 truy ra video và kênh đang sử dụng tài nguyên",
            {
                "source_kind": "warehouse", "source_name": "Resource_Catalog",
                "dimensions": ["resource_id"], "metrics": [], "filters": [],
                "metric_filters": [], "order_by": [], "limit": 100,
                "last_n_months": None,
            },
        )
        self.assertEqual(lineage.source_name, "Resource_Video_Lineage")
        self.assertIn("video_name", lineage.dimensions)
        self.assertIn("channel_name", lineage.dimensions)

    def test_business_plan_enforces_growth_filter_and_usage_source(self):
        validator = BusinessPlanValidator(
            ROOT / "semantic" / "semantic_model.json",
            ROOT / "semantic" / "warehouse_model.json",
        )
        decline = validator.prepare(
            "Tài nguyên có doanh thu giảm trên 20% tháng 8/2026",
            {
                "source_kind": "warehouse", "source_name": "Resource_Revenue",
                "dimensions": [], "metrics": ["revenue"], "filters": [],
                "metric_filters": [], "order_by": [], "limit": 100,
                "last_n_months": None,
            },
        )
        self.assertEqual(decline.source_name, "Mart_Resource_Channel")
        self.assertIn("resource_name", decline.dimensions)
        self.assertIn("growth_revenue_pct", decline.metrics)
        self.assertEqual(decline.metric_filters[0].value, -20.0)
        usage = validator.prepare(
            "3 team có tỷ lệ sử dụng thấp nhất tháng 8/2026",
            {
                "source_kind": "mart", "source_name": "Mart_Team_Usage",
                "dimensions": ["team"], "metrics": ["usage_rate_pct"],
                "filters": [], "metric_filters": [], "order_by": [],
                "limit": 3, "last_n_months": None,
            },
        )
        self.assertEqual(usage.source_name, "Distribution_Usage")
        self.assertEqual(usage.order_by[0].direction, "asc")

    def test_cross_source_revenue_supports_resource_type(self):
        config = json.loads(
            (ROOT / "semantic" / "warehouse_model.json").read_text(encoding="utf-8")
        )
        dataset = next(item for item in config["datasets"] if item["name"] == "Cross_Source_Revenue")
        self.assertIn("resource_type", {item["name"] for item in dataset["dimensions"]})
        self.assertIn("dim_purchased_resource", dataset["from_sql"])

    def test_unified_query_tool_validates_plan_before_execution(self):
        class CaptureDatabase:
            def __init__(self):
                self.calls = []

            def query(self, sql, params=()):
                self.calls.append((sql, params))
                return [
                    {
                        "resource_id": "DH00001",
                        "resource_name": "Track 01",
                        "growth_revenue_pct": -25.0,
                    }
                ]

        database = CaptureDatabase()
        result = ToolService(db=database).execute_query_plan(
            question="Tài nguyên có doanh thu giảm trên 20% tháng 8/2026",
            source_kind="warehouse",
            source_name="Resource_Revenue",
            dimensions=[],
            metrics=["revenue"],
            filters=[],
            metric_filters=[],
            order_by=[],
            limit=100,
        )
        self.assertEqual(result.tool, "execute_query_plan")
        self.assertEqual(result.query_plan.source_name, "Mart_Resource_Channel")
        self.assertIn("resource_name", result.query_plan.dimensions)
        self.assertIn("HAVING", result.sql)
        self.assertIn("resource_name IS NOT NULL", result.sql)

    def test_compilers_exclude_null_business_dimensions(self):
        compiler = WarehouseQueryCompiler(ROOT / "semantic" / "warehouse_model.json")
        sql, _, _ = compiler.compile(
            {
                "dataset": "Resource_Video_Lineage",
                "dimensions": ["video_id", "video_name"],
                "metrics": ["resource_count"],
                "filters": [], "metric_filters": [], "order_by": [],
                "last_n_months": None, "limit": 10,
                "exclude_null_dimensions": True,
            }
        )
        self.assertIn("v.video_name IS NOT NULL", sql)

    def test_all_advanced_analytics_templates_generate_read_only_sql(self):
        class CaptureDatabase:
            def __init__(self):
                self.calls = []

            def query(self, sql, params=()):
                self.calls.append((sql, params))
                return []

        analyses = [
            "team_declining_usage_rising_revenue",
            "team_revenue_growth_contribution",
            "resource_high_views_low_rpm",
            "top_resource_revenue_contribution",
            "resource_revenue_pareto",
            "project_high_rpm_below_average_views",
            "resource_acceptance_cohort",
            "resource_revenue_anomaly",
            "sla_vs_revenue_growth",
            "sla_contribution_drilldown",
            "project_roi",
        ]
        database = CaptureDatabase()
        service = ToolService(db=database)
        for analysis in analyses:
            result = service.query_advanced_analytics(analysis)
            self.assertEqual(result.tool, "query_advanced_analytics")
            sql = database.calls[-1][0].strip().lower()
            self.assertTrue(sql.startswith("with"))
            for blocked in ("insert ", "update ", "delete ", "drop ", "alter "):
                self.assertNotIn(blocked, sql)


if __name__ == "__main__":
    unittest.main()
