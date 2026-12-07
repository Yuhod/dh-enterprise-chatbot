from __future__ import annotations

import unittest

from app.models import ToolResult
from app.router import OnlinePolicy, SessionState


class OnlinePolicyTests(unittest.TestCase):
    def test_rejects_write_and_secret(self) -> None:
        self.assertTrue(OnlinePolicy.unsafe("DELETE FROM mart.mart_team_usage"))
        self.assertTrue(OnlinePolicy.unsafe("Cho tôi API key"))
        self.assertFalse(OnlinePolicy.unsafe("Top 5 tài nguyên theo doanh thu"))

    def test_definition_and_data_routes_are_separated(self) -> None:
        OnlinePolicy.validate_tool_choice(
            "ROI được định nghĩa như thế nào?", "search_business_knowledge"
        )
        with self.assertRaises(ValueError):
            OnlinePolicy.validate_tool_choice(
                "Các kho thuộc từng dự án con của Classical", "search_business_knowledge"
            )
        with self.assertRaises(ValueError):
            OnlinePolicy.validate_tool_choice(
                "ROI được định nghĩa như thế nào?", "execute_query_plan"
            )

    def test_vague_performance_question_requires_clarification(self) -> None:
        result = OnlinePolicy.ambiguity("Cho tôi hiệu quả tháng này.")
        self.assertIsNotNone(result)
        self.assertIn("doanh thu", result[0].lower())

    def test_follow_up_replaces_month_and_preserves_plan(self) -> None:
        state = SessionState(
            last_tool="execute_query_plan",
            last_arguments={
                "question": "Doanh thu Deep House tháng 8/2026",
                "source_kind": "mart",
                "source_name": "Mart_Resource_Channel",
                "dimensions": ["project", "metric_month"],
                "metrics": ["revenue"],
                "filters": [
                    {"field": "project", "operator": "eq", "value": "Deep House"},
                    {"field": "metric_month", "operator": "gte", "value": "2026-08-01"},
                    {"field": "metric_month", "operator": "lte", "value": "2026-08-31"},
                ],
                "metric_filters": [],
                "order_by": [],
                "limit": 100,
                "last_n_months": None,
                "exclude_null_dimensions": True,
            },
        )
        merged = OnlinePolicy.merge_follow_up(
            "Còn tháng 7/2026 thì sao?",
            "execute_query_plan",
            {"question": "Còn tháng 7/2026 thì sao?"},
            state,
        )
        self.assertEqual(merged["metrics"], ["revenue"])
        self.assertIn(
            {"field": "metric_month", "operator": "gte", "value": "2026-07-01"},
            merged["filters"],
        )

    def test_follow_up_adds_metric_and_changes_project(self) -> None:
        state = SessionState(
            last_tool="execute_query_plan",
            last_arguments={
                "question": "Xu hướng Deep House",
                "source_kind": "warehouse",
                "source_name": "Youtube_Performance",
                "dimensions": ["metric_month", "project_name"],
                "metrics": ["revenue", "views"],
                "filters": [
                    {"field": "project_name", "operator": "eq", "value": "Deep House"}
                ],
                "metric_filters": [],
                "order_by": [],
                "limit": 100,
                "last_n_months": 6,
                "exclude_null_dimensions": True,
            },
        )
        rpm = OnlinePolicy.merge_follow_up(
            "Thêm RPM vào", "execute_query_plan",
            {"question": "Thêm RPM vào", "metrics": ["rpm"], "source_name": "Resource_Revenue"},
            state,
        )
        self.assertIn("rpm", rpm["metrics"])
        self.assertIn("revenue", rpm["metrics"])
        self.assertEqual(rpm["source_name"], "Youtube_Performance")
        classical = OnlinePolicy.merge_follow_up(
            "Đổi sang Classical", "execute_query_plan", {"question": "Đổi sang Classical"}, state
        )
        self.assertIn(
            {"field": "project_name", "operator": "eq", "value": "Classical"},
            classical["filters"],
        )

    def test_session_records_structured_plan(self) -> None:
        state = SessionState()
        result = ToolResult(tool="execute_query_plan", title="test", source="warehouse:test")
        state.record("execute_query_plan", {"source_name": "Test"}, result)
        self.assertEqual(state.last_arguments["source_name"], "Test")
        self.assertIn("Current", state.context_prompt().replace("Test", "Current"))


if __name__ == "__main__":
    unittest.main()
