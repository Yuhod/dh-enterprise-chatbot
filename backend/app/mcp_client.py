from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from .db import Database
from .models import ToolResult, TraceItem


class MCPClientError(RuntimeError):
    """Raised when the MCP server cannot satisfy a protocol request."""


def _leaf_error(exc: BaseException) -> str:
    """Return the actionable leaf from AnyIO/asyncio ExceptionGroup errors."""
    children = getattr(exc, "exceptions", None)
    if children:
        messages = [_leaf_error(child) for child in children]
        return "; ".join(dict.fromkeys(message for message in messages if message))
    return str(exc).replace("\n", " ").strip() or exc.__class__.__name__


class MCPToolClient:
    """Small synchronous facade over the official asynchronous MCP client.

    FastAPI runs the chat engine in a worker thread, so one short MCP session per
    tool call keeps the lifecycle explicit and avoids sharing an async session
    across threads. This is intentionally simple for the POC; a production
    service can keep a long-lived session in the FastAPI lifespan.
    """

    def __init__(self, server_url: str, timeout_seconds: float = 20.0) -> None:
        self.server_url = server_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    async def _list_tools(self) -> list[dict[str, Any]]:
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async with httpx.AsyncClient(
            timeout=self.timeout_seconds, trust_env=False
        ) as http_client:
            async with streamable_http_client(
                self.server_url, http_client=http_client
            ) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    response = await session.list_tools()
                    return [
                        {
                            "name": tool.name,
                            "description": tool.description or "",
                            "input_schema": tool.inputSchema,
                        }
                        for tool in response.tools
                    ]

    async def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async with httpx.AsyncClient(
            timeout=self.timeout_seconds, trust_env=False
        ) as http_client:
            async with streamable_http_client(
                self.server_url, http_client=http_client
            ) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    response = await session.call_tool(name, arguments=arguments)
                if response.isError:
                    messages = [
                        block.text
                        for block in response.content
                        if getattr(block, "type", None) == "text"
                    ]
                    raise MCPClientError("; ".join(messages) or f"MCP tool {name} failed")

                payload = getattr(response, "structuredContent", None)
                if payload is None:
                    payload = getattr(response, "structured_content", None)

                # FastMCP may wrap a structured Python return value in `result`.
                if (
                    isinstance(payload, dict)
                    and set(payload) == {"result"}
                    and isinstance(payload["result"], dict)
                ):
                    payload = payload["result"]

                if isinstance(payload, dict):
                    return payload

                for block in response.content:
                    text = getattr(block, "text", None)
                    if not text:
                        continue
                    try:
                        decoded = json.loads(text)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(decoded, dict):
                        if set(decoded) == {"result"} and isinstance(decoded["result"], dict):
                            return decoded["result"]
                        return decoded

                raise MCPClientError(f"MCP tool {name} returned no structured JSON result")

    def list_tools(self) -> list[dict[str, Any]]:
        try:
            return asyncio.run(
                asyncio.wait_for(self._list_tools(), timeout=self.timeout_seconds)
            )
        except BaseException as exc:
            raise MCPClientError(f"MCP list_tools thất bại: {_leaf_error(exc)}") from exc

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            return asyncio.run(
                asyncio.wait_for(
                    self._call_tool(name, arguments), timeout=self.timeout_seconds
                )
            )
        except MCPClientError:
            raise
        except BaseException as exc:
            raise MCPClientError(
                f"MCP tool {name} thất bại: {_leaf_error(exc)}"
            ) from exc


class MCPToolGateway:
    """Expose MCP tools with the same Python interface used by the agents."""

    def __init__(
        self,
        server_url: str,
        *,
        timeout_seconds: float = 20.0,
        db: Database | None = None,
    ) -> None:
        self.client = MCPToolClient(server_url, timeout_seconds)
        self.db = db or Database()  # Health checks only; application logs go to stdout.
        self.last_trace: TraceItem | None = None

    def list_tools(self) -> list[dict[str, Any]]:
        return self.client.list_tools()

    def _execute(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        started = time.perf_counter()
        payload = self.client.call_tool(name, arguments)
        result = ToolResult.model_validate(payload)
        self.last_trace = TraceItem(
            tool=result.tool,
            source=result.source,
            row_count=len(result.rows),
            duration_ms=round((time.perf_counter() - started) * 1000),
            sql=result.sql,
        )
        return result

    def search_business_knowledge(self, query: str, top_k: int = 5) -> ToolResult:
        return self._execute("search_business_knowledge", {"query": query, "top_k": top_k})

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
        return self._execute(
            "execute_query_plan",
            {
                "question": question,
                "source_kind": source_kind,
                "source_name": source_name,
                "dimensions": dimensions or [],
                "metrics": metrics or [],
                "filters": filters or [],
                "metric_filters": metric_filters or [],
                "order_by": order_by or [],
                "limit": limit,
                "last_n_months": last_n_months,
                "exclude_null_dimensions": exclude_null_dimensions,
            },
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
        return self._execute(
            "query_mart",
            {
                "mart": mart,
                "dimensions": dimensions or [],
                "metrics": metrics or [],
                "filters": filters or [],
                "order_by": order_by or [],
                "limit": limit,
                "last_n_months": last_n_months,
                "metric_filters": metric_filters or [],
            },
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
        return self._execute(
            "query_warehouse",
            {
                "dataset": dataset,
                "dimensions": dimensions or [],
                "metrics": metrics or [],
                "filters": filters or [],
                "metric_filters": metric_filters or [],
                "order_by": order_by or [],
                "limit": limit,
                "last_n_months": last_n_months,
            },
        )

    def query_advanced_analytics(
        self,
        analysis: str,
        project_name: str | None = None,
        target_month: str | None = None,
        lookback_months: int = 6,
        limit: int = 10,
        threshold: float = 2.0,
    ) -> ToolResult:
        return self._execute(
            "query_advanced_analytics",
            {
                "analysis": analysis,
                "project_name": project_name,
                "target_month": target_month,
                "lookback_months": lookback_months,
                "limit": limit,
                "threshold": threshold,
            },
        )

    def get_project_performance(
        self,
        project_name: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        last_n_months: int | None = None,
    ) -> ToolResult:
        return self._execute(
            "get_project_performance",
            {
                "project_name": project_name,
                "start_date": start_date,
                "end_date": end_date,
                "last_n_months": last_n_months,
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
        return self._execute(
            "get_top_resources",
            {
                "limit": limit,
                "project_name": project_name,
                "metric": metric,
                "start_date": start_date,
                "end_date": end_date,
            },
        )

    def get_resource_detail(self, resource_id: str) -> ToolResult:
        return self._execute("get_resource_detail", {"resource_id": resource_id})

    def get_team_usage(
        self, month: str | None = None, team: str | None = None
    ) -> ToolResult:
        return self._execute("get_team_usage", {"month": month, "team": team})

    def forecast_revenue(
        self, limit: int = 5, project_name: str | None = None
    ) -> ToolResult:
        return self._execute(
            "forecast_revenue", {"limit": limit, "project_name": project_name}
        )
