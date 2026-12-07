from __future__ import annotations

import unittest
from pathlib import Path


class WebSourceTests(unittest.TestCase):
    def test_chart_and_table_receive_unique_message_keys(self) -> None:
        source = (Path(__file__).parents[1] / "web" / "app.py").read_text(encoding="utf-8")
        self.assertIn('key=f"{render_key}-chart"', source)
        self.assertIn('key=f"{render_key}-table"', source)
        self.assertIn('message_id = uuid.uuid4().hex', source)

    def test_sidebar_uses_persistent_conversation_endpoints(self) -> None:
        source = (Path(__file__).parents[1] / "web" / "app.py").read_text(encoding="utf-8")
        self.assertIn("Lịch sử hội thoại", source)
        self.assertIn('/api/conversations', source)
        self.assertIn('/api/auth/login', source)
        self.assertNotIn('/api/auth/register', source)
        self.assertIn('headers={"Authorization": f"Bearer {token}"}', source)
        self.assertNotIn('"user_id":', source)
        self.assertNotIn('CHAT_USER_ID', source)
        self.assertNotIn('st.subheader("Câu hỏi demo")', source)

    def test_account_footer_and_admin_console_are_present(self) -> None:
        source = (Path(__file__).parents[1] / "web" / "app.py").read_text(encoding="utf-8")
        self.assertIn('st.container(key="sidebar_header")', source)
        self.assertIn('st.container(key="sidebar_history")', source)
        self.assertIn('st.container(key="sidebar_footer")', source)
        self.assertIn('st.container(key="top_navigation")', source)
        self.assertIn('position: fixed', source)
        self.assertIn('z-index: 1000002', source)
        self.assertIn('div[data-baseweb="modal"]:has([data-testid="stDialog"])', source)
        self.assertIn('align-items: center !important', source)
        self.assertIn('.st-key-sidebar_history', source)
        self.assertIn('grid-template-rows: auto minmax(0, 1fr) auto', source)
        self.assertIn(':has(.st-key-sidebar_header)', source)
        self.assertIn('overflow-y: auto', source)
        self.assertIn('overscroll-behavior: contain', source)
        self.assertIn('[data-testid="stSidebarHeader"]', source)
        self.assertNotIn('class="dh-account-id"', source)
        self.assertIn('return "Tài khoản của tôi"', source)
        self.assertIn('@st.dialog("Xóa đoạn chat?")', source)
        self.assertIn('confirm_conversation_deletion(session_id, title)', source)
        self.assertIn('[class*="st-key-conversation_row_"]:hover', source)
        self.assertIn('opacity: 0', source)
        self.assertNotIn('st.session_state.pending_delete', source)
        self.assertNotIn('st.expander("Trạng thái hệ thống")', source)
        self.assertIn('/api/admin/overview', source)
        self.assertIn('/api/admin/activity', source)
        self.assertIn('/api/admin/users', source)
        self.assertIn('/api/admin/audit-log', source)

    def test_password_ui_uses_one_reveal_control_and_current_password_copy(self) -> None:
        source = (Path(__file__).parents[1] / "web" / "app.py").read_text(encoding="utf-8")
        self.assertIn('input[type="password"]::-ms-reveal', source)
        self.assertIn('input[type="password"]::-ms-clear', source)
        self.assertIn('"Mật khẩu cũ", type="password"', source)
        self.assertNotIn("<h1>Đổi mật khẩu tạm</h1>", source)

    def test_internal_result_notes_are_not_shown(self) -> None:
        source = (Path(__file__).parents[1] / "web" / "app.py").read_text(encoding="utf-8")
        tools_source = (Path(__file__).parents[1] / "app" / "tools.py").read_text(
            encoding="utf-8"
        )
        policy_note = "SQL được biên dịch từ query plan"
        rag_note = "Kết quả được truy xuất từ tài liệu đã index"
        self.assertNotIn('result.get("note")', source)
        self.assertNotIn("st.info(note)", source)
        self.assertNotIn(f"{policy_note} đã whitelist", tools_source)
        self.assertNotIn(rag_note, tools_source)

    def test_admin_can_inspect_user_chat_in_read_only_mode(self) -> None:
        source = (Path(__file__).parents[1] / "web" / "app.py").read_text(encoding="utf-8")
        main_source = (Path(__file__).parents[1] / "app" / "main.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('key="admin_chat_owner_selector"', source)
        self.assertIn('f"/api/admin/users/{owner_user_id}/conversations"', source)
        self.assertIn('disabled=read_only_chat', source)
        self.assertIn('if prompt and not read_only_chat:', source)
        self.assertNotIn('[data-testid="stSidebarContent"] > div,', source)
        self.assertIn('[data-testid="stSidebarUserContent"]', source)
        self.assertIn(
            '@app.get("/api/admin/users/{user_id}/conversations")', main_source
        )
        self.assertIn(
            '@app.get("/api/admin/users/{user_id}/conversations/{session_id}")',
            main_source,
        )
        self.assertNotIn(
            '@app.post("/api/admin/users/{user_id}/conversations', main_source
        )

    def test_schema_mapper_requires_retest_after_dropdown_change(self) -> None:
        source = (Path(__file__).parents[1] / "web" / "app.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("tested_mapping != current_mapping", source)
        self.assertIn("Hãy bấm Kiểm tra lại trước khi Xác nhận", source)
        self.assertIn("format_func=format_table", source)

    def test_admin_section_persists_across_widget_reruns(self) -> None:
        source = (Path(__file__).parents[1] / "web" / "app.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('st.session_state.get("admin_section")', source)
        self.assertIn('key="admin_section"', source)
        self.assertIn('st.segmented_control(', source)
        self.assertIn('if admin_section == "Quản lý người dùng":', source)
        self.assertIn('if admin_section == "Data Model":', source)
        self.assertNotIn("st.tabs(", source)

    def test_schema_apply_notice_explains_old_conversation_refresh(self) -> None:
        source = (Path(__file__).parents[1] / "web" / "app.py").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "Các hội thoại cũ sẽ dùng metadata mới từ câu hỏi tiếp theo",
            source,
        )
        self.assertIn(
            "lịch sử cũ vẫn được giữ lại nhưng không còn làm ngữ cảnh cho AI",
            source,
        )

    def test_main_page_clears_the_fixed_streamlit_header(self) -> None:
        source = (Path(__file__).parents[1] / "web" / "app.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("--dh-main-header-clearance: 4.5rem", source)
        self.assertIn("padding-top: var(--dh-main-header-clearance)", source)
        self.assertIn("--dh-main-header-clearance: 4.25rem", source)


if __name__ == "__main__":
    unittest.main()
