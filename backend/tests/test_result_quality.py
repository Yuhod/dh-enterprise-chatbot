from __future__ import annotations

import unittest

from app.models import QueryPlan, ToolResult
from app.result_quality import answer_needs_repair, enhance_result, fallback_answer


class ResultQualityTests(unittest.TestCase):
    def test_null_entity_rows_are_removed_and_warning_is_added(self) -> None:
        result = ToolResult(
            tool="execute_query_plan",
            title="Video",
            source="warehouse:Resource_Video_Lineage",
            rows=[
                {"video_name": None, "resource_count": 7526},
                {"video_name": "Video 01", "resource_count": 3},
            ],
            query_plan=QueryPlan(
                source_kind="warehouse",
                source_name="Resource_Video_Lineage",
                dimensions=["video_name"],
                metrics=["resource_count"],
            ),
        )
        enhanced = enhance_result("Số tài nguyên trên mỗi video", result)
        self.assertEqual(enhanced.rows, [{"video_name": "Video 01", "resource_count": 3}])
        self.assertTrue(any("thiếu dimension" in item for item in enhanced.warnings))

    def test_revenue_and_views_trend_uses_dual_axis_and_business_labels(self) -> None:
        result = ToolResult(
            tool="execute_query_plan",
            title="Trend",
            source="mart.mart_resource_channel",
            rows=[
                {"metric_month": "2026-07-01", "revenue": 100.0, "views": 100000},
                {"metric_month": "2026-08-01", "revenue": 120.0, "views": 90000},
            ],
            query_plan=QueryPlan(
                source_kind="mart",
                source_name="Mart_Resource_Channel",
                dimensions=["metric_month"],
                metrics=["revenue", "views"],
            ),
        )
        enhanced = enhance_result("Xu hướng doanh thu và lượt xem", result)
        self.assertEqual(enhanced.chart.y_axis_mode, "dual")
        self.assertEqual(enhanced.chart.labels["revenue"], "Doanh thu")
        self.assertEqual(enhanced.chart.labels["views"], "Lượt xem")

    def test_incomplete_time_range_and_invalid_usage_are_reported(self) -> None:
        result = ToolResult(
            tool="execute_query_plan",
            title="Usage",
            source="warehouse:Distribution_Usage",
            rows=[
                {"metric_month": "2026-07-01", "usage_rate_pct": 345.0},
                {"metric_month": "2026-08-01", "usage_rate_pct": 75.0},
            ],
            query_plan=QueryPlan(
                source_kind="warehouse",
                source_name="Distribution_Usage",
                dimensions=["metric_month"],
                metrics=["usage_rate_pct"],
            ),
        )
        enhanced = enhance_result("Tỷ lệ sử dụng quý 3/2026", result)
        self.assertTrue(any("0–100%" in item for item in enhanced.warnings))
        self.assertTrue(any("09/2026" in item for item in enhanced.warnings))

    def test_generic_or_numberless_answers_are_repaired(self) -> None:
        result = ToolResult(
            tool="execute_query_plan",
            title="Views",
            source="warehouse:Youtube_Performance",
            rows=[{"views": 38231011}],
        )
        self.assertTrue(answer_needs_repair("Đã trả 1 dòng dữ liệu.", result))
        self.assertTrue(answer_needs_repair("Kết quả đã có trong bảng.", result))
        self.assertFalse(answer_needs_repair("Tổng lượt xem tháng 8 là 38.231.011 lượt.", result))
        self.assertIn("38,231,011", fallback_answer(result))


if __name__ == "__main__":
    unittest.main()

