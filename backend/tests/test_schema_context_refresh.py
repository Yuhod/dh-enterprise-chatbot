from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.engine import ChatEngine
from app.metadata_runtime import metadata_version
from app.models import ChatResponse, QueryPlan, ToolResult
from app.router import SessionStore


def _write_versioned_metadata(root: Path, semantic_marker: str = "one") -> None:
    files = {
        "knowledge/schema_manifest.json": "{}",
        "knowledge/relationships.md": "# Relationships",
        "semantic/semantic_model.json": semantic_marker,
        "semantic/warehouse_model.json": "{}",
        "rag/index/chunks.json": "{}",
    }
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _result(source_name: str) -> dict[str, object]:
    plan = QueryPlan(
        source_kind="warehouse",
        source_name=source_name,
        dimensions=["item_name"],
        metrics=[],
    )
    return ToolResult(
        tool="execute_query_plan",
        title="Result",
        source=f"warehouse:{source_name}",
        query_plan=plan,
    ).model_dump(mode="json")


class MetadataVersionTests(unittest.TestCase):
    def test_version_is_stable_for_same_content_and_changes_with_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write_versioned_metadata(root, semantic_marker="one")
            first = metadata_version(root)
            self.assertEqual(metadata_version(root), first)

            path = root / "semantic/semantic_model.json"
            previous = path.stat()
            path.write_text("two", encoding="utf-8")
            os.utime(
                path,
                ns=(previous.st_atime_ns, max(previous.st_mtime_ns + 1, path.stat().st_mtime_ns)),
            )

            self.assertNotEqual(metadata_version(root), first)


class SchemaBoundSessionTests(unittest.TestCase):
    def test_metadata_version_is_internal_but_still_available_to_persist(self) -> None:
        response = ChatResponse(
            session_id="conversation",
            answer="ok",
            mode="gemini",
            metadata_version="v2",
        )

        self.assertEqual(response.metadata_version, "v2")
        self.assertNotIn("metadata_version", response.model_dump(mode="json"))

    def test_activating_new_metadata_clears_every_existing_session(self) -> None:
        sessions = SessionStore(metadata_version="v1")
        sessions.get("old-chat").messages.append({"role": "user", "content": "old"})
        sessions.get("another-chat").last_tool = "execute_query_plan"

        self.assertTrue(sessions.activate_metadata("v2"))
        self.assertFalse(sessions.contains("old-chat"))
        self.assertFalse(sessions.contains("another-chat"))

        fresh = sessions.get("old-chat")
        self.assertEqual(fresh.messages, [])
        self.assertIsNone(fresh.last_tool)
        self.assertFalse(sessions.activate_metadata("v2"))
        self.assertIs(sessions.get("old-chat"), fresh)

    def test_restore_ignores_old_schema_but_keeps_current_schema_suffix(self) -> None:
        engine = ChatEngine.__new__(ChatEngine)
        engine.sessions = SessionStore(metadata_version="v2")
        history = [
            {"role": "user", "content": "old question"},
            {
                "role": "assistant",
                "content": "old answer",
                "metadata_version": "v1",
                "result": _result("Old_Dataset"),
            },
            {"role": "user", "content": "current question"},
            {
                "role": "assistant",
                "content": "current answer",
                "metadata_version": "v2",
                "result": _result("New_Dataset"),
            },
        ]

        with patch("app.engine.metadata_version", return_value="v2"):
            engine.restore("old-chat", history)

        state = engine.sessions.get("old-chat")
        self.assertEqual(
            state.messages,
            [
                {"role": "user", "content": "current question"},
                {"role": "assistant", "content": "current answer"},
            ],
        )
        self.assertEqual(state.last_arguments["source_name"], "New_Dataset")
        # Preserve compatibility with the final package: restore stores the
        # assistant content alongside the persisted query plan.
        self.assertEqual(state.last_arguments["question"], "current answer")

    def test_legacy_history_without_version_cannot_seed_current_context(self) -> None:
        engine = ChatEngine.__new__(ChatEngine)
        engine.sessions = SessionStore(metadata_version="v2")
        history = [
            {"role": "user", "content": "legacy question"},
            {
                "role": "assistant",
                "content": "legacy answer",
                "result": _result("Old_Dataset"),
            },
        ]

        with patch("app.engine.metadata_version", return_value="v2"):
            engine.restore("legacy-chat", history)

        state = engine.sessions.get("legacy-chat")
        self.assertEqual(state.messages, [])
        self.assertIsNone(state.last_arguments)
        self.assertIsNone(state.last_result)

    def test_restore_drops_orphan_messages_after_a_stale_exchange(self) -> None:
        engine = ChatEngine.__new__(ChatEngine)
        engine.sessions = SessionStore(metadata_version="v2")
        history = [
            {"role": "user", "content": "old question"},
            {
                "role": "assistant",
                "content": "old answer",
                "metadata_version": "v1",
            },
            {"role": "user", "content": "interrupted question"},
            {
                "role": "assistant",
                "content": "orphan assistant",
                "metadata_version": "v2",
            },
            {"role": "assistant", "content": "second orphan", "metadata_version": "v2"},
            {"role": "user", "content": "unfinished question"},
        ]

        with patch("app.engine.metadata_version", return_value="v2"):
            engine.restore("interrupted-chat", history)

        state = engine.sessions.get("interrupted-chat")
        self.assertEqual(
            state.messages,
            [
                {"role": "user", "content": "interrupted question"},
                {"role": "assistant", "content": "orphan assistant"},
            ],
        )


if __name__ == "__main__":
    unittest.main()
