from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.gemini_agent import (
    GEMINI_TOOLS,
    GeminiChatAgent,
    _gemini_json_schema,
    _serialize_gemini_tool_call,
)
from app.models import ChatResponse, ToolResult
from app.router import SessionStore


class GeminiAdapterTests(unittest.TestCase):
    def test_tools_use_chat_completions_shape(self) -> None:
        self.assertEqual(len(GEMINI_TOOLS), 4)
        for tool in GEMINI_TOOLS:
            self.assertEqual(tool["type"], "function")
            self.assertIn("name", tool["function"])
            self.assertIn("parameters", tool["function"])
            self.assertNotIn("strict", tool["function"])

    def test_nullable_union_is_converted(self) -> None:
        schema = _gemini_json_schema(
            {
                "type": "object",
                "properties": {"name": {"type": ["string", "null"]}},
                "additionalProperties": False,
            }
        )
        self.assertNotIn("additionalProperties", schema)
        self.assertEqual(schema["properties"]["name"]["type"], "string")
        self.assertTrue(schema["properties"]["name"]["nullable"])

    def test_response_accepts_gemini_mode(self) -> None:
        response = ChatResponse(session_id="test", answer="ok", mode="gemini")
        self.assertEqual(response.mode, "gemini")

    def test_gemini_3_thought_signature_is_preserved(self) -> None:
        class SignedCall:
            id = "call-signed"
            function = SimpleNamespace(
                name="search_business_knowledge",
                arguments='{"query":"ROI"}',
            )

            def model_dump(self, **kwargs):
                return {
                    "id": self.id,
                    "type": "function",
                    "function": {
                        "name": self.function.name,
                        "arguments": self.function.arguments,
                    },
                    "extra_content": {
                        "google": {"thought_signature": "signed-token"}
                    },
                }

        payload = _serialize_gemini_tool_call(SignedCall())

        self.assertEqual(
            payload["extra_content"]["google"]["thought_signature"],
            "signed-token",
        )

    def test_function_call_result_is_returned_to_gemini(self) -> None:
        call = SimpleNamespace(
            id="call-1",
            function=SimpleNamespace(
                name="get_top_resources",
                arguments=(
                    '{"limit":3,"project_name":null,"metric":"revenue",'
                    '"start_date":null,"end_date":null}'
                ),
            ),
        )
        first_message = SimpleNamespace(content=None, tool_calls=[call])
        final_message = SimpleNamespace(content="Đã lấy top 3 tài nguyên.", tool_calls=None)

        class FakeCompletions:
            def __init__(self) -> None:
                self.requests = []

            def create(self, **kwargs):
                self.requests.append(kwargs)
                message = first_message if len(self.requests) == 1 else final_message
                return SimpleNamespace(choices=[SimpleNamespace(message=message)])

        class FakeTools:
            last_trace = None

            def get_top_resources(self, **kwargs):
                self.arguments = kwargs
                return ToolResult(
                    tool="get_top_resources",
                    title="Top 3",
                    source="mart.mart_resource_channel",
                    rows=[{"resource_name": "Sky 40"}],
                )

        completions = FakeCompletions()
        fake_tools = FakeTools()
        agent = GeminiChatAgent.__new__(GeminiChatAgent)
        agent.client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        agent.tools = fake_tools
        agent.sessions = SessionStore()

        response = agent.chat("Top 3 tài nguyên theo doanh thu", "gemini-test")

        self.assertEqual(response.mode, "gemini")
        self.assertEqual(response.result.rows[0]["resource_name"], "Sky 40")
        self.assertEqual(fake_tools.arguments["limit"], 3)
        second_messages = completions.requests[1]["messages"]
        self.assertTrue(any(item["role"] == "tool" for item in second_messages))
        tool_message = next(
            item for item in second_messages if item["role"] == "tool"
        )
        self.assertEqual(tool_message["name"], "get_top_resources")

    def test_tool_validation_error_is_returned_to_model_instead_of_http_500(self) -> None:
        call = SimpleNamespace(
            id="call-error",
            function=SimpleNamespace(
                name="get_top_resources",
                arguments=(
                    '{"limit":3,"project_name":null,"metric":"revenue",'
                    '"start_date":null,"end_date":null}'
                ),
            ),
        )
        messages = [
            SimpleNamespace(content=None, tool_calls=[call]),
            SimpleNamespace(content="Tôi đã điều chỉnh lại query plan.", tool_calls=None),
        ]

        class FakeCompletions:
            def __init__(self):
                self.index = 0

            def create(self, **kwargs):
                message = messages[self.index]
                self.index += 1
                return SimpleNamespace(choices=[SimpleNamespace(message=message)])

        class FailingTools:
            last_trace = None

            def get_top_resources(self, **kwargs):
                raise ValueError("Metric không hợp lệ")

        agent = GeminiChatAgent.__new__(GeminiChatAgent)
        agent.client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
        agent.tools = FailingTools()
        agent.sessions = SessionStore()
        response = agent.chat("Top tài nguyên", "tool-error")
        self.assertEqual(response.answer, "Tôi đã điều chỉnh lại query plan.")
        self.assertIsNone(response.result)


if __name__ == "__main__":
    unittest.main()
