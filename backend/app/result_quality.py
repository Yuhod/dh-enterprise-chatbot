from __future__ import annotations

import calendar
import re
from datetime import date, datetime
from typing import Any

from .models import ChartSpec, ToolResult


BUSINESS_LABELS = {
    "metric_month": "Tháng",
    "project": "Dự án",
    "project_name": "Dự án",
    "sub_project": "Dự án con",
    "sub_project_name": "Dự án con",
    "repository": "Kho",
    "repository_name": "Kho",
    "resource_id": "Mã tài nguyên",
    "resource_name": "Tài nguyên",
    "resource_type": "Loại tài nguyên",
    "video_id": "Mã video",
    "video_name": "Video",
    "channel_id": "Mã kênh",
    "channel_name": "Kênh",
    "team": "Team",
    "artist": "Nghệ sĩ",
    "artist_name": "Nghệ sĩ",
    "platform": "Nền tảng",
    "isrc": "ISRC",
    "revenue": "Doanh thu",
    "total_revenue": "Tổng doanh thu",
    "total_revenue_usd": "Tổng doanh thu",
    "youtube_revenue": "Doanh thu YouTube",
    "distro_revenue": "Doanh thu phân phối",
    "views": "Lượt xem",
    "streams": "Lượt stream",
    "rpm": "RPM",
    "roi_pct": "ROI",
    "usage_rate_pct": "Tỷ lệ sử dụng",
    "growth_revenue_pct": "Tăng trưởng doanh thu",
    "growth_view_pct": "Tăng trưởng lượt xem",
    "avg_distribution_sla_days": "SLA phân phối trung bình",
    "resource_count": "Số tài nguyên",
    "video_count": "Số video",
    "channel_count": "Số kênh",
}

BUSINESS_UNITS = {
    "revenue": "USD",
    "total_revenue": "USD",
    "total_revenue_usd": "USD",
    "youtube_revenue": "USD",
    "distro_revenue": "USD",
    "forecast_revenue_usd": "USD",
    "views": "lượt xem",
    "streams": "lượt stream",
    "rpm": "USD / 1.000 lượt xem",
    "roi_pct": "%",
    "usage_rate_pct": "%",
    "growth_revenue_pct": "%",
    "growth_view_pct": "%",
    "avg_distribution_sla_days": "ngày",
}


def _month_value(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date().replace(day=1)
    if isinstance(value, date):
        return value.replace(day=1)
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10]).replace(day=1)
        except ValueError:
            return None
    return None


def _coverage_warning(
    question: str,
    rows: list[dict[str, Any]],
    available_periods: list[Any] | None = None,
) -> str | None:
    months = sorted(
        {
            parsed
            for value in (
                available_periods
                if available_periods is not None
                else [row.get("metric_month") for row in rows]
            )
            if (parsed := _month_value(value)) is not None
        }
    )
    if not months:
        return None
    q = question.lower()
    quarter_match = re.search(r"qu[ýy]\s*([1-4])\s*(?:năm|/|-)?\s*(20\d{2})", q)
    if quarter_match:
        quarter, year = int(quarter_match.group(1)), int(quarter_match.group(2))
        expected = {
            date(year, (quarter - 1) * 3 + offset, 1) for offset in (1, 2, 3)
        }
        missing = sorted(expected - set(months))
        if missing:
            text = ", ".join(item.strftime("%m/%Y") for item in missing)
            return f"Dữ liệu chưa đủ toàn quý; đang thiếu kỳ {text}."
    recent_match = re.search(r"(\d{1,2})\s*tháng\s*(?:gần|gần nhất|cuối)", q)
    if recent_match and len(months) < int(recent_match.group(1)):
        return (
            f"Nguồn hiện chỉ trả {len(months)} tháng có dữ liệu trong khi câu hỏi yêu cầu "
            f"{int(recent_match.group(1))} tháng."
        )
    return None


