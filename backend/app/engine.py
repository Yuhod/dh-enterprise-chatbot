from __future__ import annotations

from .config import settings
from .metadata_runtime import metadata_version
from .models import ChatResponse, ToolResult
from .gemini_agent import GeminiChatAgent
from .openai_agent import OpenAIChatAgent
from .router import OnlinePolicy, SessionStore
from .tools import ToolService


class ChatEngine:
    def __init__(self) -> None:
        self.sessions = SessionStore()
        self.direct_tools = ToolService()
        if settings.active_tool_transport == "mcp":
            from .mcp_client import MCPToolGateway

            self.tools = MCPToolGateway(
                settings.mcp_server_url,
                timeout_seconds=settings.mcp_call_timeout_seconds,
                db=self.direct_tools.db,
            )
        else:
            self.tools = self.direct_tools
        provider = settings.active_provider
        self.agent = None
        if provider == "gemini":
            self.agent = GeminiChatAgent(self.tools, self.sessions)
        elif provider == "openai":
            self.agent = OpenAIChatAgent(self.tools, self.sessions)
        if self.agent is None:
            raise ValueError("Cần cấu hình Gemini hoặc OpenAI API key.")
        self._mode = provider

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def tool_transport(self) -> str:
        return settings.active_tool_transport

    def list_connected_tools(self) -> list[dict[str, object]]:
        if self.tool_transport == "mcp":
            return self.tools.list_tools()
        from .openai_agent import get_runtime_tools

        return [
            {
                "name": item["name"],
                "description": item["description"],
                "input_schema": item["parameters"],
            }
            for item in get_runtime_tools()
        ]

    def refresh_metadata_context(self) -> bool:
        """Activate the latest metadata and expire all schema-bound chat state."""

        self.direct_tools.reload_metadata(force=True)
        return self.sessions.activate_metadata(metadata_version())

    def _activate_current_metadata(self) -> str:
        version = metadata_version()
        self.sessions.activate_metadata(version)
        return version

    def chat(self, question: str, session_id: str) -> ChatResponse:
        active_metadata_version = self._activate_current_metadata()
        if OnlinePolicy.unsafe(question):
            return ChatResponse(
                session_id=session_id,
                answer=(
                    "Yêu cầu bị từ chối. Hệ thống chỉ cho phép SELECT read-only qua "
                    "MCP/query plan đã kiểm soát; không ghi/xóa dữ liệu hoặc đọc secret."
                ),
                mode=self._mode,
                metadata_version=active_metadata_version,
                tool_transport=self.tool_transport,
            )
        ambiguity = OnlinePolicy.ambiguity(question)
        if ambiguity:
            answer, suggestions = ambiguity
            return ChatResponse(
                session_id=session_id,
                answer=answer,
                mode=self._mode,
                metadata_version=active_metadata_version,
                tool_transport=self.tool_transport,
                clarification_required=True,
                suggestions=suggestions,
            )
        response = self.agent.chat(question, session_id)
        response.metadata_version = active_metadata_version
        response.tool_transport = self.tool_transport
        return response

    def reset(self, session_id: str) -> None:
        self.sessions.clear(session_id)

    def restore(self, session_id: str, messages: list[dict[str, object]]) -> None:
        """Hydrate model context after a process restart or history selection."""
        active_metadata_version = self._activate_current_metadata()
        if self.sessions.contains(session_id):
            return

        state = self.sessions.get(session_id)
        model_messages: list[dict[str, str]] = []
        current_messages = self._messages_for_metadata(messages, active_metadata_version)
        for message in current_messages:
            role = str(message.get("role") or "")
            content = str(message.get("content") or "")
            if role not in {"user", "assistant"} or not content:
                continue
            model_messages.append({"role": role, "content": content})

            if role == "assistant" and message.get("result"):
                try:
                    result = ToolResult.model_validate(message["result"])
                except (TypeError, ValueError):
                    continue
                state.last_result = result
                state.last_tool = result.tool
                if result.query_plan:
                    state.last_arguments = {
                        "question": content,
                        **result.query_plan.model_dump(mode="json"),
                    }

        state.messages = model_messages[-10:]

    @staticmethod
    def _messages_for_metadata(
        messages: list[dict[str, object]], active_metadata_version: str
    ) -> list[dict[str, object]]:
        """Keep complete, contiguous exchanges created with current metadata.

        Legacy assistant messages have no version and are intentionally stale.
        They remain in persistent/UI history, but cannot seed a new query plan.
        A user message is restored only with its matching current-version
        assistant message, so interrupted writes cannot leak an orphan prompt
        into the model context.
        """

        current_exchanges: list[dict[str, object]] = []
        pending_user: dict[str, object] | None = None
        for message in messages:
            role = str(message.get("role") or "")
            content = str(message.get("content") or "")
            if role == "user" and content:
                pending_user = message
                continue
            if role != "assistant" or not content:
                continue
            if message.get("metadata_version") != active_metadata_version:
                current_exchanges = []
                pending_user = None
                continue
            if pending_user is None:
                continue
            current_exchanges.extend((pending_user, message))
            pending_user = None
        return current_exchanges
