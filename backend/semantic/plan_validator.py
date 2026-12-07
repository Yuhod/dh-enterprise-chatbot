from __future__ import annotations

import json
import calendar
import re
import unicodedata
from copy import deepcopy
from pathlib import Path
from typing import Any

from app.models import MetricFilter, QueryFilter, QueryOrder, QueryPlan

from .validator import SemanticValidationError


def plain_text(value: str) -> str:
    value = unicodedata.normalize("NFD", value.lower())
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn")
    return value.replace("đ", "d")


class BusinessPlanValidator:
    """Validate and repair an LLM plan using governed business metadata.

    The LLM remains responsible for understanding the request. This layer only
    applies deterministic safety/quality invariants that should never vary by
    provider: valid fields, entity labels, ordering semantics, NULL policy and
    a small number of business-confirmed source mappings.
    """

    def __init__(self, semantic_path: str | Path, warehouse_path: str | Path) -> None:
        semantic = json.loads(Path(semantic_path).read_text(encoding="utf-8"))
        warehouse = json.loads(Path(warehouse_path).read_text(encoding="utf-8"))
        self.sources: dict[tuple[str, str], dict[str, Any]] = {}
        for item in semantic.get("marts", []):
            mart_dimensions = {field["name"] for field in item.get("dimensions", [])}
            self.sources[("mart", item["name"])] = {
                "dimensions": mart_dimensions,
                "metrics": {field["name"] for field in item.get("metrics", [])},
                "time_dimension": next(
                    (field for field in ("metric_month", "snapshot_date") if field in mart_dimensions),
                    None,
                ),
            }
        for item in warehouse.get("datasets", []):
            self.sources[("warehouse", item["name"])] = {
                "dimensions": {field["name"] for field in item.get("dimensions", [])},
                "metrics": {field["name"] for field in item.get("metrics", [])},
                "time_dimension": item.get("time_dimension"),
            }

    def time_dimension(self, source_kind: str, source_name: str) -> str | None:
        source = self.sources.get((source_kind, source_name)) or {}
        value = source.get("time_dimension")
        return str(value) if value else None

    @staticmethod
    def _advanced_requirement(q: str) -> str | None:
        if "dong gop" in q and "doanh thu" in q and "tai nguyen" in q:
            return "top_resource_revenue_contribution"
        if "80% doanh thu" in q or "pareto" in q:
            return "resource_revenue_pareto"
        if "bat thuong" in q or "do lech chuan" in q or "z-score" in q:
            return "resource_revenue_anomaly"
        if "cohort" in q or ("3 thang dau" in q and "nghiem thu" in q):
            return "resource_acceptance_cohort"
        return None

    @staticmethod
    def _suggested_source(q: str) -> tuple[str, str] | None:
        if ("kho" in q and ("du an con" in q or "thuoc" in q)):
            return "warehouse", "Project_Hierarchy"
        if re.search(r"\bdh\d{5}\b", q) and any(x in q for x in ("video", "kenh", "su dung")):
            return "warehouse", "Resource_Video_Lineage"
        if "video" in q and "tai nguyen" in q and any(
            x in q for x in ("su dung", "dung chung", "tren moi", "moi video")
        ):
            return "warehouse", "Resource_Video_Lineage"
        if "isrc" in q or "stream" in q or "nen tang" in q and "nghe si" in q:
            return "warehouse", "Distro_Performance"
        if "youtube" in q and any(x in q for x in ("doanh thu", "luot xem", "view", "rpm")):
            return "warehouse", "Youtube_Performance"
        if "thu mua" in q and "san xuat" in q and "doanh thu" in q:
            return "warehouse", "Cross_Source_Revenue"
        if "sla" in q and "kho" not in q:
            return "warehouse", "Distribution_SLA"
        if "ty le su dung" in q:
            return "warehouse", "Distribution_Usage"
        if "team" in q and any(x in q for x in ("doanh thu", "luot xem", "view", "tang", "giam")):
            return "mart", "Mart_Team_Usage"
        if "team" in q and any(x in q for x in ("su dung", "phan phoi")):
            return "warehouse", "Distribution_Usage"
        if "tai nguyen" in q and any(x in q for x in ("tang truong", "doanh thu", "luot xem", "rpm")):
            return "mart", "Mart_Resource_Channel"
        return None

    @staticmethod
    def _requested_limit(q: str, current: int) -> int:
        match = re.search(r"\btop\s*(\d{1,3})\b", q)
        if match:
            return max(1, min(int(match.group(1)), 100))
        match = re.search(r"\b(\d{1,3})\s+(?:tai nguyen|video|kenh|isrc|team)\b", q)
        if match and any(word in q for word in ("cao nhat", "thap nhat", "nhieu nhat", "it nhat")):
            return max(1, min(int(match.group(1)), 100))
        return current

    @staticmethod
    def _first_available(candidates: list[str], allowed: set[str]) -> str | None:
        return next((candidate for candidate in candidates if candidate in allowed), None)

    def prepare(self, question: str, plan: QueryPlan | dict[str, Any]) -> QueryPlan:
        plan = QueryPlan.model_validate(plan)
        q = plain_text(question)
        advanced = self._advanced_requirement(q)
        if advanced:
            raise SemanticValidationError(
                f"Câu hỏi cần query_advanced_analytics với analysis={advanced}; "
                "query plan thông thường không biểu diễn an toàn phép tính cửa sổ này."
            )

        suggestion = self._suggested_source(q)
        if suggestion and suggestion != (plan.source_kind, plan.source_name):
            # Strong entity/source signals are deterministic. Correcting the
            # source here avoids RAG/tool roulette while preserving AI planning
            # for fields, filters and grouping.
            payload = plan.model_dump(mode="python")
            payload["source_kind"], payload["source_name"] = suggestion
            plan = QueryPlan.model_validate(payload)

        catalog = self.sources.get((plan.source_kind, plan.source_name))
        if catalog is None:
            raise SemanticValidationError(
                f"Nguồn không được phép: {plan.source_kind}:{plan.source_name}"
            )
        allowed_dimensions = catalog["dimensions"]
        allowed_metrics = catalog["metrics"]

        dimensions = [x for x in dict.fromkeys(plan.dimensions) if x in allowed_dimensions]
        metrics = [x for x in dict.fromkeys(plan.metrics) if x in allowed_metrics]

        # Human-readable entity labels are required whenever available.
        entity_candidates = [
            ("tai nguyen", ["resource_id", "resource_name"]),
            ("video", ["video_id", "video_name"]),
            ("kenh", ["channel_id", "channel_name"]),
            ("kho", ["repository_id", "repository_name", "repository"]),
            ("du an con", ["sub_project_id", "sub_project_name", "sub_project"]),
            ("du an", ["project_name", "project"]),
            ("team", ["team"]),
            ("nghe si", ["artist", "artist_name"]),
            ("isrc", ["isrc"]),
        ]
        for keyword, candidates in entity_candidates:
            if keyword not in q:
                continue
            for field in candidates:
                if field in allowed_dimensions and field not in dimensions:
                    dimensions.append(field)

        if "thu mua" in q and "san xuat" in q and "resource_type" in allowed_dimensions:
            if "resource_type" not in dimensions:
                dimensions.append("resource_type")

        if any(x in q for x in ("theo thang", "tung thang", "xu huong", "thang 7", "thang 8")):
            if "metric_month" in allowed_dimensions and "metric_month" not in dimensions:
                dimensions.append("metric_month")

        metric_hint: str | None = None
        if "tang truong doanh thu" in q or "doanh thu tang" in q or "doanh thu giam" in q:
            metric_hint = self._first_available(["growth_revenue_pct", "revenue"], allowed_metrics)
        elif "rpm" in q:
            metric_hint = self._first_available(["rpm"], allowed_metrics)
        elif "ty le su dung" in q or "su dung thap" in q or "su dung cao" in q:
            metric_hint = self._first_available(["usage_rate_pct"], allowed_metrics)
        elif "sla" in q:
            metric_hint = self._first_available(["avg_distribution_sla_days"], allowed_metrics)
        elif "stream" in q:
            metric_hint = self._first_available(["streams"], allowed_metrics)
        elif "luot xem" in q or "view" in q:
            metric_hint = self._first_available(["views"], allowed_metrics)
        elif "doanh thu" in q:
            metric_hint = self._first_available(
                ["total_revenue", "revenue", "youtube_revenue", "distro_revenue"],
                allowed_metrics,
            )
        if metric_hint and metric_hint not in metrics:
            metrics.append(metric_hint)
        if ("luot xem" in q or "view" in q) and "views" in allowed_metrics and "views" not in metrics:
            metrics.append("views")
        if "doanh thu" in q:
            revenue_metric = self._first_available(
                ["total_revenue", "revenue", "youtube_revenue", "distro_revenue"],
                allowed_metrics,
            )
            if revenue_metric and revenue_metric not in metrics:
                metrics.append(revenue_metric)
        if any(term in q for term in ("so luong tai nguyen", "bao nhieu tai nguyen")):
            if "resource_count" in allowed_metrics and "resource_count" not in metrics:
                metrics.append("resource_count")

        # Comparison requests need the two business deltas, not raw rows.
        if "doanh thu tang" in q and ("luot xem giam" in q or "view giam" in q):
            for metric in ("growth_revenue_pct", "growth_view_pct"):
                if metric in allowed_metrics and metric not in metrics:
                    metrics.append(metric)

        filters = [item for item in plan.filters if item.field in allowed_dimensions]
        resource_match = re.search(r"\bdh\d{5}\b", q)
        if resource_match and "resource_id" in allowed_dimensions:
            filters = [item for item in filters if item.field != "resource_id"]
            filters.append(
                QueryFilter(field="resource_id", operator="eq", value=resource_match.group(0).upper())
            )
        projects = ("Deep House", "Sóng Âm", "Relax", "Classical")
        project = next((name for name in projects if plain_text(name) in q), None)
        project_field = self._first_available(["project_name", "project"], allowed_dimensions)
        if project and project_field:
            filters = [item for item in filters if item.field not in {"project_name", "project"}]
            filters.append(QueryFilter(field=project_field, operator="eq", value=project))

        time_field = self._first_available(
            ["metric_month", "distribution_month", "production_month", "published_month"],
            allowed_dimensions,
        )
        if time_field:
            month_match = (
                re.search(r"thang\s+(1[0-2]|0?[1-9])\s*(?:nam|/|-)\s*(20\d{2})", q)
                or re.search(r"\b(1[0-2]|0?[1-9])/(20\d{2})\b", q)
            )
            quarter_match = re.search(r"quy\s*([1-4])\s*(?:nam|/|-)?\s*(20\d{2})", q)
            year_match = re.search(r"\bnam\s+(20\d{2})\b", q)
            bounds: tuple[str, str] | None = None
            if month_match:
                month, year = int(month_match.group(1)), int(month_match.group(2))
                bounds = (
                    f"{year:04d}-{month:02d}-01",
                    f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}",
                )
            elif quarter_match:
                quarter, year = int(quarter_match.group(1)), int(quarter_match.group(2))
                start_month = (quarter - 1) * 3 + 1
                end_month = start_month + 2
                bounds = (
                    f"{year:04d}-{start_month:02d}-01",
                    f"{year:04d}-{end_month:02d}-{calendar.monthrange(year, end_month)[1]:02d}",
                )
            elif year_match:
                year = int(year_match.group(1))
                bounds = (f"{year:04d}-01-01", f"{year:04d}-12-31")
            if bounds:
                filters = [item for item in filters if item.field != time_field]
                filters.extend(
                    [
                        QueryFilter(field=time_field, operator="gte", value=bounds[0]),
                        QueryFilter(field=time_field, operator="lte", value=bounds[1]),
                    ]
                )
        metric_filters = [item for item in plan.metric_filters if item.metric in allowed_metrics]
        if "doanh thu tang" in q and "growth_revenue_pct" in allowed_metrics:
            metric_filters = [x for x in metric_filters if x.metric != "growth_revenue_pct"]
            metric_filters.append(MetricFilter(metric="growth_revenue_pct", operator="gt", value=0))
        if ("luot xem giam" in q or "view giam" in q) and "growth_view_pct" in allowed_metrics:
            metric_filters = [x for x in metric_filters if x.metric != "growth_view_pct"]
            metric_filters.append(MetricFilter(metric="growth_view_pct", operator="lt", value=0))
        decline = re.search(r"giam\s+(?:tren|hon)\s*(\d+(?:[.,]\d+)?)\s*%", q)
        if decline and "growth_revenue_pct" in allowed_metrics:
            value = -abs(float(decline.group(1).replace(",", ".")))
            metric_filters = [x for x in metric_filters if x.metric != "growth_revenue_pct"]
            metric_filters.append(
                MetricFilter(metric="growth_revenue_pct", operator="lt", value=value)
            )
        minimum_resources = re.search(r"(?:it nhat|toi thieu)\s*(\d+)\s*tai nguyen", q)
        if minimum_resources and "resource_count" in allowed_metrics:
            metric_filters = [x for x in metric_filters if x.metric != "resource_count"]
            metric_filters.append(
                MetricFilter(
                    metric="resource_count",
                    operator="gte",
                    value=int(minimum_resources.group(1)),
                )
            )

        order_by = [item for item in plan.order_by if item.field in set(dimensions) | set(metrics)]
        ranking = any(x in q for x in ("top", "cao nhat", "thap nhat", "nhieu nhat", "it nhat"))
        if ranking and metric_hint:
            ascending = any(x in q for x in ("thap nhat", "it nhat", "giam manh nhat"))
            order_by = [QueryOrder(field=metric_hint, direction="asc" if ascending else "desc")]

        if not dimensions and not metrics:
            raise SemanticValidationError("Query plan không còn dimension/metric hợp lệ sau validation")

        return QueryPlan(
            source_kind=plan.source_kind,
            source_name=plan.source_name,
            dimensions=dimensions,
            metrics=metrics,
            filters=filters,
            metric_filters=metric_filters,
            order_by=order_by,
            limit=self._requested_limit(q, plan.limit),
            last_n_months=(
                int(match.group(1))
                if (match := re.search(r"\b(\d{1,2})\s*thang\s*(?:gan|cuoi)", q))
                else plan.last_n_months
            ),
            exclude_null_dimensions=plan.exclude_null_dimensions,
        )
