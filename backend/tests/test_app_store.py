from __future__ import annotations

import inspect
import unittest

from app.app_store import (
    ApplicationStore,
    ConversationAccessError,
    _conversation_title,
)


class StubCursor:
    def __init__(self, row: dict | None) -> None:
        self.row = row
        self.query = ""
        self.parameters: tuple | None = None

    def execute(self, query: str, parameters: tuple) -> None:
        self.query = query
        self.parameters = parameters

    def fetchone(self) -> dict | None:
        return self.row


class ConversationOwnershipTests(unittest.TestCase):
    def test_owner_can_access_conversation(self) -> None:
        cursor = StubCursor(
            {
                "id": "conversation-1",
                "user_id": "user-a",
                "title": "My conversation",
                "created_at": None,
                "updated_at": None,
            }
        )
        row = ApplicationStore._assert_conversation_owner(
            cursor, "conversation-1", "user-a", for_update=True
        )
        self.assertEqual(row["title"], "My conversation")
        self.assertIn("FOR UPDATE", cursor.query)
        self.assertEqual(cursor.parameters, ("conversation-1",))

    def test_other_user_is_rejected(self) -> None:
        cursor = StubCursor(
            {
                "id": "conversation-1",
                "user_id": "user-a",
                "title": "Private",
                "created_at": None,
                "updated_at": None,
            }
        )
        with self.assertRaises(ConversationAccessError):
            ApplicationStore._assert_conversation_owner(
                cursor, "conversation-1", "user-b"
            )

    def test_missing_conversation_returns_none(self) -> None:
        cursor = StubCursor(None)
        self.assertIsNone(
            ApplicationStore._assert_conversation_owner(
                cursor, "missing", "user-a"
            )
        )

    def test_titles_are_normalized_and_bounded(self) -> None:
        self.assertEqual(_conversation_title("  doanh   thu tháng này  "), "doanh thu tháng này")
        self.assertEqual(len(_conversation_title("x" * 200)), 64)
        self.assertTrue(_conversation_title("x" * 200).endswith("…"))

    def test_admin_audit_log_excludes_actions_on_the_admin_account(self) -> None:
        source = inspect.getsource(ApplicationStore.admin_audit_log)
        self.assertIn(
            "l.target_user_id IS DISTINCT FROM l.actor_user_id",
            source,
        )

    def test_chat_exchange_persists_metadata_version_in_assistant_payload(self) -> None:
        source = inspect.getsource(ApplicationStore.append_exchange)
        self.assertIn('"metadata_version": metadata_version', source)


if __name__ == "__main__":
    unittest.main()
