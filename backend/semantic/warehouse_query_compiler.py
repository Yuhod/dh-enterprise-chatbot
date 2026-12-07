from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .validator import SemanticValidationError


class WarehouseQueryCompiler:
    """Compile a governed Dim/Fact query plan into parameterized SELECT SQL.

    The model selects only registered datasets, dimensions, metrics and filter
    operators. Join SQL and metric expressions live in versioned backend
    configuration and can never be supplied by the user or the LLM.
    """

    def __init__(self, config_path: str | Path) -> None:
        payload = json.loads(Path(config_path).read_text(encoding="utf-8"))
        self.max_rows = int(payload["query_policy"]["max_rows"])
        self.allowed_filter_operators = set(
            payload["query_policy"]["allowed_filter_operators"]
        )
        self.datasets = {item["name"]: item for item in payload["datasets"]}

    @staticmethod
    def _condition(
        expression: str,
        operator: str,
        value: Any,
        params: list[Any],
    ) -> str:
        sql_operators = {
            "eq": "=",
            "ne": "<>",
            "gte": ">=",
            "lte": "<=",
            "gt": ">",
            "lt": "<",
        }
        if operator == "contains":
            params.append(f"%{value}%")
            return f"LOWER(CAST({expression} AS text)) LIKE LOWER(%s)"
        params.append(value)
        return f"{expression} {sql_operators[operator]} %s"

    def compile(self, plan: dict[str, Any]) -> tuple[str, tuple[Any, ...], str]:
        dataset_name = str(plan.get("dataset") or "")
        dataset = self.datasets.get(dataset_name)
        if dataset is None:
            raise SemanticValidationError(f"Dataset không được phép: {dataset_name}")

        dimensions = list(dict.fromkeys(plan.get("dimensions") or []))
        metrics = list(dict.fromkeys(plan.get("metrics") or []))
        dimension_map = {
            item["name"]: item["expression"] for item in dataset["dimensions"]
        }
        metric_map = {
            item["name"]: item["expression"] for item in dataset["metrics"]
        }
        unknown_dimensions = sorted(set(dimensions) - set(dimension_map))
        unknown_metrics = sorted(set(metrics) - set(metric_map))
        if unknown_dimensions:
            raise SemanticValidationError(
                f"Dimension không hợp lệ cho {dataset_name}: {unknown_dimensions}"
            )
        if unknown_metrics:
            raise SemanticValidationError(
                f"Metric không hợp lệ cho {dataset_name}: {unknown_metrics}"
            )
        if not dimensions and not metrics:
            raise SemanticValidationError("Cần ít nhất một dimension hoặc metric")

        params: list[Any] = []
        where_items: list[str] = []
        for item in plan.get("filters") or []:
            field = str(item.get("field") or "")
            operator = str(item.get("operator") or "eq")
            if field not in dimension_map:
                raise SemanticValidationError(f"Filter field không hợp lệ: {field}")
            if operator not in self.allowed_filter_operators:
                raise SemanticValidationError(f"Filter operator không hợp lệ: {operator}")
            where_items.append(
                self._condition(
                    dimension_map[field], operator, item.get("value"), params
                )
            )

        if bool(plan.get("exclude_null_dimensions", True)):
            for name in dimensions:
                if name.endswith("_name") or name in {
                    "team", "project", "artist", "platform", "isrc"
                }:
                    condition = f"{dimension_map[name]} IS NOT NULL"
                    if condition not in where_items:
                        where_items.append(condition)

        last_n_months = plan.get("last_n_months")
        if last_n_months is not None:
            last_n_months = max(1, min(int(last_n_months), 60))
            time_name = dataset.get("time_dimension")
            if not time_name or time_name not in dimension_map:
                raise SemanticValidationError(
                    f"{dataset_name} không hỗ trợ last_n_months"
                )
            time_expression = dimension_map[time_name]
            where_items.append(
                f"{time_expression} >= (SELECT MAX({time_expression}) "
                f"FROM {dataset['from_sql']}) - ((%s::int - 1) * interval '1 month')"
            )
            params.append(last_n_months)

        select_items = [
            f"{dimension_map[name]} AS {name}" for name in dimensions
        ] + [f"{metric_map[name]} AS {name}" for name in metrics]
        group_items = [dimension_map[name] for name in dimensions]

        having_items: list[str] = []
        for item in plan.get("metric_filters") or []:
            metric = str(item.get("metric") or "")
            operator = str(item.get("operator") or "eq")
            if metric not in metric_map:
                raise SemanticValidationError(f"Metric filter không hợp lệ: {metric}")
            if operator not in self.allowed_filter_operators - {"contains"}:
                raise SemanticValidationError(
                    f"Metric filter operator không hợp lệ: {operator}"
                )
            having_items.append(
                self._condition(metric_map[metric], operator, item.get("value"), params)
            )

        order_items: list[str] = []
        allowed_order = set(dimensions) | set(metrics)
        for item in plan.get("order_by") or []:
            field = str(item.get("field") or "")
            direction = str(item.get("direction") or "desc").lower()
            if field not in allowed_order:
                raise SemanticValidationError(
                    f"Order field không có trong SELECT: {field}"
                )
            if direction not in {"asc", "desc"}:
                raise SemanticValidationError("Order direction chỉ nhận asc hoặc desc")
            order_items.append(f"{field} {direction.upper()} NULLS LAST")

        limit = max(1, min(int(plan.get("limit") or 100), self.max_rows))
        distinct = "DISTINCT " if dimensions and not metrics else ""
        sql = "SELECT\n  " + distinct + ",\n  ".join(select_items)
        sql += f"\nFROM {dataset['from_sql']}"
        if where_items:
            sql += "\nWHERE " + " AND ".join(where_items)
        if group_items and metrics:
            sql += "\nGROUP BY " + ", ".join(group_items)
        if having_items:
            if not metrics:
                raise SemanticValidationError("Metric filter yêu cầu ít nhất một metric")
            sql += "\nHAVING " + " AND ".join(having_items)
        if order_items:
            sql += "\nORDER BY " + ", ".join(order_items)
        sql += f"\nLIMIT {limit}"
        return sql, tuple(params), f"warehouse:{dataset_name}"
