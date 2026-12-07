from __future__ import annotations

import json
from pathlib import Path

from semantic.query_compiler import MartQueryCompiler
from semantic.warehouse_query_compiler import WarehouseQueryCompiler


ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    mart = MartQueryCompiler(ROOT / "semantic" / "semantic_model.json")
    warehouse = WarehouseQueryCompiler(ROOT / "semantic" / "warehouse_model.json")
    queries: list[dict[str, object]] = []

    for name, plan in [
        (
            "mart_team_recent_revenue",
            {
                "mart": "Mart_Team_Usage",
                "dimensions": ["team"],
                "metrics": ["revenue"],
                "filters": [],
                "metric_filters": [],
                "order_by": [{"field": "revenue", "direction": "desc"}],
                "last_n_months": 6,
                "limit": 100,
            },
        ),
        (
            "mart_team_revenue_per_used_resource",
            {
                "mart": "Mart_Team_Usage",
                "dimensions": ["team"],
                "metrics": ["revenue_per_used_resource"],
                "filters": [],
                "metric_filters": [
                    {"metric": "revenue_per_used_resource", "operator": "gt", "value": 0}
                ],
                "order_by": [
                    {"field": "revenue_per_used_resource", "direction": "desc"}
                ],
                "last_n_months": 6,
                "limit": 100,
            },
        ),
        (
            "mart_mapping_distinct_counts",
            {
                "mart": "Mart_Resources_Video_Channel",
                "dimensions": ["employee"],
                "metrics": ["channel_count", "video_count", "resource_count"],
                "filters": [], "metric_filters": [], "order_by": [],
                "last_n_months": None, "limit": 100,
            },
        ),
    ]:
        sql, params, source = mart.compile(plan)
        queries.append({"name": name, "sql": sql, "params": params, "source": source})

    config = json.loads((ROOT / "semantic" / "warehouse_model.json").read_text(encoding="utf-8"))
    for dataset in config["datasets"]:
        dimensions = [dataset["dimensions"][0]["name"]]
        metrics = [dataset["metrics"][0]["name"]] if dataset["metrics"] else []
        sql, params, source = warehouse.compile(
            {
                "dataset": dataset["name"],
                "dimensions": dimensions,
                "metrics": metrics,
                "filters": [], "metric_filters": [], "order_by": [],
                "last_n_months": None, "limit": 5,
            }
        )
        queries.append(
            {"name": f"warehouse_{dataset['name']}", "sql": sql, "params": params, "source": source}
        )

    for name, plan in [
        (
            "distro_top_isrc_aug_2026",
            {
                "dataset": "Distro_Performance",
                "dimensions": ["platform", "isrc"],
                "metrics": ["streams"],
                "filters": [
                    {"field": "metric_month", "operator": "gte", "value": "2026-08-01"},
                    {"field": "metric_month", "operator": "lte", "value": "2026-08-31"},
                ],
                "metric_filters": [],
                "order_by": [{"field": "streams", "direction": "desc"}],
                "last_n_months": None, "limit": 10,
            },
        ),
        (
            "youtube_channel_rpm",
            {
                "dataset": "Youtube_Performance",
                "dimensions": ["channel_name"],
                "metrics": ["revenue", "views", "rpm"],
                "filters": [], "metric_filters": [],
                "order_by": [{"field": "revenue", "direction": "desc"}],
                "last_n_months": None, "limit": 10,
            },
        ),
    ]:
        sql, params, source = warehouse.compile(plan)
        queries.append({"name": name, "sql": sql, "params": params, "source": source})

    print(json.dumps(queries, ensure_ascii=False))


if __name__ == "__main__":
    main()
