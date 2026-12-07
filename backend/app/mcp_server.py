from __future__ import annotations

import os

from mcp.server.fastmcp import FastMCP

from .tools import ToolService


mcp = FastMCP(
    "DH Media Data Tools",
    host=os.getenv("MCP_HOST", "0.0.0.0"),
    port=int(os.getenv("MCP_PORT", "8001")),
    json_response=True,
    stateless_http=True,
)
service = ToolService()


@mcp.tool()
def search_business_knowledge(query: str, top_k: int = 5) -> dict:
    """RAG retrieval cho KPI, Data Dictionary, grain, quan hệ và business rule."""
    return service.search_business_knowledge(query, top_k).model_dump(mode="json")


@mcp.tool()
def execute_query_plan(
    question: str,
    source_kind: str,
    source_name: str,
    dimensions: list[str] | None = None,
    metrics: list[str] | None = None,
    filters: list[dict] | None = None,
    metric_filters: list[dict] | None = None,
    order_by: list[dict] | None = None,
    limit: int = 100,
    last_n_months: int | None = None,
    exclude_null_dimensions: bool = True,
) -> dict:
    """Validate an AI QueryPlan, compile safe SELECT and execute it."""
    return service.execute_query_plan(
        question=question,
        source_kind=source_kind,
        source_name=source_name,
        dimensions=dimensions,
        metrics=metrics,
        filters=filters,
        metric_filters=metric_filters,
        order_by=order_by,
        limit=limit,
        last_n_months=last_n_months,
        exclude_null_dimensions=exclude_null_dimensions,
    ).model_dump(mode="json")


@mcp.tool()
def query_mart(
    mart: str,
    dimensions: list[str] | None = None,
    metrics: list[str] | None = None,
    filters: list[dict] | None = None,
    order_by: list[dict] | None = None,
    limit: int = 100,
    last_n_months: int | None = None,
    metric_filters: list[dict] | None = None,
) -> dict:
    """Biên dịch query plan whitelist thành SQL SELECT an toàn trên bốn Mart."""
    return service.query_mart(
        mart, dimensions, metrics, filters, order_by, limit,
        last_n_months, metric_filters
    ).model_dump(mode="json")


@mcp.tool()
def query_warehouse(
    dataset: str,
    dimensions: list[str] | None = None,
    metrics: list[str] | None = None,
    filters: list[dict] | None = None,
    metric_filters: list[dict] | None = None,
    order_by: list[dict] | None = None,
    limit: int = 100,
    last_n_months: int | None = None,
) -> dict:
    """Text-to-SQL an toàn trên các dataset Dim–Fact và join path đã whitelist."""
    return service.query_warehouse(
        dataset, dimensions, metrics, filters, metric_filters, order_by, limit,
        last_n_months
    ).model_dump(mode="json")


@mcp.tool()
def query_advanced_analytics(
    analysis: str,
    project_name: str | None = None,
    target_month: str | None = None,
    lookback_months: int = 6,
    limit: int = 10,
    threshold: float = 2.0,
) -> dict:
    """Chạy template SQL kiểm soát cho percentile/Pareto/cohort/anomaly/contribution."""
    return service.query_advanced_analytics(
        analysis, project_name, target_month, lookback_months, limit, threshold
    ).model_dump(mode="json")


@mcp.tool()
def get_project_performance(
    project_name: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    last_n_months: int | None = None,
) -> dict:
    """Lấy KPI dự án theo tháng trực tiếp từ Mart đã quản trị."""
    return service.get_project_performance(
        project_name, start_date, end_date, last_n_months
    ).model_dump(mode="json")


@mcp.tool()
def get_top_resources(
    limit: int = 5,
    project_name: str | None = None,
    metric: str = "revenue",
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict:
    """Xếp hạng tài nguyên theo KPI được whitelist."""
    return service.get_top_resources(
        limit, project_name, metric, start_date, end_date
    ).model_dump(mode="json")


@mcp.tool()
def get_resource_detail(resource_id: str) -> dict:
    """Lấy chi tiết một tài nguyên theo resource/DH Stock ID."""
    return service.get_resource_detail(resource_id).model_dump(mode="json")


@mcp.tool()
def get_team_usage(month: str | None = None, team: str | None = None) -> dict:
    """Lấy tỷ lệ khai thác tài nguyên theo team-tháng."""
    return service.get_team_usage(month, team).model_dump(mode="json")


@mcp.tool()
def forecast_revenue(limit: int = 5, project_name: str | None = None) -> dict:
    """Lấy forecast baseline tháng kế tiếp, không phải ML production."""
    return service.forecast_revenue(limit, project_name).model_dump(mode="json")


if __name__ == "__main__":
    mcp.run(transport=os.getenv("MCP_TRANSPORT", "streamable-http"))
