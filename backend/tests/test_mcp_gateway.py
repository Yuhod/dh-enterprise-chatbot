from __future__ import annotations

import unittest

from app.mcp_client import MCPToolGateway


class FakeMCPClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def list_tools(self) -> list[dict]:
        return [{"name": "get_top_resources", "input_schema": {"type": "object"}}]

    def call_tool(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, arguments))
        return {
            "tool": name,
            "title": "Top resources",
            "source": "mart.mart_resource_channel",
            "rows": [{"resource_name": "Sky 40"}],
            "summary": {},
            "chart": None,
            "sql": "SELECT read_only",
            "note": None,
        }


class MCPToolGatewayTests(unittest.TestCase):
    def test_gateway_calls_mcp_and_builds_trace(self) -> None:
        gateway = MCPToolGateway("http://mcp:8001/mcp", db=object())
        gateway.client = FakeMCPClient()

        result = gateway.get_top_resources(limit=3, metric="revenue")

        self.assertEqual(result.rows[0]["resource_name"], "Sky 40")
        self.assertEqual(gateway.client.calls[0][0], "get_top_resources")
        self.assertEqual(gateway.client.calls[0][1]["limit"], 3)
        self.assertEqual(gateway.last_trace.tool, "get_top_resources")
        self.assertEqual(gateway.last_trace.source, "mart.mart_resource_channel")

    def test_gateway_calls_controlled_warehouse_query(self) -> None:
        gateway = MCPToolGateway("http://mcp:8001/mcp", db=object())
        gateway.client = FakeMCPClient()

        gateway.query_warehouse(
            dataset="Distro_Performance",
            dimensions=["platform", "isrc"],
            metrics=["streams"],
            order_by=[{"field": "streams", "direction": "desc"}],
            limit=10,
        )

        name, arguments = gateway.client.calls[0]
        self.assertEqual(name, "query_warehouse")
        self.assertEqual(arguments["dataset"], "Distro_Performance")
        self.assertEqual(arguments["metrics"], ["streams"])

    def test_gateway_calls_unified_query_plan(self) -> None:
        gateway = MCPToolGateway("http://mcp:8001/mcp", db=object())
        gateway.client = FakeMCPClient()
        gateway.execute_query_plan(
            question="Top 3 tài nguyên theo doanh thu",
            source_kind="mart",
            source_name="Mart_Resource_Channel",
            dimensions=["resource_id", "resource_name"],
            metrics=["revenue"],
            order_by=[{"field": "revenue", "direction": "desc"}],
            limit=3,
        )
        name, arguments = gateway.client.calls[0]
        self.assertEqual(name, "execute_query_plan")
        self.assertEqual(arguments["source_name"], "Mart_Resource_Channel")
        self.assertEqual(arguments["limit"], 3)

    def test_gateway_calls_advanced_analytics(self) -> None:
        gateway = MCPToolGateway("http://mcp:8001/mcp", db=object())
        gateway.client = FakeMCPClient()
        gateway.query_advanced_analytics(
            "resource_revenue_pareto", lookback_months=12, threshold=80
        )
        name, arguments = gateway.client.calls[0]
        self.assertEqual(name, "query_advanced_analytics")
        self.assertEqual(arguments["analysis"], "resource_revenue_pareto")
        self.assertEqual(arguments["threshold"], 80)


if __name__ == "__main__":
    unittest.main()
