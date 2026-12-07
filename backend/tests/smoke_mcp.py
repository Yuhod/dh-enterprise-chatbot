"""Run after Docker is healthy: python backend/tests/smoke_mcp.py"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Support both `python -m tests.smoke_mcp` and
# `python tests/smoke_mcp.py` inside the backend container.
BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.mcp_client import MCPToolClient


MCP_URL = os.getenv(
    "MCP_TEST_URL",
    os.getenv("MCP_SERVER_URL", "http://localhost:8001/mcp"),
)
EXPECTED_TOOLS = {
    "search_business_knowledge",
    "execute_query_plan",
    "query_mart",
    "query_warehouse",
    "query_advanced_analytics",
    "get_project_performance",
    "get_top_resources",
    "get_resource_detail",
    "get_team_usage",
    "forecast_revenue",
}


client = MCPToolClient(MCP_URL, timeout_seconds=20)
tool_names = {item["name"] for item in client.list_tools()}
assert tool_names == EXPECTED_TOOLS, (tool_names, EXPECTED_TOOLS)

result = client.call_tool(
    "execute_query_plan",
    {
        "question": "Top 3 tài nguyên theo doanh thu",
        "source_kind": "mart",
        "source_name": "Mart_Resource_Channel",
        "dimensions": ["resource_id", "resource_name", "project"],
        "metrics": ["revenue"],
        "filters": [],
        "metric_filters": [],
        "order_by": [{"field": "revenue", "direction": "desc"}],
        "limit": 3,
        "last_n_months": None,
        "exclude_null_dimensions": True,
    },
)
assert result["tool"] == "execute_query_plan"
assert result["source"] == "mart.mart_resource_channel"
assert len(result["rows"]) == 3

distro = client.call_tool(
    "query_warehouse",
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
        "limit": 10,
        "last_n_months": None,
    },
)
assert distro["tool"] == "query_warehouse"
assert distro["source"] == "warehouse:Distro_Performance"
assert distro["rows"]

advanced = client.call_tool(
    "query_advanced_analytics",
    {
        "analysis": "team_revenue_growth_contribution",
        "project_name": None,
        "target_month": "2026-08-01",
        "lookback_months": 6,
        "limit": 10,
        "threshold": 2,
    },
)
assert advanced["tool"] == "query_advanced_analytics"
assert advanced["rows"]

print("MCP list_tools PASS:", sorted(tool_names))
print("MCP call_tool PASS:", result["rows"][0])
print("MCP query_warehouse PASS:", distro["rows"][0])
print("MCP advanced analytics PASS:", advanced["rows"][0])
