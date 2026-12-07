from __future__ import annotations

from copy import deepcopy
import json
from typing import Any

from .config import settings
from .metadata_runtime import metadata_paths, metadata_signature
from .models import ChatResponse, ToolResult
from .result_quality import answer_needs_repair, fallback_answer
from .router import OnlinePolicy, SessionStore
from .tools import ToolService, execute_tool


SYSTEM_INSTRUCTIONS = """
Bạn là DH Data Assistant, gồm hai vai trò: lập QueryPlan và phân tích kết quả.

QUY TẮC ROUTING:
- Chỉ dùng search_business_knowledge khi người dùng hỏi định nghĩa, công thức, grain, ý nghĩa cột hoặc quan hệ dữ liệu.
- Mọi câu hỏi cần danh sách hoặc con số thật phải dùng execute_query_plan. Không dùng RAG để thay cho SELECT.
- Dùng query_advanced_analytics cho contribution, Pareto, percentile, cohort, anomaly, SLA drill-down hoặc ROI đa Fact.
- Dùng forecast_revenue chỉ cho dự báo. Không tự tạo số.

QUY TẮC QUERY PLAN:
- Chọn đúng source, dimension, metric, filter thời gian, order và limit theo nguyên văn câu hỏi.
- Câu hỏi về entity phải trả cả mã và tên nếu source hỗ trợ, ví dụ resource_id + resource_name, video_id + video_name.
- “cao nhất/thấp nhất/top” bắt buộc order theo đúng metric được hỏi.
- “tăng/giảm” phải dùng metric tăng trưởng hoặc so sánh hai kỳ, không trả raw rows rồi để người dùng tự tính.
- Loại dimension NULL mặc định. Không tạo SQL thô; plan phải qua compiler whitelist.
- Câu mơ hồ như “hiệu quả tháng này” phải hỏi KPI/phạm vi, không tự chọn Team Usage.

QUY TẮC TRẢ LỜI:
- Trả lời trực tiếp câu hỏi ở câu đầu, nêu số, đơn vị và phạm vi thời gian.
- Sau đó nêu 1–3 nhận xét thực sự suy ra từ kết quả; không kết luận nguyên nhân khi dữ liệu chỉ cho thấy tương quan.
- Nêu cảnh báo nếu thiếu tháng, có NULL, tỷ lệ ngoài miền hoặc dữ liệu không đủ.
- Không trả kiểu “Đã trả N dòng”. Không in tên cột kỹ thuật trong câu văn nếu có tên nghiệp vụ.
- Nếu chỉ có một tháng thì không gọi đó là xu hướng.
- Không quy doanh thu về nhân sự quản lý kênh khi chưa có attribution rule.
- Forecast là baseline, chưa phải ML production và chưa có khoảng tin cậy.
""".strip()


def _nullable_string(description: str) -> dict[str, Any]:
    return {"type": ["string", "null"], "description": description}


TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "search_business_knowledge",
        "description": "RAG retrieval cho KPI, Data Dictionary, công thức, grain, quan hệ và business rule.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 10}
            },
            "required": ["query", "top_k"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "execute_query_plan",
        "description": (
            "Công cụ duy nhất cho truy vấn số liệu linh hoạt. AI chọn một Mart hoặc "
            "warehouse dataset, field/filter/group/order; server kiểm tra lại bằng "
            "business plan validator trước khi biên dịch SELECT read-only."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "Giữ nguyên câu hỏi hiện tại để validator kiểm tra ngữ nghĩa."},
                "source_kind": {"type": "string", "enum": ["mart", "warehouse"]},
                "source_name": {"type": "string"},
                "dimensions": {"type": "array", "items": {"type": "string"}},
                "metrics": {"type": "array", "items": {"type": "string"}},
                "filters": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "field": {"type": "string"},
                            "operator": {"type": "string", "enum": ["eq", "ne", "gte", "lte", "gt", "lt", "contains"]},
                            "value": {"type": "string"}
                        },
                        "required": ["field", "operator", "value"],
                        "additionalProperties": False
                    }
                },
                "metric_filters": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "metric": {"type": "string"},
                            "operator": {"type": "string", "enum": ["eq", "ne", "gte", "lte", "gt", "lt"]},
                            "value": {"type": "string"}
                        },
                        "required": ["metric", "operator", "value"],
                        "additionalProperties": False
                    }
                },
                "order_by": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "field": {"type": "string"},
                            "direction": {"type": "string", "enum": ["asc", "desc"]}
                        },
                        "required": ["field", "direction"],
                        "additionalProperties": False
                    }
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "last_n_months": {"type": ["integer", "null"], "minimum": 1, "maximum": 60},
                "exclude_null_dimensions": {"type": "boolean"}
            },
            "required": [
                "question", "source_kind", "source_name", "dimensions", "metrics",
                "filters", "metric_filters", "order_by", "limit", "last_n_months",
                "exclude_null_dimensions"
            ],
            "additionalProperties": False
        },
        "strict": True
    },
    {
        "type": "function",
        "name": "query_mart",
        "description": "Truy vấn linh hoạt SELECT/filter/group/order trên một trong bốn Mart bằng query plan whitelist.",
        "parameters": {
            "type": "object",
            "properties": {
                "mart": {"type": "string", "enum": ["Mart_Team_Usage", "Mart_Resource_Channel", "Mart_Avg_SLA_Ord_Disribution", "Mart_Resources_Video_Channel"]},
                "dimensions": {"type": "array", "items": {"type": "string"}},
                "metrics": {"type": "array", "items": {"type": "string"}},
                "filters": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "field": {"type": "string"},
                            "operator": {"type": "string", "enum": ["eq", "ne", "gte", "lte", "gt", "lt", "contains"]},
                            "value": {"type": "string", "description": "Giá trị filter; dùng ISO YYYY-MM-DD cho ngày."}
                        },
                        "required": ["field", "operator", "value"],
                        "additionalProperties": False
                    }
                },
                "order_by": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"field": {"type": "string"}, "direction": {"type": "string", "enum": ["asc", "desc"]}},
                        "required": ["field", "direction"],
                        "additionalProperties": False
                    }
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "last_n_months": {
                    "type": ["integer", "null"], "minimum": 1, "maximum": 60,
                    "description": "Số tháng gần nhất tính từ kỳ lớn nhất trong Mart hoặc null."
                },
                "metric_filters": {
                    "type": "array",
                    "description": "Điều kiện HAVING an toàn trên metric sau tổng hợp.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "metric": {"type": "string"},
                            "operator": {"type": "string", "enum": ["eq", "gte", "lte", "gt", "lt"]},
                            "value": {"type": "string"}
                        },
                        "required": ["metric", "operator", "value"],
                        "additionalProperties": False
                    }
                }
            },
            "required": ["mart", "dimensions", "metrics", "filters", "order_by", "limit", "last_n_months", "metric_filters"],
            "additionalProperties": False
        },
        "strict": True
    },
    {
        "type": "function",
        "name": "query_warehouse",
        "description": (
            "Controlled Text-to-SQL cho Dim–Fact joins. Dataset/fields: "
            "Project_Hierarchy(project_name, project_status, sub_project_name, repository_name); "
            "Resource_Catalog(resource_id, resource_name, resource_type, repository_name, sub_project_name, project_name, acceptance_date; resource_count, acceptance_score_avg, acceptance_cost_total); "
            "Youtube_Performance(metric_month, video_id/name, channel_id/name, project_name, network, company; revenue, views, rpm, video_count, channel_count); "
            "Distribution_Usage(metric_month, resource_id, isrc, team, department, employee, is_used; distributed_resources, usage_resources, usage_rate_pct); "
            "Production_Artist(production_plan_detail_id, plan_name, production_month, so_detail_id, artist_id/name, resource_id/name, project_name; assignment_count, artist_count, resource_count); "
            "Purchase_Orders(po_id, dates, status, employee, team, repository_name, project_name; po_count, ordered_quantity); "
            "Resource_Cost(metric_month, resource_id/name, repository_name, project_name; total_cost, additional_cost, combined_cost); "
            "Distro_Performance(metric_month, platform, isrc, artist, resource_id; revenue, streams, views, exchange_rate_avg, isrc_count); "
            "Resource_Revenue(metric_month, resource_id/name, project_name, video/channel; revenue, views, rpm); "
            "Resource_Video_Lineage(resource/isrc/editing/video/channel/network/employee/project; resource_count, video_count, channel_count); "
            "Distribution_SLA(resource, PO dates, team, repository/project; avg/max_distribution_sla_days); "
            "Cross_Source_Revenue(metric_month, resource/project; youtube_revenue, distro_revenue, total_revenue); "
            "Music_Evaluation(review_date, resource/project/reviewer; internal_score_avg, marketing_score_avg, reviewer_score_avg)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "dataset": {
                    "type": "string",
                    "enum": [
                        "Project_Hierarchy", "Resource_Catalog", "Youtube_Performance",
                        "Distribution_Usage", "Production_Artist", "Purchase_Orders",
                        "Resource_Cost", "Distro_Performance", "Resource_Revenue",
                        "Resource_Video_Lineage", "Distribution_SLA",
                        "Cross_Source_Revenue", "Music_Evaluation"
                    ]
                },
                "dimensions": {"type": "array", "items": {"type": "string"}},
                "metrics": {"type": "array", "items": {"type": "string"}},
                "filters": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "field": {"type": "string"},
                            "operator": {"type": "string", "enum": ["eq", "ne", "gte", "lte", "gt", "lt", "contains"]},
                            "value": {"type": "string", "description": "Giá trị; ngày dùng ISO YYYY-MM-DD."}
                        },
                        "required": ["field", "operator", "value"],
                        "additionalProperties": False
                    }
                },
                "metric_filters": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "metric": {"type": "string"},
                            "operator": {"type": "string", "enum": ["eq", "ne", "gte", "lte", "gt", "lt"]},
                            "value": {"type": "string"}
                        },
                        "required": ["metric", "operator", "value"],
                        "additionalProperties": False
                    }
                },
                "order_by": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "field": {"type": "string"},
                            "direction": {"type": "string", "enum": ["asc", "desc"]}
                        },
                        "required": ["field", "direction"],
                        "additionalProperties": False
                    }
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "last_n_months": {"type": ["integer", "null"], "minimum": 1, "maximum": 60}
            },
            "required": ["dataset", "dimensions", "metrics", "filters", "metric_filters", "order_by", "limit", "last_n_months"],
            "additionalProperties": False
        },
        "strict": True
    },
    {
        "type": "function",
        "name": "get_project_performance",
        "description": "Lấy KPI dự án theo tháng với bộ lọc dự án và ngày tùy chọn.",
        "parameters": {
            "type": "object",
            "properties": {
                "project_name": _nullable_string("Deep House, Sóng Âm, Relax hoặc Classical."),
                "start_date": _nullable_string("Ngày ISO YYYY-MM-DD hoặc null."),
                "end_date": _nullable_string("Ngày ISO YYYY-MM-DD hoặc null."),
                "last_n_months": {
                    "type": ["integer", "null"],
                    "minimum": 1,
                    "maximum": 24,
                    "description": "Số tháng gần nhất hoặc null.",
                },
            },
            "required": ["project_name", "start_date", "end_date", "last_n_months"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "query_advanced_analytics",
        "description": (
            "Các template SQL nâng cao đã kiểm soát. Map analysis: "
            "team_declining_usage_rising_revenue (usage giảm 3 tháng, revenue tăng); "
            "team_revenue_growth_contribution (team đóng góp vào delta doanh thu); "
            "resource_high_views_low_rpm (top 20% views, RPM dưới median); "
            "top_resource_revenue_contribution (top N contribution); "
            "resource_revenue_pareto (số resource đạt ngưỡng cumulative, threshold mặc định 80); "
            "project_high_rpm_below_average_views; resource_acceptance_cohort; "
            "resource_revenue_anomaly (z-score, threshold mặc định 2); "
            "sla_vs_revenue_growth; sla_contribution_drilldown; project_roi."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "analysis": {
                    "type": "string",
                    "enum": [
                        "team_declining_usage_rising_revenue",
                        "team_revenue_growth_contribution",
                        "resource_high_views_low_rpm",
                        "top_resource_revenue_contribution",
                        "resource_revenue_pareto",
                        "project_high_rpm_below_average_views",
                        "resource_acceptance_cohort",
                        "resource_revenue_anomaly",
                        "sla_vs_revenue_growth",
                        "sla_contribution_drilldown",
                        "project_roi"
                    ]
                },
                "project_name": _nullable_string("Tên dự án hoặc null."),
                "target_month": _nullable_string("Một ngày ISO thuộc tháng đích hoặc null để dùng kỳ mới nhất."),
                "lookback_months": {"type": "integer", "minimum": 3, "maximum": 24},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "threshold": {
                    "type": "number", "minimum": 0, "maximum": 100,
                    "description": "80 cho Pareto; 2 cho z-score; analysis khác có thể giữ 2."
                }
            },
            "required": ["analysis", "project_name", "target_month", "lookback_months", "limit", "threshold"],
            "additionalProperties": False
        },
        "strict": True
    },
    {
        "type": "function",
        "name": "get_top_resources",
        "description": "Xếp hạng tài nguyên theo revenue, views, channel_use hoặc video_use.",
        "parameters": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                "project_name": _nullable_string("Tên dự án hoặc null."),
                "metric": {"type": "string", "enum": ["revenue", "views", "channel_use", "video_use"]},
                "start_date": _nullable_string("Ngày ISO YYYY-MM-DD hoặc null."),
                "end_date": _nullable_string("Ngày ISO YYYY-MM-DD hoặc null."),
            },
            "required": ["limit", "project_name", "metric", "start_date", "end_date"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "get_resource_detail",
        "description": "Lấy KPI lũy kế của một tài nguyên theo resource/DH Stock ID.",
        "parameters": {
            "type": "object",
            "properties": {"resource_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,80}$"}},
            "required": ["resource_id"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "get_team_usage",
        "description": "Lấy tỷ lệ tài nguyên được sử dụng theo team và tháng.",
        "parameters": {
            "type": "object",
            "properties": {
                "month": _nullable_string("Một ngày ISO thuộc tháng cần xem hoặc null."),
                "team": _nullable_string("Tên team hoặc null."),
            },
            "required": ["month", "team"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "forecast_revenue",
        "description": "Dự báo baseline doanh thu tháng kế tiếp theo tài nguyên.",
        "parameters": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                "project_name": _nullable_string("Tên dự án hoặc null."),
            },
            "required": ["limit", "project_name"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]


_RUNTIME_TOOLS_SIGNATURE: tuple[tuple[str, int, int], ...] | None = None
_RUNTIME_TOOLS_CACHE: list[dict[str, Any]] | None = None


def get_runtime_tools() -> list[dict[str, Any]]:
    """Build model tool schemas from the active hot-reloaded metadata catalog."""

    global _RUNTIME_TOOLS_SIGNATURE, _RUNTIME_TOOLS_CACHE
    try:
        paths = metadata_paths()
        signature = metadata_signature(paths["root"])
        if signature == _RUNTIME_TOOLS_SIGNATURE and _RUNTIME_TOOLS_CACHE is not None:
            return deepcopy(_RUNTIME_TOOLS_CACHE)
        semantic = json.loads(paths["semantic_model"].read_text(encoding="utf-8"))
        warehouse = json.loads(paths["warehouse_model"].read_text(encoding="utf-8"))
    except (KeyError, OSError, ValueError, TypeError):
        # Startup validation already protects the normal path. Retaining the
        # static catalog here keeps diagnostics/chat available if a local
        # developer temporarily edits metadata into an invalid state.
        return [
            item for item in deepcopy(TOOLS)
            if item["name"] in {
                "search_business_knowledge",
                "execute_query_plan",
                "query_advanced_analytics",
                "forecast_revenue",
            }
        ]

    runtime = deepcopy(TOOLS)
    result: list[dict[str, Any]] = []
    marts = semantic.get("marts", [])
    datasets = warehouse.get("datasets", [])
    for tool in runtime:
        if tool["name"] == "execute_query_plan":
            source_names = [str(item["name"]) for item in [*marts, *datasets]]
            if not source_names:
                continue
            tool["parameters"]["properties"]["source_name"]["enum"] = source_names
            catalog = []
            for kind, items in (("mart", marts), ("warehouse", datasets)):
                for item in items:
                    dimensions = ", ".join(
                        str(field["name"]) for field in item.get("dimensions", [])
                    ) or "—"
                    metrics = ", ".join(
                        str(field["name"]) for field in item.get("metrics", [])
                    ) or "—"
                    catalog.append(
                        f"{kind}:{item['name']}(dimensions: {dimensions}; metrics: {metrics})"
                    )
            tool["description"] = (
                "Query plan duy nhất cho SELECT số liệu. Catalog hiện hành: "
                + "; ".join(catalog)
            )
        elif tool["name"] not in {
            "search_business_knowledge",
            "query_advanced_analytics",
            "forecast_revenue",
        }:
            # Legacy MCP methods remain callable for compatibility, but the LLM
            # sees one governed query tool to avoid overlapping tool selection.
            continue
        result.append(tool)

    _RUNTIME_TOOLS_SIGNATURE = signature
    _RUNTIME_TOOLS_CACHE = result
    return deepcopy(result)


class OpenAIChatAgent:
    def __init__(self, tools: ToolService, sessions: SessionStore) -> None:
        from openai import OpenAI

        self.client = OpenAI(api_key=settings.openai_api_key)
        self.tools = tools
        self.sessions = sessions

    def chat(self, question: str, session_id: str) -> ChatResponse:
        state = self.sessions.get(session_id)
        input_items: list[Any] = list(state.messages[-8:])
        input_items.append({"role": "user", "content": question})
        results: list[ToolResult] = []
        traces = []
        tool_errors: list[str] = []
        runtime_tools = get_runtime_tools()
        repair_requested = False
        instructions = SYSTEM_INSTRUCTIONS + "\n\n" + state.context_prompt()

        for _ in range(3):
            response = self.client.responses.create(
                model=settings.openai_model,
                instructions=instructions,
                input=input_items,
                tools=runtime_tools,
            )
            input_items += list(response.output)
            calls = [item for item in response.output if item.type == "function_call"]
            if not calls:
                answer = response.output_text
                if answer_needs_repair(answer, results[-1] if results else None) and results and not repair_requested:
                    repair_requested = True
                    input_items.append(
                        {
                            "role": "user",
                            "content": (
                                "Viết lại câu trả lời đúng trọng tâm câu hỏi ban đầu. "
                                "Câu đầu phải có kết luận và số/đơn vị; sau đó nhận xét, "
                                "cảnh báo dữ liệu nếu có. Không gọi thêm tool và không nói 'đã trả N dòng'."
                            ),
                        }
                    )
                    continue
                if not answer and results:
                    answer = fallback_answer(results[-1])
                if not answer and tool_errors:
                    answer = f"Chưa thể tạo truy vấn hợp lệ. Lỗi cuối: {tool_errors[-1]}"
                answer = answer or "Câu hỏi chưa khớp dataset hoặc KPI được hỗ trợ."
                state.messages.extend(
                    [
                        {"role": "user", "content": question},
                        {"role": "assistant", "content": answer},
                    ]
                )
                state.messages = state.messages[-10:]
                return ChatResponse(
                    session_id=session_id,
                    answer=answer,
                    mode="openai",
                    result=results[-1] if results else None,
                    traces=traces,
                )

            for call in calls:
                arguments = json.loads(call.arguments)
                try:
                    OnlinePolicy.validate_tool_choice(question, call.name)
                    arguments = OnlinePolicy.merge_follow_up(
                        question, call.name, arguments, state
                    )
                    if call.name == "execute_query_plan":
                        arguments["question"] = question
                    result = execute_tool(self.tools, call.name, arguments)
                except Exception as exc:
                    error_message = str(exc).replace("\n", " ")[:600]
                    tool_errors.append(error_message)
                    input_items.append(
                        {
                            "type": "function_call_output",
                            "call_id": call.call_id,
                            "output": json.dumps(
                                {
                                    "error": error_message,
                                    "retryable": True,
                                    "instruction": "Sửa query plan theo schema tool rồi gọi lại; không tự tạo số.",
                                },
                                ensure_ascii=False,
                            ),
                        }
                    )
                    continue
                results.append(result)
                recorded_arguments = arguments
                if result.query_plan:
                    recorded_arguments = {
                        "question": question,
                        **result.query_plan.model_dump(mode="json"),
                    }
                state.record(call.name, recorded_arguments, result)
                if self.tools.last_trace:
                    traces.append(self.tools.last_trace)
                input_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call.call_id,
                        "output": json.dumps(result.model_dump(mode="json"), ensure_ascii=False),
                    }
                )

        answer = fallback_answer(results[-1] if results else None)
        if tool_errors and not results:
            answer += f" Lỗi cuối: {tool_errors[-1]}"
        state.messages.extend(
            [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]
        )
        state.messages = state.messages[-10:]
        return ChatResponse(
            session_id=session_id,
            answer=answer,
            mode="openai",
            result=results[-1] if results else None,
            traces=traces,
        )
