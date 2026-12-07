from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from .config import settings
from .models import ChatResponse, ToolResult
from .openai_agent import SYSTEM_INSTRUCTIONS, TOOLS, get_runtime_tools
from .result_quality import answer_needs_repair, fallback_answer
from .router import OnlinePolicy, SessionStore
from .tools import ToolService, execute_tool


def _gemini_json_schema(value: Any) -> Any:
    """Convert the Responses tool schema to Gemini's OpenAI-compatible subset."""
    if isinstance(value, list):
        return [_gemini_json_schema(item) for item in value]
    if not isinstance(value, dict):
        return value

    converted = {}
    for key, item in value.items():
        # Gemini derives object strictness from the declared properties. Dropping
        # this keyword avoids compatibility errors on older free-tier models.
        if key == "additionalProperties":
            continue
        if key == "type" and isinstance(item, list):
            non_null = [part for part in item if part != "null"]
            converted[key] = non_null[0] if non_null else "string"
            converted["nullable"] = "null" in item
            continue
        converted[key] = _gemini_json_schema(item)
    return converted


def _to_gemini_tools(
    source_tools: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for tool in deepcopy(source_tools if source_tools is not None else TOOLS):
        result.append(
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": _gemini_json_schema(tool["parameters"]),
                },
            }
        )
    return result


GEMINI_TOOLS = _to_gemini_tools(
    [
        item for item in TOOLS
        if item["name"] in {
            "search_business_knowledge",
            "execute_query_plan",
            "query_advanced_analytics",
            "forecast_revenue",
        }
    ]
)


def _serialize_gemini_tool_call(call: Any) -> dict[str, Any]:
    """Serialize a Gemini tool call without dropping its thought signature.

    Gemini 3 returns the signature as the provider-specific field
    ``extra_content.google.thought_signature`` on the first tool call.  The
    OpenAI-compatible endpoint requires that exact field on the next request.
    """
    payload: dict[str, Any] = {
        "id": call.id,
        "type": "function",
        "function": {
            "name": call.function.name,
            "arguments": call.function.arguments,
        },
    }

    # Newer OpenAI SDK versions preserve provider extensions in model_dump().
    if hasattr(call, "model_dump"):
        dumped = call.model_dump(mode="json", exclude_none=True)
        extra_content = dumped.get("extra_content")
        if extra_content is not None:
            payload["extra_content"] = extra_content

    # Keep compatibility with SDK versions exposing extensions as attributes
    # or in Pydantic's model_extra mapping.
    if "extra_content" not in payload:
        extra_content = getattr(call, "extra_content", None)
        if extra_content is None:
            model_extra = getattr(call, "model_extra", None) or {}
            extra_content = model_extra.get("extra_content")
        if extra_content is not None:
            payload["extra_content"] = extra_content

    return payload


class GeminiChatAgent:
    """Gemini adapter using Google's OpenAI-compatible Chat Completions API."""

    def __init__(self, tools: ToolService, sessions: SessionStore) -> None:
        from openai import OpenAI

        self.client = OpenAI(
            api_key=settings.gemini_api_key,
            base_url=settings.gemini_base_url,
        )
        self.tools = tools
        self.sessions = sessions

    def chat(self, question: str, session_id: str) -> ChatResponse:
        state = self.sessions.get(session_id)
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": SYSTEM_INSTRUCTIONS + "\n\n" + state.context_prompt(),
            },
            *list(state.messages[-8:]),
            {"role": "user", "content": question},
        ]
        results: list[ToolResult] = []
        traces = []
        tool_errors: list[str] = []
        runtime_tools = _to_gemini_tools(get_runtime_tools())
        repair_requested = False

        for _ in range(3):
            response = self.client.chat.completions.create(
                model=settings.gemini_model,
                messages=messages,
                tools=runtime_tools,
                tool_choice="auto",
            )
            message = response.choices[0].message
            calls = list(message.tool_calls or [])

            if not calls:
                answer = message.content
                if answer_needs_repair(answer, results[-1] if results else None) and results and not repair_requested:
                    repair_requested = True
                    messages.append(
                        {
                            "role": "assistant",
                            "content": answer or "",
                        }
                    )
                    messages.append(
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
                    answer = (
                        "Chưa thể tạo truy vấn hợp lệ. Chi tiết kiểm tra: "
                        + tool_errors[-1]
                    )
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
                    mode="gemini",
                    result=results[-1] if results else None,
                    traces=traces,
                )

            messages.append(
                {
                    "role": "assistant",
                    "content": message.content,
                    "tool_calls": [
                        _serialize_gemini_tool_call(call) for call in calls
                    ],
                }
            )

            for call in calls:
                try:
                    arguments = json.loads(call.function.arguments or "{}")
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"Gemini returned invalid arguments for {call.function.name}"
                    ) from exc
                try:
                    OnlinePolicy.validate_tool_choice(question, call.function.name)
                    arguments = OnlinePolicy.merge_follow_up(
                        question, call.function.name, arguments, state
                    )
                    if call.function.name == "execute_query_plan":
                        arguments["question"] = question
                    result = execute_tool(self.tools, call.function.name, arguments)
                except Exception as exc:
                    error_message = str(exc).replace("\n", " ")[:600]
                    tool_errors.append(error_message)
                    messages.append(
                        {
                            "role": "tool",
                            "name": call.function.name,
                            "tool_call_id": call.id,
                            "content": json.dumps(
                                {
                                    "error": error_message,
                                    "retryable": True,
                                    "instruction": (
                                        "Sửa dataset/field/filter theo schema tool rồi gọi lại. "
                                        "Không được tự tạo số."
                                    ),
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
                state.record(call.function.name, recorded_arguments, result)
                if self.tools.last_trace:
                    traces.append(self.tools.last_trace)
                messages.append(
                    {
                        "role": "tool",
                        "name": call.function.name,
                        "tool_call_id": call.id,
                        "content": json.dumps(
                            result.model_dump(mode="json"), ensure_ascii=False
                        ),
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
            mode="gemini",
            result=results[-1] if results else None,
            traces=traces,
        )
