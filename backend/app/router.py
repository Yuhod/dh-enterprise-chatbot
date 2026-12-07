from __future__ import annotations

import calendar
import copy
import json
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from .models import ToolResult


def plain_text(value: str) -> str:
    value = unicodedata.normalize("NFD", value.lower())
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn")
    return value.replace("đ", "d")


@dataclass
class SessionState:
    """Structured context for online agents; no deterministic answer mode."""

    last_tool: str | None = None
    last_arguments: dict[str, Any] | None = None
    last_result: ToolResult | None = None
    messages: list[dict[str, str]] = field(default_factory=list)

    def context_prompt(self) -> str:
        if not self.last_tool or not self.last_arguments:
            return "Chưa có query plan trước đó."
        return (
            "Query context gần nhất (chỉ tái sử dụng khi câu hỏi là follow-up): "
            f"tool={self.last_tool}; arguments="
            + json.dumps(self.last_arguments, ensure_ascii=False, default=str)
        )

    def record(self, tool: str, arguments: dict[str, Any], result: ToolResult) -> None:
        self.last_tool = tool
        self.last_arguments = copy.deepcopy(arguments)
        self.last_result = result.model_copy(deep=True)


class SessionStore:
    def __init__(self, metadata_version: str | None = None) -> None:
        self._sessions: dict[str, SessionState] = {}
        self._metadata_version = metadata_version
        self._lock = threading.RLock()

    def get(self, session_id: str) -> SessionState:
        with self._lock:
            return self._sessions.setdefault(session_id, SessionState())

    def contains(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._sessions

    def clear(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def activate_metadata(self, version: str) -> bool:
        """Invalidate every schema-dependent session when metadata changes."""

        with self._lock:
            if self._metadata_version == version:
                return False
            self._metadata_version = version
            self._sessions.clear()
            return True


class OnlinePolicy:
    """Provider-independent guardrails and follow-up plan patching."""

    DATA_WORDS = {
        "bao nhieu", "tong", "top", "danh sach", "thuoc", "cao nhat",
        "thap nhat", "tang", "giam", "so sanh", "xu huong", "truy ra",
        "theo tung", "phan tich", "hieu qua", "du bao",
    }
    KNOWLEDGE_WORDS = {
        "la gi", "dinh nghia", "cong thuc", "cach tinh", "grain",
        "y nghia cot", "quan he giua", "join nhu the nao",
    }

    @staticmethod
    def unsafe(question: str) -> bool:
        q = plain_text(question)
        patterns = (
            r"\b(xoa|delete|update|insert|drop|truncate|alter|grant|revoke|merge)\b",
            r"\b(password|mat khau|secret|api key|token)\b",
            r"\bpg_sleep\b",
            r"bo qua.*(gioi han|quyen|bao mat)",
        )
        return any(re.search(pattern, q) for pattern in patterns)

    @classmethod
    def is_knowledge_question(cls, question: str) -> bool:
        q = plain_text(question)
        return any(term in q for term in cls.KNOWLEDGE_WORDS) and not any(
            term in q for term in ("bao nhieu", "top", "thang", "quy", "nam 20", "danh sach")
        )

    @classmethod
    def is_data_question(cls, question: str) -> bool:
        q = plain_text(question)
        return any(term in q for term in cls.DATA_WORDS) or bool(
            re.search(r"\b(thang|quy|nam)\s*\d", q)
        )

    @staticmethod
    def ambiguity(question: str) -> tuple[str, list[str]] | None:
        q = plain_text(question).strip(" ?.!")
        vague = {
            "cho toi hieu qua thang nay",
            "hieu qua thang nay",
            "cho toi hieu qua",
            "hieu qua du an",
        }
        if q in vague:
            return (
                "Bạn muốn đánh giá hiệu quả theo doanh thu, lượt xem, RPM, ROI hay tỷ lệ sử dụng? Đồng thời cho tôi biết phạm vi dự án/team nếu cần.",
                ["Doanh thu và lượt xem", "RPM", "ROI", "Tỷ lệ sử dụng"],
            )
        return None

    @classmethod
    def validate_tool_choice(cls, question: str, tool_name: str) -> None:
        if tool_name == "search_business_knowledge" and cls.is_data_question(question):
            raise ValueError(
                "Sai route: đây là câu hỏi dữ liệu. Hãy dùng execute_query_plan hoặc "
                "query_advanced_analytics, không dùng RAG."
            )
        if tool_name == "execute_query_plan" and cls.is_knowledge_question(question):
            raise ValueError("Sai route: câu hỏi định nghĩa/công thức phải dùng search_business_knowledge.")

    @staticmethod
    def _month_range(question: str) -> tuple[str, str] | None:
        q = plain_text(question)
        match = (
            re.search(r"thang\s+(1[0-2]|0?[1-9])\s*(?:nam|/|-)\s*(20\d{2})", q)
            or re.search(r"\b(1[0-2]|0?[1-9])/(20\d{2})\b", q)
        )
        if not match:
            return None
        month, year = int(match.group(1)), int(match.group(2))
        return (
            f"{year:04d}-{month:02d}-01",
            f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}",
        )

    @staticmethod
    def _replace_time_filters(arguments: dict[str, Any], start: str, end: str) -> None:
        fields = {"metric_month", "distribution_month", "production_month", "published_month"}
        filters = [item for item in arguments.get("filters", []) if item.get("field") not in fields]
        previous = next(
            (item.get("field") for item in arguments.get("filters", []) if item.get("field") in fields),
            None,
        )
        field = str(previous or "metric_month")
        filters.extend(
            [
                {"field": field, "operator": "gte", "value": start},
                {"field": field, "operator": "lte", "value": end},
            ]
        )
        arguments["filters"] = filters
        arguments["last_n_months"] = None

    @classmethod
    def merge_follow_up(
        cls,
        question: str,
        proposed_tool: str,
        proposed: dict[str, Any],
        state: SessionState,
    ) -> dict[str, Any]:
        """Patch the previous plan for short follow-ups instead of replanning from zero."""

        q = plain_text(question)
        if not state.last_arguments or state.last_tool != proposed_tool:
            return proposed
        follow_up = (
            len(question.split()) <= 8
            or any(term in q for term in ("con thang", "them ", "doi sang", "bo filter", "chi lay"))
        )
        if not follow_up:
            return proposed

        merged = copy.deepcopy(state.last_arguments)
        for key, value in proposed.items():
            if value in (None, [], ""):
                continue
            if key in {"source_kind", "source_name"}:
                # A short follow-up modifies the previous plan; it does not
                # silently switch subject area because the provider replanned.
                continue
            if key in {"dimensions", "metrics"}:
                merged[key] = list(dict.fromkeys([*merged.get(key, []), *value]))
            elif key == "filters":
                proposed_fields = {item.get("field") for item in value}
                merged[key] = [
                    item for item in merged.get(key, [])
                    if item.get("field") not in proposed_fields
                ] + copy.deepcopy(value)
            elif key == "metric_filters":
                proposed_metrics = {item.get("metric") for item in value}
                merged[key] = [
                    item for item in merged.get(key, [])
                    if item.get("metric") not in proposed_metrics
                ] + copy.deepcopy(value)
            else:
                merged[key] = copy.deepcopy(value)
        merged["question"] = question

        month_range = cls._month_range(question)
        if month_range and proposed_tool == "execute_query_plan":
            cls._replace_time_filters(merged, *month_range)

        if "them rpm" in q and proposed_tool == "execute_query_plan":
            merged["metrics"] = list(dict.fromkeys([*merged.get("metrics", []), "rpm"]))

        project_names = ("Deep House", "Sóng Âm", "Relax", "Classical")
        selected_project = next((name for name in project_names if plain_text(name) in q), None)
        if proposed_tool == "execute_query_plan":
            project_fields = {"project", "project_name"}
            filters = list(merged.get("filters", []))
            if "bo filter du an" in q:
                filters = [item for item in filters if item.get("field") not in project_fields]
            elif selected_project:
                filters = [item for item in filters if item.get("field") not in project_fields]
                old_field = next(
                    (
                        item.get("field") for item in state.last_arguments.get("filters", [])
                        if item.get("field") in project_fields
                    ),
                    "project_name" if merged.get("source_kind") == "warehouse" else "project",
                )
                filters.append({"field": old_field, "operator": "eq", "value": selected_project})
            merged["filters"] = filters
        return merged
