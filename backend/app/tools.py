from __future__ import annotations

import json
import re
import time
from datetime import date
from typing import Any, Callable

from rag.retriever import HybridRetriever
from semantic.plan_validator import BusinessPlanValidator
from semantic.query_compiler import MartQueryCompiler
from semantic.warehouse_query_compiler import WarehouseQueryCompiler

from .db import Database
from .metadata_runtime import metadata_paths, metadata_signature
from .models import ChartSpec, QueryPlan, ToolResult, TraceItem
from .result_quality import BUSINESS_LABELS, BUSINESS_UNITS, enhance_result


PROJECTS = ("Deep House", "Sóng Âm", "Relax", "Classical")
METRIC_COLUMNS = {
    "revenue": ("total_revenue_usd", "Doanh thu", "USD"),
    "views": ("views", "Lượt xem", "view"),
    "channel_use": ("channel_use", "Số kênh sử dụng", "channel"),
    "video_use": ("video_use", "Số video sử dụng", "video"),
}


def _date_or_none(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    return date.fromisoformat(value).isoformat()


class ToolService:
    def __init__(self, db: Database | None = None) -> None:
        self.db = db or Database()
        self.last_trace: TraceItem | None = None
        self._metadata_paths = metadata_paths()
        self._metadata_signature: tuple[tuple[str, int, int], ...] | None = None
        self.retriever: HybridRetriever
        self.compiler: MartQueryCompiler
        self.warehouse_compiler: WarehouseQueryCompiler
        self.plan_validator: BusinessPlanValidator
        self.reload_metadata(force=True)

    def reload_metadata(self, force: bool = False) -> bool:
        """Hot-reload RAG and governed query configs when shared files change.

        Backend and MCP run in separate containers. Both point to the same
        metadata volume, so checking a small file signature before governed
        calls makes an Admin Apply visible on the next chat request without a
        Docker rebuild or manual restart.
        """

        signature = metadata_signature(self._metadata_paths["root"])
        if not force and signature == self._metadata_signature:
            return False

        retriever = HybridRetriever.from_file(self._metadata_paths["rag_index"])
        compiler = MartQueryCompiler(self._metadata_paths["semantic_model"])
        warehouse_compiler = WarehouseQueryCompiler(
            self._metadata_paths["warehouse_model"]
        )
        plan_validator = BusinessPlanValidator(
            self._metadata_paths["semantic_model"],
            self._metadata_paths["warehouse_model"],
        )

        # Swap only after every artifact has loaded successfully.
        self.retriever = retriever
        self.compiler = compiler
        self.warehouse_compiler = warehouse_compiler
        self.plan_validator = plan_validator
        self._metadata_signature = signature
        return True

    def _run(
        self,
        *,
        tool: str,
        title: str,
        source: str,
        sql: str,
        params: tuple[Any, ...] = (),
        chart: ChartSpec | None = None,
        note: str | None = None,
        summary_builder: Callable[[list[dict[str, Any]]], dict[str, Any]] | None = None,
    ) -> ToolResult:
        start = time.perf_counter()
        rows = self.db.query(sql, params)
        duration_ms = round((time.perf_counter() - start) * 1000)
        self.last_trace = TraceItem(
            tool=tool,
            source=source,
            row_count=len(rows),
            duration_ms=duration_ms,
            sql=" ".join(sql.split()),
        )
        return ToolResult(
            tool=tool,
            title=title,
            source=source,
            rows=rows,
            summary=summary_builder(rows) if summary_builder else {},
            chart=chart,
            sql=self.last_trace.sql,
            note=note,
        )

    def search_business_knowledge(self, query: str, top_k: int = 5) -> ToolResult:
        self.reload_metadata()
        start = time.perf_counter()
        hits = self.retriever.search(query, top_k=max(1, min(int(top_k), 10)))
        rows = []
        for hit in hits:
            payload: dict[str, Any] = {}
            if hit.content.lstrip().startswith("{"):
                try:
                    payload = json.loads(hit.content)
                except json.JSONDecodeError:
                    payload = {}
            rows.append(
                {
                    "item_type": hit.kind,
                    "code": payload.get("code") or payload.get("business_name") or hit.title,
                    "name": payload.get("name_vi") or payload.get("business_name") or hit.title,
                    "definition": payload.get("definition_vi") or payload.get("description") or hit.content,
                    "formula": payload.get("formula_sql"),
                    "unit": payload.get("unit"),
                    "source_object": payload.get("source_mart") or payload.get("physical_object") or hit.source,
                    "caveat": payload.get("caveat"),
                    "score": hit.score,
                }
            )
        self.last_trace = TraceItem(
            tool="search_business_knowledge",
            source="rag/index/chunks.json",
            row_count=len(rows),
            duration_ms=round((time.perf_counter() - start) * 1000),
            sql=None,
        )
        return ToolResult(
            tool="search_business_knowledge",
            title="Ngữ cảnh nghiệp vụ được truy xuất",
            source="RAG: knowledge + KPI catalog + schema manifest",
            rows=rows,
        )

    def query_mart(
        self,
        mart: str,
        dimensions: list[str] | None = None,
        metrics: list[str] | None = None,
        filters: list[dict[str, Any]] | None = None,
        order_by: list[dict[str, str]] | None = None,
        limit: int = 100,
        last_n_months: int | None = None,
        metric_filters: list[dict[str, Any]] | None = None,
    ) -> ToolResult:
        self.reload_metadata()
        plan = {
            "mart": mart,
            "dimensions": dimensions or [],
            "metrics": metrics or [],
            "filters": filters or [],
            "order_by": order_by or [],
            "limit": limit,
            "last_n_months": last_n_months,
            "metric_filters": metric_filters or [],
        }
        sql, params, source = self.compiler.compile(plan)
        return self._run(
            tool="query_mart",
            title=f"Truy vấn linh hoạt {mart}",
            source=source,
            sql=sql,
            params=params,
        )

    def query_warehouse(
        self,
        dataset: str,
        dimensions: list[str] | None = None,
        metrics: list[str] | None = None,
        filters: list[dict[str, Any]] | None = None,
        metric_filters: list[dict[str, Any]] | None = None,
        order_by: list[dict[str, str]] | None = None,
        limit: int = 100,
        last_n_months: int | None = None,
    ) -> ToolResult:
        self.reload_metadata()
        plan = {
            "dataset": dataset,
            "dimensions": dimensions or [],
            "metrics": metrics or [],
            "filters": filters or [],
            "metric_filters": metric_filters or [],
            "order_by": order_by or [],
            "limit": limit,
            "last_n_months": last_n_months,
        }
        sql, params, source = self.warehouse_compiler.compile(plan)
        return self._run(
            tool="query_warehouse",
            title=f"Truy vấn Dim–Fact có kiểm soát: {dataset}",
            source=source,
            sql=sql,
            params=params,
            note=(
                "Join path và công thức được lấy từ warehouse semantic model đã whitelist; "
                "model không gửi SQL thô vào PostgreSQL."
            ),
        )

    def execute_query_plan(
        self,
        question: str,
        source_kind: str,
        source_name: str,
        dimensions: list[str] | None = None,
        metrics: list[str] | None = None,
        filters: list[dict[str, Any]] | None = None,
        metric_filters: list[dict[str, Any]] | None = None,
        order_by: list[dict[str, str]] | None = None,
        limit: int = 100,
        last_n_months: int | None = None,
        exclude_null_dimensions: bool = True,
    ) -> ToolResult:
        """Validate and execute the single governed plan exposed to the LLM."""

        self.reload_metadata()
        plan = self.plan_validator.prepare(
            question,
            QueryPlan(
                source_kind=source_kind,
                source_name=source_name,
                dimensions=dimensions or [],
                metrics=metrics or [],
                filters=filters or [],
                metric_filters=metric_filters or [],
                order_by=order_by or [],
                limit=limit,
                last_n_months=last_n_months,
                exclude_null_dimensions=exclude_null_dimensions,
            ),
        )
        payload = plan.model_dump(mode="python")
        if plan.source_kind == "mart":
            payload["mart"] = payload.pop("source_name")
            payload.pop("source_kind")
            sql, params, source = self.compiler.compile(payload)
        else:
            payload["dataset"] = payload.pop("source_name")
            payload.pop("source_kind")
            sql, params, source = self.warehouse_compiler.compile(payload)

        result = self._run(
            tool="execute_query_plan",
            title=f"Phân tích có kiểm soát: {plan.source_name}",
            source=source,
            sql=sql,
            params=params,
            note=(
                "Kế hoạch do AI tạo đã được kiểm tra bằng catalog field, grain, "
                "NULL policy và business guardrail trước khi chạy."
            ),
        )
        result.query_plan = plan
        time_dimension = self.plan_validator.time_dimension(plan.source_kind, plan.source_name)
        if time_dimension and any(
            token in question.lower() for token in ("tháng", "quý", "năm", "month", "quarter", "year")
        ):
            coverage_payload = plan.model_dump(mode="python")
            coverage_payload["dimensions"] = [time_dimension]
            coverage_payload["metrics"] = []
            coverage_payload["metric_filters"] = []
            coverage_payload["order_by"] = []
            coverage_payload["limit"] = 60
            if plan.source_kind == "mart":
                coverage_payload["mart"] = coverage_payload.pop("source_name")
                coverage_payload.pop("source_kind")
                coverage_sql, coverage_params, _ = self.compiler.compile(coverage_payload)
            else:
                coverage_payload["dataset"] = coverage_payload.pop("source_name")
                coverage_payload.pop("source_kind")
                coverage_sql, coverage_params, _ = self.warehouse_compiler.compile(coverage_payload)
            coverage_rows = self.db.query(coverage_sql, coverage_params)
            result.summary["available_periods"] = [
                row.get(time_dimension) for row in coverage_rows if row.get(time_dimension) is not None
            ]
        return enhance_result(question, result)

    def query_advanced_analytics(
        self,
        analysis: str,
        project_name: str | None = None,
        target_month: str | None = None,
        lookback_months: int = 6,
        limit: int = 10,
        threshold: float = 2.0,
    ) -> ToolResult:
        """Run versioned SQL templates for complex, non-composable analytics."""
        target_month = _date_or_none(target_month)
        lookback_months = max(3, min(int(lookback_months), 24))
        limit = max(1, min(int(limit), 100))
        threshold = max(0.0, min(float(threshold), 100.0))

        templates: dict[str, tuple[str, tuple[Any, ...], str]] = {
            "team_declining_usage_rising_revenue": (
                """
                WITH monthly AS (
                    SELECT team_usage AS team, metric_month,
                           100.0 * sum(usage_resources) / nullif(sum(distributed_resources), 0) AS usage_rate_pct,
                           sum(revenue) AS revenue
                    FROM mart.mart_team_usage
                    WHERE (%s::date IS NULL OR metric_month <= date_trunc('month', %s::date)::date)
                    GROUP BY team_usage, metric_month
                ), sequenced AS (
                    SELECT *,
                           lag(usage_rate_pct, 1) OVER (PARTITION BY team ORDER BY metric_month) AS usage_prev_1,
                           lag(usage_rate_pct, 2) OVER (PARTITION BY team ORDER BY metric_month) AS usage_prev_2,
                           lag(revenue, 1) OVER (PARTITION BY team ORDER BY metric_month) AS revenue_prev_1,
                           lag(revenue, 2) OVER (PARTITION BY team ORDER BY metric_month) AS revenue_prev_2
                    FROM monthly
                )
                SELECT team, metric_month,
                       round(usage_rate_pct, 2) AS usage_rate_pct,
                       round(usage_prev_1, 2) AS usage_prev_1,
                       round(usage_prev_2, 2) AS usage_prev_2,
                       round(revenue, 2) AS revenue,
                       round(revenue_prev_1, 2) AS revenue_prev_1,
                       round(revenue_prev_2, 2) AS revenue_prev_2
                FROM sequenced
                WHERE usage_rate_pct < usage_prev_1 AND usage_prev_1 < usage_prev_2
                  AND revenue > revenue_prev_1 AND revenue_prev_1 > revenue_prev_2
                ORDER BY metric_month DESC, team
                LIMIT %s::int
                """,
                (target_month, target_month, limit),
                "Team giảm usage 3 tháng liên tiếp nhưng revenue tăng; chỉ mô tả pattern, không kết luận nguyên nhân.",
            ),
            "team_revenue_growth_contribution": (
                """
                WITH boundary AS (
                    SELECT coalesce(date_trunc('month', %s::date)::date, max(metric_month)) AS target_month
                    FROM mart.mart_team_usage
                ), comparison AS (
                    SELECT t.team_usage AS team,
                           sum(t.revenue) FILTER (WHERE t.metric_month = b.target_month) AS current_revenue,
                           sum(t.revenue) FILTER (WHERE t.metric_month = (b.target_month - interval '1 month')::date) AS previous_revenue
                    FROM mart.mart_team_usage t CROSS JOIN boundary b
                    WHERE t.metric_month IN (b.target_month, (b.target_month - interval '1 month')::date)
                    GROUP BY t.team_usage
                ), delta AS (
                    SELECT *, coalesce(current_revenue, 0) - coalesce(previous_revenue, 0) AS revenue_delta
                    FROM comparison
                )
                SELECT team, round(current_revenue, 2) AS current_revenue,
                       round(previous_revenue, 2) AS previous_revenue,
                       round(revenue_delta, 2) AS revenue_delta,
                       round(100.0 * revenue_delta / nullif(sum(revenue_delta) OVER (), 0), 2) AS contribution_pct
                FROM delta
                ORDER BY revenue_delta DESC NULLS LAST
                LIMIT %s::int
                """,
                (target_month, limit),
                "Contribution dùng delta USD của team chia tổng delta toàn bộ team trong cùng kỳ.",
            ),
            "resource_high_views_low_rpm": (
                """
                WITH boundary AS (
                    SELECT coalesce(date_trunc('month', %s::date)::date, max(metric_month)) AS target_month
                    FROM mart.mart_resource_channel
                ), resource AS (
                    SELECT r.resource_id, max(r.resource_name) AS resource_name,
                           max(r.project) AS project_name, sum(r.view) AS views,
                           round(1000.0 * sum(r.revenue) / nullif(sum(r.view), 0), 4) AS rpm
                    FROM mart.mart_resource_channel r CROSS JOIN boundary b
                    WHERE r.metric_month = b.target_month
                      AND (%s::text IS NULL OR lower(r.project) = lower(%s::text))
                    GROUP BY r.resource_id
                ), stats AS (
                    SELECT percentile_cont(0.8) WITHIN GROUP (ORDER BY views) AS view_p80,
                           percentile_cont(0.5) WITHIN GROUP (ORDER BY rpm) AS rpm_median
                    FROM resource
                )
                SELECT resource_id, resource_name, project_name, views, rpm,
                       round(view_p80::numeric, 2) AS view_p80,
                       round(rpm_median::numeric, 4) AS rpm_median
                FROM resource CROSS JOIN stats
                WHERE views >= view_p80 AND rpm < rpm_median
                ORDER BY views DESC
                LIMIT %s::int
                """,
                (target_month, project_name, project_name, limit),
                "Top 20% được xác định bằng percentile 80; RPM so với median của cùng tập lọc.",
            ),
            "top_resource_revenue_contribution": (
                """
                WITH boundary AS (
                    SELECT coalesce(date_trunc('month', %s::date)::date, max(metric_month)) AS target_month
                    FROM mart.mart_resource_channel
                ), resource AS (
                    SELECT r.resource_id, max(r.resource_name) AS resource_name,
                           max(r.project) AS project_name, sum(r.revenue) AS revenue
                    FROM mart.mart_resource_channel r CROSS JOIN boundary b
                    WHERE r.metric_month > b.target_month - (%s::int * interval '1 month')
                      AND r.metric_month <= b.target_month
                      AND (%s::text IS NULL OR lower(r.project) = lower(%s::text))
                    GROUP BY r.resource_id
                )
                SELECT resource_id, resource_name, project_name, round(revenue, 2) AS revenue,
                       round(100.0 * revenue / nullif(sum(revenue) OVER (), 0), 2) AS contribution_pct
                FROM resource
                ORDER BY revenue DESC
                LIMIT %s::int
                """,
                (target_month, lookback_months, project_name, project_name, limit),
                "Contribution của từng tài nguyên dùng tổng doanh thu cùng project và lookback làm mẫu số.",
            ),
            "resource_revenue_pareto": (
                """
                WITH boundary AS (
                    SELECT coalesce(date_trunc('month', %s::date)::date, max(metric_month)) AS target_month
                    FROM mart.mart_resource_channel
                ), resource AS (
                    SELECT r.resource_id, max(r.resource_name) AS resource_name, sum(r.revenue) AS revenue
                    FROM mart.mart_resource_channel r CROSS JOIN boundary b
                    WHERE r.metric_month > b.target_month - (%s::int * interval '1 month')
                      AND r.metric_month <= b.target_month
                      AND (%s::text IS NULL OR lower(r.project) = lower(%s::text))
                    GROUP BY r.resource_id
                ), ranked AS (
                    SELECT *, sum(revenue) OVER (ORDER BY revenue DESC, resource_id) AS cumulative_revenue,
                           sum(revenue) OVER () AS total_revenue
                    FROM resource
                ), marked AS (
                    SELECT *, 100.0 * cumulative_revenue / nullif(total_revenue, 0) AS cumulative_pct,
                           lag(100.0 * cumulative_revenue / nullif(total_revenue, 0), 1, 0)
                               OVER (ORDER BY revenue DESC, resource_id) AS previous_cumulative_pct
                    FROM ranked
                )
                SELECT resource_id, resource_name, round(revenue, 2) AS revenue,
                       round(cumulative_pct, 2) AS cumulative_pct
                FROM marked
                WHERE previous_cumulative_pct < %s::numeric
                ORDER BY revenue DESC, resource_id
                LIMIT %s::int
                """,
                (target_month, lookback_months, project_name, project_name, threshold, limit),
                "Pareto trả các tài nguyên cho tới dòng đầu tiên làm cumulative share đạt/vượt ngưỡng.",
            ),
            "project_high_rpm_below_average_views": (
                """
                WITH boundary AS (
                    SELECT coalesce(date_trunc('month', %s::date)::date, max(metric_month)) AS target_month
                    FROM mart.mart_resource_channel
                ), project AS (
                    SELECT r.project AS project_name, sum(r.view) AS views, sum(r.revenue) AS revenue,
                           1000.0 * sum(r.revenue) / nullif(sum(r.view), 0) AS rpm
                    FROM mart.mart_resource_channel r CROSS JOIN boundary b
                    WHERE r.metric_month > b.target_month - (%s::int * interval '1 month')
                      AND r.metric_month <= b.target_month
                    GROUP BY r.project
                ), scored AS (
                    SELECT *, avg(views) OVER () AS average_project_views,
                           rank() OVER (ORDER BY rpm DESC NULLS LAST) AS rpm_rank
                    FROM project
                )
                SELECT project_name, views, round(revenue, 2) AS revenue, round(rpm, 4) AS rpm,
                       round(average_project_views, 2) AS average_project_views
                FROM scored
                WHERE rpm_rank = 1 AND views < average_project_views
                LIMIT 1
                """,
                (target_month, lookback_months),
                "So sánh RPM và average views ở cùng project grain và cùng kỳ.",
            ),
            "resource_acceptance_cohort": (
                """
                WITH cohort AS (
                    SELECT date_trunc('quarter', res.acceptance_date)::date AS cohort_quarter,
                           m.resource_id, m.metric_month,
                           (extract(year FROM age(m.metric_month, date_trunc('month', res.acceptance_date))) * 12
                            + extract(month FROM age(m.metric_month, date_trunc('month', res.acceptance_date))))::int AS month_index,
                           m.view, m.revenue
                    FROM mart.mart_resource_channel m
                    JOIN dw.dim_resources res ON res.dh_stock_id = m.resource_id
                    WHERE res.acceptance_date IS NOT NULL
                      AND (%s::text IS NULL OR lower(m.project) = lower(%s::text))
                )
                SELECT cohort_quarter, month_index, count(DISTINCT resource_id) AS resource_count,
                       sum(view)::bigint AS views, round(sum(revenue), 2) AS revenue,
                       round(1000.0 * sum(revenue) / nullif(sum(view), 0), 4) AS rpm
                FROM cohort
                WHERE month_index BETWEEN 0 AND 2
                GROUP BY cohort_quarter, month_index
                ORDER BY cohort_quarter, month_index
                LIMIT %s::int
                """,
                (project_name, project_name, limit),
                "Cohort dùng quý nghiệm thu và month_index 0–2, không dùng ba tháng lịch tùy ý.",
            ),
            "resource_revenue_anomaly": (
                """
                WITH boundary AS (
                    SELECT coalesce(date_trunc('month', %s::date)::date, max(metric_month)) AS target_month
                    FROM mart.mart_resource_channel
                ), monthly AS (
                    SELECT r.resource_id, max(r.resource_name) AS resource_name,
                           max(r.project) AS project_name, r.metric_month, sum(r.revenue) AS revenue
                    FROM mart.mart_resource_channel r CROSS JOIN boundary b
                    WHERE r.metric_month > b.target_month - (%s::int * interval '1 month')
                      AND r.metric_month <= b.target_month
                      AND (%s::text IS NULL OR lower(r.project) = lower(%s::text))
                    GROUP BY r.resource_id, r.metric_month
                ), scored AS (
                    SELECT *, avg(revenue) OVER (PARTITION BY resource_id) AS mean_revenue,
                           stddev_samp(revenue) OVER (PARTITION BY resource_id) AS stddev_revenue
                    FROM monthly
                )
                SELECT resource_id, resource_name, project_name, metric_month,
                       round(revenue, 2) AS revenue, round(mean_revenue, 2) AS mean_revenue,
                       round((revenue - mean_revenue) / nullif(stddev_revenue, 0), 4) AS z_score
                FROM scored CROSS JOIN boundary b
                WHERE metric_month = b.target_month
                  AND abs((revenue - mean_revenue) / nullif(stddev_revenue, 0)) > %s::numeric
                ORDER BY abs((revenue - mean_revenue) / nullif(stddev_revenue, 0)) DESC
                LIMIT %s::int
                """,
                (target_month, lookback_months, project_name, project_name, threshold, limit),
                "Anomaly dùng z-score trên lookback; đây là tín hiệu thống kê, không phải nguyên nhân.",
            ),
            "sla_vs_revenue_growth": (
                """
                WITH latest_sla AS (
                    SELECT max(snapshot_date) AS snapshot_date FROM mart.mart_avg_sla_ord_disribution
                ), sla AS (
                    SELECT s.project AS project_name,
                           sum(s.sla_ord_distribution * s.number_resources) / nullif(sum(s.number_resources), 0) AS sla_days
                    FROM mart.mart_avg_sla_ord_disribution s CROSS JOIN latest_sla l
                    WHERE s.snapshot_date = l.snapshot_date
                    GROUP BY s.project
                ), latest_revenue AS (
                    SELECT max(metric_month) AS metric_month FROM mart.mart_resource_channel
                ), growth AS (
                    SELECT r.project AS project_name, avg(r.growth_revenue) AS revenue_growth_pct
                    FROM mart.mart_resource_channel r CROSS JOIN latest_revenue l
                    WHERE r.metric_month = l.metric_month
                    GROUP BY r.project
                )
                SELECT sla.project_name, round(sla.sla_days, 2) AS sla_days,
                       round(growth.revenue_growth_pct, 2) AS revenue_growth_pct
                FROM sla LEFT JOIN growth USING (project_name)
                WHERE (%s::text IS NULL OR lower(sla.project_name) = lower(%s::text))
                ORDER BY sla_days DESC NULLS LAST
                LIMIT %s::int
                """,
                (project_name, project_name, limit),
                "So sánh mô tả giữa latest SLA snapshot và latest revenue month; không kết luận nhân quả.",
            ),
            "sla_contribution_drilldown": (
                """
                WITH latest AS (
                    SELECT max(snapshot_date) AS snapshot_date FROM mart.mart_avg_sla_ord_disribution
                ), project_sla AS (
                    SELECT s.project,
                           sum(s.sla_ord_distribution * s.number_resources) / nullif(sum(s.number_resources), 0) AS sla_days
                    FROM mart.mart_avg_sla_ord_disribution s CROSS JOIN latest l
                    WHERE s.snapshot_date = l.snapshot_date
                    GROUP BY s.project
                ), selected AS (
                    SELECT project FROM project_sla
                    WHERE (%s::text IS NULL OR lower(project) = lower(%s::text))
                    ORDER BY sla_days DESC NULLS LAST LIMIT 1
                ), detail AS (
                    SELECT s.repository, s.sub_project, s.project, s.number_resources,
                           s.sla_ord_distribution AS sla_days,
                           s.sla_ord_distribution * s.number_resources AS weighted_days
                    FROM mart.mart_avg_sla_ord_disribution s
                    CROSS JOIN latest l JOIN selected x ON x.project = s.project
                    WHERE s.snapshot_date = l.snapshot_date
                )
                SELECT repository, sub_project, project, number_resources,
                       round(sla_days, 2) AS sla_days,
                       round(100.0 * weighted_days / nullif(sum(weighted_days) OVER (), 0), 2) AS sla_contribution_pct
                FROM detail
                ORDER BY sla_contribution_pct DESC NULLS LAST
                LIMIT %s::int
                """,
                (project_name, project_name, limit),
                "SLA contribution xét đồng thời SLA và number_resources ở latest snapshot.",
            ),
            "project_roi": (
                """
                WITH boundary AS (
                    SELECT coalesce(
                        date_trunc('month', %s::date)::date,
                        greatest(
                            (SELECT max(date_trunc('month', recorded_date)::date) FROM dw.fact_revenue_by_resources),
                            (SELECT max(date_trunc('month', incurred_datetime)::date) FROM dw.fact_purchase_cost)
                        )
                    ) AS target_month
                ), revenue AS (
                    SELECT rr.resource_id,
                           date_trunc('month', rr.recorded_date)::date AS metric_month,
                           sum(rr.revenue_amount) AS revenue
                    FROM dw.fact_revenue_by_resources rr CROSS JOIN boundary b
                    WHERE date_trunc('month', rr.recorded_date)::date > b.target_month - (%s::int * interval '1 month')
                      AND date_trunc('month', rr.recorded_date)::date <= b.target_month
                    GROUP BY rr.resource_id, date_trunc('month', rr.recorded_date)::date
                ), cost AS (
                    SELECT pc.resource_id,
                           date_trunc('month', pc.incurred_datetime)::date AS metric_month,
                           sum(coalesce(pc.total_cost, 0) + coalesce(pc.additional_cost, 0)) AS cost
                    FROM dw.fact_purchase_cost pc CROSS JOIN boundary b
                    WHERE date_trunc('month', pc.incurred_datetime)::date > b.target_month - (%s::int * interval '1 month')
                      AND date_trunc('month', pc.incurred_datetime)::date <= b.target_month
                    GROUP BY pc.resource_id, date_trunc('month', pc.incurred_datetime)::date
                ), combined AS (
                    SELECT coalesce(r.resource_id, c.resource_id) AS resource_id,
                           coalesce(r.metric_month, c.metric_month) AS metric_month,
                           coalesce(r.revenue, 0) AS revenue,
                           coalesce(c.cost, 0) AS cost
                    FROM revenue r FULL OUTER JOIN cost c
                      ON c.resource_id = r.resource_id AND c.metric_month = r.metric_month
                ), project_value AS (
                    SELECT p.project_name,
                           sum(x.revenue) AS revenue,
                           sum(x.cost) AS cost
                    FROM combined x
                    LEFT JOIN dw.dim_resource res ON res.resource_id = x.resource_id
                    LEFT JOIN dw.dim_repository repo ON repo.repository_id = res.repository_id
                    LEFT JOIN dw.dim_sub_project sp ON sp.sub_project_id = repo.sub_project_id
                    LEFT JOIN dw.dim_project p ON p.project_id = coalesce(res.project_id, sp.project_id)
                    WHERE (%s::text IS NULL OR lower(p.project_name) = lower(%s::text))
                    GROUP BY p.project_name
                )
                SELECT project_name, round(revenue, 2) AS revenue,
                       round(cost, 2) AS cost,
                       round(revenue - cost, 2) AS profit,
                       round(100.0 * (revenue - cost) / nullif(cost, 0), 2) AS roi_pct
                FROM project_value
                ORDER BY roi_pct DESC NULLS LAST
                LIMIT %s::int
                """,
                (
                    target_month,
                    lookback_months,
                    lookback_months,
                    project_name,
                    project_name,
                    limit,
                ),
                "ROI dùng revenue và cost được pre-aggregate riêng theo resource-tháng trước khi join; ROI = 100 × (revenue − cost) / cost.",
            ),
        }
        template = templates.get(analysis)
        if template is None:
            raise ValueError(f"Advanced analysis chưa được hỗ trợ: {analysis}")
        sql, params, note = template
        return self._run(
            tool="query_advanced_analytics",
            title=f"Phân tích nâng cao: {analysis}",
            source=f"advanced:{analysis}",
            sql=sql,
            params=params,
            note=note,
        )

    def get_project_performance(
        self,
        project_name: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        last_n_months: int | None = None,
    ) -> ToolResult:
        start_date = _date_or_none(start_date)
        end_date = _date_or_none(end_date)
        if last_n_months is not None:
            last_n_months = max(1, min(int(last_n_months), 24))
        sql = """
            WITH monthly AS (
                SELECT metric_month, project AS project_name,
                       count(DISTINCT resource_id)::bigint AS active_resources,
                       sum(view)::bigint AS views,
                       round(sum(revenue), 2) AS total_revenue_usd
                FROM mart.mart_resource_channel
                WHERE (%s::text IS NULL OR lower(project) = lower(%s::text))
                  AND (%s::date IS NULL OR metric_month >= %s::date)
                  AND (%s::date IS NULL OR metric_month <= %s::date)
                GROUP BY metric_month, project
            ), bounded AS (
                SELECT *, max(metric_month) OVER () AS max_month,
                       lag(total_revenue_usd) OVER (PARTITION BY project_name ORDER BY metric_month) AS previous_revenue,
                       lag(views) OVER (PARTITION BY project_name ORDER BY metric_month) AS previous_views
                FROM monthly
            )
            SELECT metric_month, project_name, active_resources, views, total_revenue_usd,
                   round(100.0 * (total_revenue_usd - previous_revenue) / nullif(previous_revenue, 0), 2) AS revenue_mom_pct,
                   round(100.0 * (views - previous_views) / nullif(previous_views, 0), 2) AS views_mom_pct
            FROM bounded
            WHERE (%s::int IS NULL OR metric_month >= max_month - ((%s::int - 1) * interval '1 month'))
            ORDER BY metric_month, project_name
            LIMIT 100
        """
        return self._run(
            tool="get_project_performance",
            title="Hiệu quả dự án theo tháng",
            source="mart.mart_resource_channel",
            sql=sql,
            params=(project_name, project_name, start_date, start_date, end_date, end_date, last_n_months, last_n_months),
            chart=ChartSpec(type="line", x="metric_month", y=["total_revenue_usd", "views"], title="Doanh thu và lượt xem theo tháng"),
            summary_builder=lambda rows: {
                "total_revenue_usd": round(sum(float(r["total_revenue_usd"]) for r in rows), 2),
                "total_views": sum(int(r["views"]) for r in rows),
            },
        )

    def get_top_resources(
        self,
        limit: int = 5,
        project_name: str | None = None,
        metric: str = "revenue",
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> ToolResult:
        limit = max(1, min(int(limit), 20))
        if metric not in METRIC_COLUMNS:
            raise ValueError(f"Metric chưa được hỗ trợ: {metric}")
        metric_column, label, _unit = METRIC_COLUMNS[metric]
        start_date = _date_or_none(start_date)
        end_date = _date_or_none(end_date)
        sql = f"""
            SELECT resource_id, resource_name, project AS project_name,
                   sum(view)::bigint AS views,
                   round(sum(revenue), 2) AS total_revenue_usd,
                   max(channel_use)::bigint AS channel_use,
                   max(video_use)::bigint AS video_use
            FROM mart.mart_resource_channel
            WHERE (%s::text IS NULL OR lower(project) = lower(%s::text))
              AND (%s::date IS NULL OR metric_month >= %s::date)
              AND (%s::date IS NULL OR metric_month <= %s::date)
            GROUP BY resource_id, resource_name, project
            ORDER BY {metric_column} DESC NULLS LAST
            LIMIT %s::int
        """
        return self._run(
            tool="get_top_resources",
            title=f"Top {limit} tài nguyên theo {label.lower()}",
            source="mart.mart_resource_channel",
            sql=sql,
            params=(project_name, project_name, start_date, start_date, end_date, end_date, limit),
            chart=ChartSpec(type="bar", x="resource_name", y=[metric_column], title=f"Top tài nguyên theo {label.lower()}"),
        )

    def get_resource_detail(self, resource_id: str) -> ToolResult:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", resource_id):
            raise ValueError("resource_id chỉ được gồm chữ, số, gạch ngang hoặc gạch dưới")
        sql = """
            SELECT resource_id, max(resource_name) AS resource_name,
                   max(project) AS project_name, max(sub_project) AS sub_project_name,
                   max(acceptance_score) AS acceptance_score,
                   min(metric_month) AS first_metric_month,
                   max(metric_month) AS last_metric_month,
                   sum(view)::bigint AS views,
                   round(sum(revenue), 2) AS total_revenue_usd,
                   max(channel_use)::bigint AS channel_use,
                   max(video_use)::bigint AS video_use
            FROM mart.mart_resource_channel
            WHERE lower(resource_id) = lower(%s::text)
            GROUP BY resource_id
        """
        return self._run(
            tool="get_resource_detail",
            title=f"Chi tiết tài nguyên {resource_id}",
            source="mart.mart_resource_channel",
            sql=sql,
            params=(resource_id,),
        )

    def get_team_usage(self, month: str | None = None, team: str | None = None) -> ToolResult:
        month = _date_or_none(month)
        filters: list[dict[str, Any]] = []
        if month:
            filters.append({"field": "metric_month", "operator": "eq", "value": month})
        if team:
            filters.append({"field": "team", "operator": "eq", "value": team})
        plan = QueryPlan(
            source_kind="warehouse",
            source_name="Distribution_Usage",
            dimensions=["metric_month", "team"],
            metrics=["distributed_resources", "usage_resources", "usage_rate_pct"],
            filters=filters,
            order_by=[{"field": "usage_rate_pct", "direction": "asc"}],
            limit=100,
        )
        payload = plan.model_dump(mode="python")
        payload["dataset"] = payload.pop("source_name")
        payload.pop("source_kind")
        sql, params, source = self.warehouse_compiler.compile(payload)
        result = self._run(
            tool="get_team_usage",
            title="Tỷ lệ sử dụng tài nguyên theo team",
            source=source,
            sql=sql,
            params=params,
            chart=ChartSpec(
                type="bar", x="team", y=["usage_rate_pct"],
                title="Tỷ lệ sử dụng tài nguyên theo team",
                labels={"team": "Team", "usage_rate_pct": "Tỷ lệ sử dụng"},
                units={"usage_rate_pct": "%"},
            ),
        )
        result.query_plan = plan
        return enhance_result("tỷ lệ sử dụng theo team", result)

    def forecast_revenue(self, limit: int = 5, project_name: str | None = None) -> ToolResult:
        limit = max(1, min(int(limit), 20))
        sql = """
            WITH monthly AS (
                SELECT resource_id, resource_name, project, metric_month,
                       sum(revenue) AS revenue
                FROM mart.mart_resource_channel
                WHERE (%s::text IS NULL OR lower(project) = lower(%s::text))
                GROUP BY resource_id, resource_name, project, metric_month
            ), ranked AS (
                SELECT *, row_number() OVER (PARTITION BY resource_id ORDER BY metric_month DESC) AS rn
                FROM monthly
            )
            SELECT resource_id, max(resource_name) AS resource_name,
                   max(project) AS project_name,
                   (max(metric_month) + interval '1 month')::date AS forecast_month,
                   round(sum(revenue * CASE rn WHEN 1 THEN 0.5 WHEN 2 THEN 0.3 ELSE 0.2 END)
                         / nullif(sum(CASE rn WHEN 1 THEN 0.5 WHEN 2 THEN 0.3 ELSE 0.2 END), 0), 2)
                     AS forecast_revenue_usd,
                   'weighted_3_month_baseline'::text AS model_name
            FROM ranked
            WHERE rn <= 3
            GROUP BY resource_id
            ORDER BY forecast_revenue_usd DESC
            LIMIT %s::int
        """
        return self._run(
            tool="forecast_revenue",
            title=f"Dự báo doanh thu tháng tới — top {limit} tài nguyên",
            source="mart.mart_resource_channel",
            sql=sql,
            params=(project_name, project_name, limit),
            chart=ChartSpec(type="bar", x="resource_name", y=["forecast_revenue_usd"], title="Doanh thu dự báo tháng tới"),
            note="Baseline trọng số ba tháng; chưa phải mô hình ML production và chưa có khoảng tin cậy.",
            summary_builder=lambda rows: {"forecast_total_revenue_usd": round(sum(float(r["forecast_revenue_usd"]) for r in rows), 2)},
        )


TOOL_METHODS = {
    "search_business_knowledge": "search_business_knowledge",
    "query_mart": "query_mart",
    "query_warehouse": "query_warehouse",
    "execute_query_plan": "execute_query_plan",
    "query_advanced_analytics": "query_advanced_analytics",
    "get_project_performance": "get_project_performance",
    "get_top_resources": "get_top_resources",
    "get_resource_detail": "get_resource_detail",
    "get_team_usage": "get_team_usage",
    "forecast_revenue": "forecast_revenue",
}


def execute_tool(service: ToolService, name: str, arguments: dict[str, Any]) -> ToolResult:
    method_name = TOOL_METHODS.get(name)
    if method_name is None:
        raise ValueError(f"Unknown tool: {name}")
    return getattr(service, method_name)(**arguments)
