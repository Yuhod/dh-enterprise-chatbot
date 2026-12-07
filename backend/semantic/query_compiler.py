from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .validator import SemanticValidationError


class MartQueryCompiler:
    """Compile a constrained query plan to parameterized PostgreSQL SQL."""

    def __init__(self, config_path: str | Path) -> None:
        payload = json.loads(Path(config_path).read_text(encoding="utf-8"))
        self.max_rows = int(payload["query_policy"]["max_rows"])
        self.marts = {item["name"]: item for item in payload["marts"]}

    def compile(self, plan: dict[str, Any]) -> tuple[str, tuple[Any, ...], str]:
        mart_name = str(plan.get("mart") or "")
        mart = self.marts.get(mart_name)
        if mart is None:
            raise SemanticValidationError(f"Mart không được phép: {mart_name}")

        dimensions = list(dict.fromkeys(plan.get("dimensions") or []))
        metrics = list(dict.fromkeys(plan.get("metrics") or []))
        dimension_map = {item["name"]: item["column"] for item in mart["dimensions"]}
        metric_map = {item["name"]: item["expression"] for item in mart["metrics"]}
        unknown_dimensions = sorted(set(dimensions) - set(dimension_map))
        unknown_metrics = sorted(set(metrics) - set(metric_map))
        if unknown_dimensions:
            raise SemanticValidationError(f"Dimension không hợp lệ cho {mart_name}: {unknown_dimensions}")
        if unknown_metrics:
            raise SemanticValidationError(f"Metric không hợp lệ cho {mart_name}: {unknown_metrics}")
        if not dimensions and not metrics:
            raise SemanticValidationError("Cần ít nhất một dimension hoặc metric")

        select_items = [f"{dimension_map[name]} AS {name}" for name in dimensions]
        select_items += [f"{metric_map[name]} AS {name}" for name in metrics]
        group_items = [dimension_map[name] for name in dimensions]
        params: list[Any] = []
        conditions: list[str] = []
        allowed_filter_ops = {"eq": "=", "ne": "<>", "gte": ">=", "lte": "<=", "gt": ">", "lt": "<"}
        filter_fields = {**dimension_map, **{item["name"]: item["column"] for item in mart.get("filter_fields", [])}}
        for item in plan.get("filters") or []:
            field = str(item.get("field") or "")
            operator = str(item.get("operator") or "eq")
            if field not in filter_fields:
                raise SemanticValidationError(f"Filter field không hợp lệ: {field}")
            if operator not in allowed_filter_ops and operator != "contains":
                raise SemanticValidationError(f"Filter operator không hợp lệ: {operator}")
            if operator == "contains":
                conditions.append(
                    f"LOWER(CAST({filter_fields[field]} AS text)) LIKE LOWER(%s)"
                )
                params.append(f"%{item.get('value')}%")
            else:
                conditions.append(f"{filter_fields[field]} {allowed_filter_ops[operator]} %s")
                params.append(item.get("value"))

        if bool(plan.get("exclude_null_dimensions", True)):
            for name in dimensions:
                if name.endswith("_name") or name in {
                    "team", "project", "sub_project", "repository", "platform", "isrc"
                }:
                    condition = f"{dimension_map[name]} IS NOT NULL"
                    if condition not in conditions:
                        conditions.append(condition)

        last_n_months = plan.get("last_n_months")
        if last_n_months is not None:
            last_n_months = max(1, min(int(last_n_months), 60))
            if "metric_month" not in dimension_map:
                raise SemanticValidationError(f"{mart_name} không hỗ trợ last_n_months")
            month_column = dimension_map["metric_month"]
            conditions.append(
                f"{month_column} >= (SELECT MAX({month_column}) FROM {mart['physical_object']}) "
                "- ((%s::int - 1) * interval '1 month')"
            )
            params.append(last_n_months)

        having_items: list[str] = []
        for item in plan.get("metric_filters") or []:
            metric = str(item.get("metric") or "")
            operator = str(item.get("operator") or "eq")
            if metric not in metric_map:
                raise SemanticValidationError(f"Metric filter không hợp lệ: {metric}")
            if operator not in allowed_filter_ops:
                raise SemanticValidationError(f"Metric filter operator không hợp lệ: {operator}")
            having_items.append(f"{metric_map[metric]} {allowed_filter_ops[operator]} %s")
            params.append(item.get("value"))

        order_by = plan.get("order_by") or []
        allowed_order = set(dimensions) | set(metrics)
        order_items: list[str] = []
        for item in order_by:
            field = str(item.get("field") or "")
            direction = str(item.get("direction") or "desc").lower()
            if field not in allowed_order:
                raise SemanticValidationError(f"Order field không có trong SELECT: {field}")
            if direction not in {"asc", "desc"}:
                raise SemanticValidationError("Order direction chỉ nhận asc hoặc desc")
            order_items.append(f"{field} {direction.upper()} NULLS LAST")

        limit = max(1, min(int(plan.get("limit") or 100), self.max_rows))
        sql = "SELECT\n  " + ",\n  ".join(select_items)
        sql += f"\nFROM {mart['physical_object']}"
        if conditions:
            sql += "\nWHERE " + " AND ".join(conditions)
        if group_items and metrics:
            sql += "\nGROUP BY " + ", ".join(group_items)
        if having_items:
            if not metrics:
                raise SemanticValidationError("Metric filter yêu cầu ít nhất một metric")
            sql += "\nHAVING " + " AND ".join(having_items)
        if order_items:
            sql += "\nORDER BY " + ", ".join(order_items)
        sql += f"\nLIMIT {limit}"
        return sql, tuple(params), mart["physical_object"]