def _chart_for(result: ToolResult) -> ChartSpec | None:
    if result.chart or not result.query_plan or len(result.rows) < 2:
        return result.chart
    plan = result.query_plan
    dimensions = [field for field in plan.dimensions if any(field in row for row in result.rows)]
    metrics = [field for field in plan.metrics if any(field in row for row in result.rows)]
    if not dimensions or not metrics:
        return None
    if "metric_month" in dimensions:
        x = "metric_month"
        chart_type = "line"
    else:
        x = next(
            (
                field
                for field in dimensions
                if field.endswith("_name") or field in {"project", "team", "platform", "isrc"}
            ),
            dimensions[0],
        )
        chart_type = "bar"
    dual = any(field in metrics for field in ("views", "streams")) and any(
        "revenue" in field or field == "rpm" for field in metrics
    )
    title_metrics = ", ".join(BUSINESS_LABELS.get(field, field) for field in metrics)
    return ChartSpec(
        type=chart_type,
        x=x,
        y=metrics,
        title=f"{title_metrics} theo {BUSINESS_LABELS.get(x, x).lower()}",
        labels={field: BUSINESS_LABELS.get(field, field) for field in [x, *metrics]},
        units={field: BUSINESS_UNITS[field] for field in metrics if field in BUSINESS_UNITS},
        y_axis_mode="dual" if dual else "single",
    )


def enhance_result(question: str, result: ToolResult) -> ToolResult:
    """Apply display, NULL, range and time-coverage rules after execution."""

    warnings = list(result.warnings)
    if result.query_plan and result.query_plan.exclude_null_dimensions:
        required = [
            field
            for field in result.query_plan.dimensions
            if field.endswith("_name") or field in {"team", "artist", "platform", "isrc", "project"}
        ]
        if required:
            before = len(result.rows)
            result.rows = [
                row for row in result.rows
                if all(row.get(field) not in (None, "") for field in required)
            ]
            removed = before - len(result.rows)
            if removed:
                warnings.append(f"Đã loại {removed} dòng thiếu dimension nghiệp vụ.")

    for row in result.rows:
        for field, value in row.items():
            if not field.endswith("_pct") or value is None:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if field == "usage_rate_pct" and not 0 <= number <= 100:
                warnings.append(
                    f"Phát hiện {field}={number:g}% ngoài miền 0–100%; cần kiểm tra grain/source Mart."
                )
                break

    coverage = _coverage_warning(
        question, result.rows, result.summary.get("available_periods")
    )
    if coverage:
        warnings.append(coverage)
    result.warnings = list(dict.fromkeys(warnings))
    result.chart = _chart_for(result)
    return result


def answer_needs_repair(answer: str | None, result: ToolResult | None) -> bool:
    if not answer:
        return True
    normalized = " ".join(answer.lower().split())
    generic = (
        "đã trả" in normalized
        or "chi tiết và nguồn được hiển thị" in normalized
        or "không tạo được câu trả lời" in normalized
    )
    if generic:
        return True
    if result and result.rows and result.tool != "search_business_knowledge":
        has_number = bool(re.search(r"\d", answer))
        if not has_number:
            return True
        if result.warnings and not any(word in normalized for word in ("lưu ý", "thiếu", "cảnh báo")):
            return True
    return False


def fallback_answer(result: ToolResult | None) -> str:
    if result is None:
        return "Câu hỏi chưa đủ thông tin để tạo truy vấn an toàn."
    if not result.rows:
        return "Không tìm thấy dữ liệu phù hợp với điều kiện đã chọn."
    if result.tool == "search_business_knowledge":
        row = result.rows[0]
        answer = f"{row.get('name') or row.get('code')}: {row.get('definition', '')}".strip()
        if row.get("formula"):
            answer += f" Công thức: {row['formula']}."
        if row.get("unit"):
            answer += f" Đơn vị: {row['unit']}."
        if row.get("caveat"):
            answer += f" Lưu ý: {row['caveat']}."
        return answer

    row = result.rows[0]
    values = []
    for field, value in row.items():
        if value is None:
            continue
        label = BUSINESS_LABELS.get(field, field.replace("_", " "))
        unit = BUSINESS_UNITS.get(field, "")
        if isinstance(value, float):
            rendered = f"{value:,.2f}"
        elif isinstance(value, int):
            rendered = f"{value:,}"
        else:
            rendered = str(value)
        values.append(f"{label}: {rendered}{(' ' + unit) if unit else ''}")
        if len(values) == 4:
            break
    answer = f"Kết quả nổi bật: {'; '.join(values)}."
    if len(result.rows) > 1:
        answer += f" Bảng chi tiết có {len(result.rows)} dòng."
    if result.warnings:
        answer += " Lưu ý: " + " ".join(result.warnings)
    return answer
