from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html import escape
import json
import os
import uuid

import httpx
import pandas as pd
import plotly.express as px
import streamlit as st


API_URL = os.getenv("BACKEND_URL", "http://localhost:8000").rstrip("/")
BRAND_RED = "#DC1F2B"
BRAND_GREEN = "#007A4D"
VIETNAM_TZ = timezone(timedelta(hours=7))
STARTER_QUESTIONS = [
    "Top 5 tài nguyên theo doanh thu",
    "Xu hướng doanh thu Deep House 6 tháng gần nhất",
    "Team nào có tỷ lệ sử dụng thấp nhất tháng 8/2026?",
    "ROI được định nghĩa như thế nào?",
]


class AuthenticationExpiredError(RuntimeError):
    pass


st.set_page_config(
    page_title="DH Media Data Assistant",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)


st.markdown(
    """
    <style>
    :root {
        --dh-red: #DC1F2B;
        --dh-red-dark: #B81722;
        --dh-green: #007A4D;
        --dh-green-dark: #005F3C;
        --dh-ink: #161A18;
        --dh-muted: #66716B;
        --dh-line: #DCE6E0;
        --dh-soft-green: #EDF7F1;
        --dh-soft-red: #FFF1F2;
        --dh-canvas: #FBFDFC;
        --dh-main-header-clearance: 4.5rem;
    }

    html, body, [class*="css"] {
        font-family: Inter, "Segoe UI", Arial, sans-serif;
    }

    .stApp {
        background: var(--dh-canvas);
        color: var(--dh-ink);
    }

    [data-testid="stHeader"] {
        background: rgba(251, 253, 252, .88);
        backdrop-filter: blur(10px);
    }

    [data-testid="stSidebar"] {
        background: #F3F8F5;
        border-right: 1px solid var(--dh-line);
        overflow: hidden;
    }

    [data-testid="stSidebarContent"] {
        overflow: hidden;
    }

    [data-testid="stSidebarHeader"] {
        height: auto;
        padding: 0;
        position: absolute;
        right: .75rem;
        top: 1.25rem;
        width: auto;
        z-index: 20;
    }

    [data-testid="stSidebarCollapseButton"] {
        position: static;
    }

    [data-testid="stSidebarUserContent"] {
        box-sizing: border-box;
        height: 100dvh;
        max-height: 100dvh;
        overflow: hidden;
        padding: 1.15rem 1rem .75rem;
    }

    [data-testid="stSidebarUserContent"] > div:first-child {
        height: 100%;
        min-height: 0;
        overflow: hidden;
    }

    [data-testid="stSidebarUserContent"] [data-testid="stVerticalBlock"]:has(.st-key-sidebar_header):has(.st-key-sidebar_history):has(.st-key-sidebar_footer) {
        display: grid;
        gap: 0;
        grid-template-rows: auto minmax(0, 1fr) auto;
        height: calc(100dvh - 1.9rem);
        max-height: calc(100dvh - 1.9rem);
        min-height: 0;
        overflow: hidden;
        width: 100%;
    }

    .st-key-sidebar_header {
        min-height: 0;
    }

    .st-key-sidebar_history {
        box-sizing: border-box;
        height: 100%;
        min-height: 0;
        overscroll-behavior: contain;
        overflow-x: hidden;
        overflow-y: auto;
        padding: .7rem .2rem .35rem 0;
        scrollbar-gutter: stable;
    }

    .st-key-sidebar_footer {
        background: #F3F8F5;
        border-top: 1px solid var(--dh-line);
        margin-top: .65rem;
        padding-top: .75rem;
    }

    .block-container {
        max-width: 1120px;
        /* Streamlit's fixed header overlays the page instead of taking up
           layout space. Keep the page kicker fully below that overlay. */
        padding-top: var(--dh-main-header-clearance);
        padding-bottom: 7rem;
    }

    .st-key-top_navigation {
        background: transparent;
        border: 0;
        left: 50%;
        margin: 0;
        padding: 0;
        position: fixed;
        top: .6rem;
        transform: translateX(-50%);
        width: min(300px, calc(100vw - 9rem));
        z-index: 1000002;
    }

    .st-key-top_navigation [data-testid="stHorizontalBlock"] {
        background: rgba(251, 253, 252, .96);
        border: 1px solid var(--dh-line);
        border-radius: 999px;
        box-shadow: 0 8px 24px rgba(22, 61, 42, .10);
        gap: .45rem;
        margin: 0 auto;
        max-width: 300px;
        padding: .2rem;
    }

    .st-key-top_navigation .stButton > button {
        border-radius: 999px;
        min-height: 2.3rem;
    }

    /* Keep Streamlit dialogs centered on a viewport-sized backdrop. */
    [data-testid="stDialog"] {
        background: rgba(11, 42, 27, .22) !important;
        box-sizing: border-box !important;
        height: 100vh !important;
        height: 100dvh !important;
        inset: 0 !important;
        margin: 0 !important;
        max-height: none !important;
        position: fixed !important;
        width: 100vw !important;
        z-index: 1000003 !important;
    }

    /* Base Web modal structure used by older Streamlit 1.x releases. */
    div[data-baseweb="modal"]:has([data-testid="stDialog"]) {
        align-items: center !important;
        justify-content: center !important;
    }

    div[data-baseweb="modal"][data-testid="stDialog"] > div:first-child {
        align-items: center !important;
        background: transparent !important;
        box-sizing: border-box !important;
        display: flex !important;
        justify-content: center !important;
        min-height: 100% !important;
        padding: 1rem !important;
        width: 100% !important;
    }

    div[data-baseweb="modal"][data-testid="stDialog"] > div:first-child > [role="dialog"] {
        margin: auto !important;
        max-height: calc(100dvh - 2rem) !important;
        overflow-y: auto !important;
    }

    /* React Aria modal structure used by newer Streamlit 1.x releases. */
    .react-aria-ModalOverlay[data-testid="stDialog"] {
        align-items: center !important;
        display: flex !important;
        justify-content: center !important;
        overflow: auto !important;
        padding: 1rem !important;
    }

    .react-aria-ModalOverlay[data-testid="stDialog"] > .react-aria-Modal {
        margin: auto !important;
        max-height: calc(100dvh - 2rem) !important;
        overflow-y: auto !important;
    }

    .dh-brand {
        border-left: 6px solid var(--dh-red);
        box-shadow: -10px 0 0 -6px var(--dh-green);
        margin: .1rem 0 1.15rem;
        padding: .1rem 3rem .1rem .8rem;
    }

    input[type="password"]::-ms-reveal,
    input[type="password"]::-ms-clear {
        display: none;
    }

    .dh-wordmark {
        color: var(--dh-ink);
        font-size: 1.18rem;
        font-weight: 850;
        letter-spacing: -.035em;
        line-height: 1.1;
    }

    .dh-wordmark span { color: var(--dh-green); }

    .dh-brand-subtitle {
        color: var(--dh-muted);
        font-size: .78rem;
        font-weight: 650;
        letter-spacing: .08em;
        margin-top: .28rem;
        text-transform: uppercase;
    }

    .dh-page-header {
        align-items: flex-start;
        border-bottom: 1px solid var(--dh-line);
        display: flex;
        justify-content: space-between;
        margin-bottom: 1.5rem;
        padding-bottom: 1.15rem;
    }

    .dh-page-kicker {
        color: var(--dh-red);
        font-size: .78rem;
        font-weight: 800;
        letter-spacing: .12em;
        margin-bottom: .35rem;
        text-transform: uppercase;
    }

    .dh-page-title {
        color: var(--dh-ink);
        font-size: clamp(1.75rem, 3vw, 2.35rem);
        font-weight: 780;
        letter-spacing: -.045em;
        line-height: 1.12;
        margin: 0;
    }

    .dh-page-caption {
        color: var(--dh-muted);
        font-size: .96rem;
        margin-top: .45rem;
    }

    .dh-readonly {
        background: var(--dh-soft-green);
        border: 1px solid #C7E3D3;
        border-radius: 999px;
        color: var(--dh-green-dark);
        font-size: .76rem;
        font-weight: 750;
        margin-top: .35rem;
        padding: .38rem .68rem;
        white-space: nowrap;
    }

    .dh-sidebar-label {
        color: #52605A;
        font-size: .73rem;
        font-weight: 800;
        letter-spacing: .09em;
        margin: 1rem 0 .45rem;
        text-transform: uppercase;
    }

    .dh-history-title {
        margin: 0 0 .55rem;
    }

    .dh-empty-history {
        background: rgba(255, 255, 255, .68);
        border: 1px dashed #CAD8D0;
        border-radius: 12px;
        color: var(--dh-muted);
        font-size: .86rem;
        line-height: 1.45;
        padding: .8rem;
    }

    .dh-account {
        align-items: center;
        background: #FFFFFF;
        border: 1px solid var(--dh-line);
        border-radius: 11px;
        display: flex;
        gap: .55rem;
        justify-content: space-between;
        margin-bottom: .5rem;
        padding: .55rem .7rem;
    }

    .dh-account-name {
        color: var(--dh-ink);
        font-size: .82rem;
        font-weight: 750;
        line-height: 1.25;
        overflow-wrap: anywhere;
    }

    .dh-role-pill {
        background: var(--dh-soft-red);
        border: 1px solid #F0CDD0;
        border-radius: 999px;
        color: var(--dh-red-dark);
        display: inline-block;
        font-size: .72rem;
        font-weight: 800;
        letter-spacing: .05em;
        flex: 0 0 auto;
        margin: 0;
        padding: .18rem .5rem;
        text-transform: uppercase;
    }

    [class*="st-key-conversation_row_"] {
        border-radius: 11px;
        position: relative;
        transition: background-color .16s ease;
    }

    [class*="st-key-conversation_row_"]:hover {
        background: #E8F2EC;
    }

    [class*="st-key-conversation_row_"] [data-testid="stHorizontalBlock"] {
        gap: .3rem;
    }

    [class*="st-key-conversation_row_"] [data-testid="stColumn"]:first-child button {
        justify-content: flex-start;
        text-align: left;
    }

    [class*="st-key-conversation_row_"] [data-testid="stColumn"]:first-child button[kind="secondary"] {
        background: transparent;
        border-color: transparent;
        box-shadow: none;
    }

    [class*="st-key-conversation_row_"] [data-testid="stColumn"]:last-child {
        opacity: 0;
        pointer-events: none;
        transition: opacity .16s ease;
        visibility: hidden;
    }

    [class*="st-key-conversation_row_"]:hover [data-testid="stColumn"]:last-child,
    [class*="st-key-conversation_row_"]:focus-within [data-testid="stColumn"]:last-child {
        opacity: 1;
        pointer-events: auto;
        visibility: visible;
    }

    [class*="st-key-conversation_row_"] [data-testid="stColumn"]:last-child button {
        border-color: transparent;
        color: var(--dh-muted);
        font-size: 1rem;
        padding: .25rem;
    }

    [class*="st-key-conversation_row_"] [data-testid="stColumn"]:last-child button:hover {
        background: var(--dh-soft-red);
        border-color: #F0CDD0;
        color: var(--dh-red-dark);
    }

    @media (hover: none) {
        [class*="st-key-conversation_row_"] [data-testid="stColumn"]:last-child {
            opacity: 1;
            pointer-events: auto;
            visibility: visible;
        }
    }

    .dh-admin-header {
        align-items: flex-end;
        border-bottom: 1px solid var(--dh-line);
        display: flex;
        justify-content: space-between;
        margin-bottom: 1.35rem;
        padding-bottom: 1.15rem;
    }

    .dh-admin-header h1 {
        font-size: clamp(1.75rem, 3vw, 2.4rem);
        letter-spacing: -.045em;
        margin: 0;
    }

    .dh-admin-caption {
        color: var(--dh-muted);
        margin-top: .35rem;
    }

    .dh-admin-note {
        background: var(--dh-soft-green);
        border: 1px solid #C9E4D5;
        border-radius: 12px;
        color: var(--dh-green-dark);
        font-size: .88rem;
        margin-bottom: 1rem;
        padding: .72rem .85rem;
    }

    .dh-readonly-note {
        background: var(--dh-soft-red);
        border: 1px solid #F0CDD0;
        border-radius: 12px;
        color: var(--dh-red-dark);
        font-size: .86rem;
        line-height: 1.45;
        margin: .65rem 0 .8rem;
        padding: .65rem .75rem;
    }

    .dh-welcome {
        background: linear-gradient(135deg, #FFFFFF 0%, #F1F9F5 100%);
        border: 1px solid var(--dh-line);
        border-radius: 20px;
        box-shadow: 0 16px 44px rgba(0, 76, 45, .07);
        margin: 4vh 0 1.25rem;
        overflow: hidden;
        padding: clamp(1.35rem, 4vw, 2.5rem);
        position: relative;
    }

    .dh-welcome::after {
        background: var(--dh-red);
        border-radius: 999px;
        content: "";
        height: 7rem;
        opacity: .08;
        position: absolute;
        right: -2rem;
        top: -2rem;
        width: 7rem;
    }

    .dh-welcome h2 {
        color: var(--dh-ink);
        font-size: clamp(1.45rem, 3vw, 2rem);
        letter-spacing: -.035em;
        margin: 0 0 .55rem;
    }

    .dh-welcome p {
        color: var(--dh-muted);
        font-size: 1rem;
        line-height: 1.65;
        margin: 0;
        max-width: 670px;
    }

    .dh-auth-hero {
        margin: 4vh auto 1.5rem;
        max-width: 620px;
        text-align: center;
    }

    .dh-auth-mark {
        border-bottom: 4px solid var(--dh-green);
        color: var(--dh-ink);
        display: inline-block;
        font-size: 1.35rem;
        font-weight: 850;
        letter-spacing: -.04em;
        margin-bottom: 1.1rem;
        padding: 0 .15rem .35rem;
    }

    .dh-auth-mark span { color: var(--dh-red); }

    .dh-auth-hero h1 {
        color: var(--dh-ink);
        font-size: clamp(1.8rem, 4vw, 2.65rem);
        letter-spacing: -.05em;
        margin: 0 0 .65rem;
    }

    .dh-auth-hero p {
        color: var(--dh-muted);
        font-size: 1rem;
        line-height: 1.6;
        margin: auto;
        max-width: 520px;
    }

    .dh-auth-note {
        background: var(--dh-soft-green);
        border: 1px solid #C9E4D5;
        border-radius: 12px;
        color: var(--dh-green-dark);
        font-size: .88rem;
        line-height: 1.5;
        margin-top: 1rem;
        padding: .75rem .9rem;
    }

    [data-testid="stForm"] {
        background: #FFFFFF;
        border: 1px solid var(--dh-line);
        border-radius: 18px;
        box-shadow: 0 18px 50px rgba(0, 76, 45, .08);
        padding: 1.25rem 1.35rem .6rem;
    }

    [data-testid="stChatMessage"] {
        background: #FFFFFF;
        border: 1px solid var(--dh-line);
        border-radius: 16px;
        box-shadow: 0 5px 18px rgba(22, 61, 42, .035);
        margin-bottom: .85rem;
        padding: .5rem .65rem;
    }

    [data-testid="stChatMessage"]:has([data-testid="chatAvatarIcon-user"]) {
        background: var(--dh-soft-red);
        border-color: #F2D0D3;
    }

    .source-chip {
        background: var(--dh-soft-green);
        border: 1px solid #C8E4D4;
        border-radius: 999px;
        color: var(--dh-green-dark);
        display: inline-block;
        font-size: .78rem;
        font-weight: 700;
        margin: .25rem 0 .65rem;
        padding: .22rem .58rem;
    }

    .stButton > button, [data-testid="stFormSubmitButton"] > button {
        border-color: #CEDBD3;
        border-radius: 11px;
        font-weight: 650;
        min-height: 2.55rem;
        transition: border-color .15s ease, box-shadow .15s ease, transform .15s ease;
    }

    .stButton > button:hover, [data-testid="stFormSubmitButton"] > button:hover {
        border-color: var(--dh-green);
        box-shadow: 0 5px 14px rgba(0, 122, 77, .10);
        color: var(--dh-green-dark);
        transform: translateY(-1px);
    }

    .stButton > button[kind="primary"],
    [data-testid="stFormSubmitButton"] > button[kind="primary"] {
        background: var(--dh-red);
        border-color: var(--dh-red);
        color: #FFFFFF;
    }

    .stButton > button[kind="primary"]:hover,
    [data-testid="stFormSubmitButton"] > button[kind="primary"]:hover {
        background: var(--dh-red-dark);
        border-color: var(--dh-red-dark);
        color: #FFFFFF;
    }

    [data-testid="stChatInput"] {
        background: #FFFFFF;
        border: 1px solid #C8D8CF;
        border-radius: 16px;
        box-shadow: 0 10px 30px rgba(0, 73, 43, .10);
    }

    [data-testid="stChatInput"]:focus-within {
        border-color: var(--dh-green);
        box-shadow: 0 10px 32px rgba(0, 122, 77, .15);
    }

    [data-testid="stDataFrame"] {
        border: 1px solid var(--dh-line);
        border-radius: 12px;
        overflow: hidden;
    }

    @media (max-width: 760px) {
        :root { --dh-main-header-clearance: 4.25rem; }
        .st-key-top_navigation {
            top: .5rem;
            width: min(260px, calc(100vw - 7rem));
        }
        .dh-page-header { gap: .8rem; }
        .dh-readonly { display: none; }
        .dh-welcome { margin-top: 1rem; }
        .dh-auth-hero { margin-top: 1rem; }
    }
    </style>
    """,
    unsafe_allow_html=True,
)


def response_detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail", "Yêu cầu không thành công.")
    except Exception:
        return "Yêu cầu không thành công."
    if isinstance(detail, list):
        messages = [str(item.get("msg", "Dữ liệu không hợp lệ.")) for item in detail]
        return " ".join(messages)
    return str(detail)


def public_request(
    method: str,
    path: str,
    *,
    payload: dict | None = None,
    timeout: float = 10.0,
) -> httpx.Response:
    with httpx.Client(timeout=timeout) as client:
        return client.request(method, f"{API_URL}{path}", json=payload)


def authenticated_request(
    method: str,
    path: str,
    *,
    payload: dict | None = None,
    params: dict | None = None,
    timeout: float = 10.0,
) -> httpx.Response:
    token = st.session_state.get("access_token")
    if not token:
        raise AuthenticationExpiredError("Missing access token")
    with httpx.Client(timeout=timeout) as client:
        response = client.request(
            method,
            f"{API_URL}{path}",
            json=payload,
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )
    if response.status_code == 401:
        raise AuthenticationExpiredError(response_detail(response))
    response.raise_for_status()
    return response


def start_new_conversation() -> None:
    st.session_state.session_id = str(uuid.uuid4())
    st.session_state.messages = []
    st.session_state.pending_question = None


def clear_auth_state(*, keep_resume_question: bool = False) -> None:
    resume_question = st.session_state.get("resume_question") if keep_resume_question else None
    for key in (
        "access_token",
        "auth_user",
        "active_user_id",
        "session_id",
        "messages",
        "pending_question",
        "current_view",
        "admin_section",
        "admin_pending_delete",
        "chat_owner_id",
        "admin_chat_owner_selector",
    ):
        st.session_state.pop(key, None)
    if resume_question:
        st.session_state.resume_question = resume_question
    else:
        st.session_state.pop("resume_question", None)


def save_authenticated_session(payload: dict) -> None:
    st.session_state.access_token = payload["access_token"]
    st.session_state.auth_user = payload["user"]
    user_id = str(payload["user"]["id"])
    st.session_state.active_user_id = user_id
    st.session_state.chat_owner_id = user_id
    st.session_state.current_view = "chat"
    start_new_conversation()
    resume_question = st.session_state.pop("resume_question", None)
    if resume_question:
        st.session_state.pending_question = resume_question


def render_authentication() -> None:
    st.markdown(
        """
        <style>
        [data-testid="stSidebar"], [data-testid="collapsedControl"] { display: none; }
        .block-container { max-width: 680px; padding-top: 1.5rem; }
        </style>
        <div class="dh-auth-hero">
            <div class="dh-auth-mark"><span>DH</span> MEDIA</div>
            <h1>Đăng nhập vào Trợ lý dữ liệu</h1>
            <p>Đăng nhập bằng tài khoản được quản trị viên DH Media cấp.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    notice = st.session_state.pop("auth_notice", None)
    if notice:
        st.warning(notice)

    with st.form("login-form", clear_on_submit=False):
        identifier = st.text_input(
            "Email hoặc tên đăng nhập",
            autocomplete="username",
            placeholder="tenban hoặc tenban@gmail.com",
        )
        password = st.text_input(
            "Mật khẩu",
            type="password",
            autocomplete="current-password",
        )
        submitted = st.form_submit_button(
            "Đăng nhập", type="primary", use_container_width=True
        )
    if submitted:
        try:
            response = public_request(
                "POST",
                "/api/auth/login",
                payload={"identifier": identifier, "password": password},
            )
            if response.is_error:
                st.error(response_detail(response))
            else:
                save_authenticated_session(response.json())
                st.rerun()
        except Exception:
            st.error("Không thể kết nối tới hệ thống đăng nhập. Vui lòng thử lại.")

    st.markdown(
        '<div class="dh-auth-note">Không mở đăng ký công khai. Nếu chưa có tài khoản, vui lòng liên hệ quản trị viên.</div>',
        unsafe_allow_html=True,
    )


def render_required_password_change() -> None:
    st.markdown(
        """
        <style>
        [data-testid="stSidebar"], [data-testid="collapsedControl"] { display: none; }
        .block-container { max-width: 680px; padding-top: 1.5rem; }
        </style>
        <div class="dh-auth-hero">
            <div class="dh-auth-mark"><span>DH</span> MEDIA</div>
            <h1>Đổi mật khẩu</h1>
            <p>Nhập mật khẩu cũ và đặt mật khẩu mới trước khi sử dụng hệ thống.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    with st.form("required-password-change"):
        current_password = st.text_input(
            "Mật khẩu cũ", type="password", autocomplete="current-password"
        )
        new_password = st.text_input(
            "Mật khẩu mới",
            type="password",
            autocomplete="new-password",
            help="Tối thiểu 10 ký tự, gồm ít nhất một chữ cái và một chữ số.",
        )
        confirmation = st.text_input(
            "Nhập lại mật khẩu mới", type="password", autocomplete="new-password"
        )
        submitted = st.form_submit_button(
            "Lưu mật khẩu mới", type="primary", use_container_width=True
        )
    if submitted:
        if new_password != confirmation:
            st.error("Hai mật khẩu mới chưa trùng khớp.")
            return
        try:
            response = authenticated_request(
                "POST",
                "/api/auth/change-password",
                payload={
                    "current_password": current_password,
                    "new_password": new_password,
                },
            )
            st.session_state.auth_user = response.json()
            st.session_state.auth_notice = "Đổi mật khẩu thành công."
            st.rerun()
        except AuthenticationExpiredError:
            clear_auth_state()
            st.session_state.auth_notice = "Phiên đăng nhập đã hết hạn."
            st.rerun()
        except httpx.HTTPStatusError as exc:
            st.error(response_detail(exc.response))
        except Exception:
            st.error("Không thể đổi mật khẩu lúc này. Vui lòng thử lại.")


def call_api(question: str) -> dict:
    response = authenticated_request(
        "POST",
        "/api/chat",
        payload={
            "question": question,
            "session_id": st.session_state.session_id,
        },
        timeout=45.0,
    )
    return response.json()


def fetch_conversations(owner_user_id: str) -> list[dict]:
    current_user_id = str(st.session_state.auth_user["id"])
    if owner_user_id == current_user_id:
        response = authenticated_request(
            "GET", "/api/conversations", params={"limit": 100}, timeout=5.0
        )
        return response.json().get("conversations", [])
    response = authenticated_request(
        "GET",
        f"/api/admin/users/{owner_user_id}/conversations",
        params={"limit": 100},
        timeout=5.0,
    )
    return response.json().get("conversations", [])


def fetch_conversation(owner_user_id: str, session_id: str) -> dict:
    current_user_id = str(st.session_state.auth_user["id"])
    if owner_user_id == current_user_id:
        response = authenticated_request(
            "GET", f"/api/conversations/{session_id}", timeout=5.0
        )
        return response.json()
    response = authenticated_request(
        "GET",
        f"/api/admin/users/{owner_user_id}/conversations/{session_id}",
        timeout=5.0,
    )
    return response.json()["conversation"]


def delete_conversation(session_id: str) -> None:
    authenticated_request(
        "DELETE", f"/api/conversations/{session_id}", timeout=5.0
    )


@st.dialog("Xóa đoạn chat?")
def confirm_conversation_deletion(session_id: str, title: str) -> None:
    safe_title = escape(title)
    st.markdown(
        f"Hành động này sẽ xóa <strong>{safe_title}</strong>.",
        unsafe_allow_html=True,
    )
    st.caption("Toàn bộ nội dung đã lưu trong đoạn chat này sẽ bị xóa vĩnh viễn.")
    cancel_column, delete_column = st.columns(2, gap="small")
    with cancel_column:
        if st.button(
            "Hủy bỏ",
            key=f"cancel-conversation-delete-{session_id}",
            use_container_width=True,
        ):
            st.rerun()
    with delete_column:
        if st.button(
            "Xóa",
            key=f"confirm-conversation-delete-{session_id}",
            type="primary",
            use_container_width=True,
        ):
            try:
                delete_conversation(session_id)
                if session_id == st.session_state.session_id:
                    start_new_conversation()
                st.rerun()
            except AuthenticationExpiredError:
                clear_auth_state()
                st.session_state.auth_notice = "Phiên đăng nhập đã hết hạn."
                st.rerun()
            except Exception:
                st.error("Không thể xóa cuộc trò chuyện.")


def open_conversation(owner_user_id: str, session_id: str) -> None:
    conversation = fetch_conversation(owner_user_id, session_id)
    st.session_state.session_id = session_id
    st.session_state.messages = conversation.get("messages", [])
    st.session_state.pending_question = None
    st.session_state.current_view = "chat"


def history_group(updated_at: str) -> str:
    try:
        value = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        local_date = value.astimezone(VIETNAM_TZ).date()
        today = datetime.now(VIETNAM_TZ).date()
        days = (today - local_date).days
    except (TypeError, ValueError):
        return "Trước đó"
    if days <= 0:
        return "Hôm nay"
    if days == 1:
        return "Hôm qua"
    if days <= 7:
        return "7 ngày qua"
    return "Trước đó"


def render_result(result: dict | None, render_key: str) -> None:
    if not result:
        return
    source = escape(str(result.get("source") or "Dữ liệu DH Media"))
    st.markdown(
        f'<span class="source-chip">Nguồn: {source}</span>',
        unsafe_allow_html=True,
    )
    rows = result.get("rows") or []
    if rows:
        frame = pd.DataFrame(rows)
        st.dataframe(
            frame,
            use_container_width=True,
            hide_index=True,
            key=f"{render_key}-table",
        )
        chart = result.get("chart")
        if chart and chart.get("x") in frame.columns:
            y_columns = [column for column in chart.get("y", []) if column in frame.columns]
            if y_columns:
                chart_options = {
                    "data_frame": frame,
                    "x": chart["x"],
                    "y": y_columns,
                    "title": chart.get("title") or "Kết quả phân tích",
                    "color_discrete_sequence": [BRAND_RED, BRAND_GREEN, "#1E2521"],
                }
                if chart.get("type") == "line":
                    figure = px.line(**chart_options, markers=True)
                else:
                    figure = px.bar(**chart_options)
                figure.update_layout(
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)",
                    font={"color": "#27312C"},
                    title_font={"size": 17},
                    legend_title_text="",
                    margin={"l": 10, "r": 10, "t": 56, "b": 10},
                )
                figure.update_xaxes(gridcolor="#E7EEE9")
                figure.update_yaxes(gridcolor="#E7EEE9")
                st.plotly_chart(
                    figure,
                    use_container_width=True,
                    key=f"{render_key}-chart",
                )
def display_timestamp(value: str | None) -> str:
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(VIETNAM_TZ).strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return str(value)


def admin_request(
    method: str,
    path: str,
    *,
    payload: dict | None = None,
    params: dict | None = None,
    timeout: float = 12.0,
) -> dict:
    return authenticated_request(
        method, path, payload=payload, params=params, timeout=timeout
    ).json()


def _schema_table_lookup(snapshot: dict | None) -> dict[tuple[str, str], dict]:
    return {
        (str(item.get("schema")), str(item.get("name"))): item
        for item in (snapshot or {}).get("tables", [])
        if item.get("schema") and item.get("name")
    }


def _relationship_check_icon(status_value: str) -> str:
    return {"pass": "✓", "warning": "⚠", "error": "✕"}.get(status_value, "•")


def _relationship_endpoint(
    relationship: dict, side: str
) -> tuple[object, object, object]:
    fallback = "left" if side == "source" else "right"
    return (
        relationship.get(f"{side}_schema")
        or relationship.get(f"{fallback}_schema"),
        relationship.get(f"{side}_table")
        or relationship.get(f"{fallback}_table"),
        relationship.get(f"{side}_column")
        or relationship.get(f"{fallback}_column"),
    )


def _relationship_label(relationship: dict) -> str:
    source_schema, source_table, source_column = _relationship_endpoint(
        relationship, "source"
    )
    target_schema, target_table, target_column = _relationship_endpoint(
        relationship, "target"
    )
    return (
        f"{relationship.get('dataset')} · "
        f"{source_schema}.{source_table}.{source_column} → "
        f"{target_schema}.{target_table}.{target_column}"
    )


def _clear_schema_validation_state() -> None:
    for key in list(st.session_state):
        if str(key).endswith("-validation-result"):
            st.session_state.pop(key, None)


def render_relationship_mapper(
    snapshot: dict,
    *,
    key_prefix: str,
    relationship: dict | None = None,
) -> None:
    tables = _schema_table_lookup(snapshot)
    table_keys = sorted(tables)
    if not table_keys:
        st.info("Lần scan hiện tại không có table/view để khai báo relationship.")
        return

    relationship = relationship or {}
    source_endpoint = _relationship_endpoint(relationship, "source")
    target_endpoint = _relationship_endpoint(relationship, "target")
    old_source = source_endpoint[:2]
    old_target = target_endpoint[:2]
    source_index = table_keys.index(old_source) if old_source in table_keys else 0
    target_index = (
        table_keys.index(old_target)
        if old_target in table_keys
        else min(1, len(table_keys) - 1)
    )
    format_table = lambda item: f"{item[0]}.{item[1]}"

    left, right = st.columns(2)
    source_key = left.selectbox(
        "Bảng nguồn",
        table_keys,
        index=source_index,
        format_func=format_table,
        key=f"{key_prefix}-source-table",
    )
    target_key = right.selectbox(
        "Bảng đích",
        table_keys,
        index=target_index,
        format_func=format_table,
        key=f"{key_prefix}-target-table",
    )
    source_columns = [item["name"] for item in tables[source_key].get("columns", [])]
    target_columns = [item["name"] for item in tables[target_key].get("columns", [])]
    if not source_columns or not target_columns:
        st.warning("Table/view được chọn không có column khả dụng.")
        return

    old_source_column = source_endpoint[2]
    old_target_column = target_endpoint[2]
    source_column_index = source_columns.index(old_source_column) if old_source_column in source_columns else 0
    target_column_index = target_columns.index(old_target_column) if old_target_column in target_columns else 0
    left, right = st.columns(2)
    source_column = left.selectbox(
        "Cột nguồn", source_columns, index=source_column_index, key=f"{key_prefix}-source-column"
    )
    target_column = right.selectbox(
        "Cột đích", target_columns, index=target_column_index, key=f"{key_prefix}-target-column"
    )

    validation_state_key = f"{key_prefix}-validation-result"
    source_schema, source_table = source_key
    target_schema, target_table = target_key
    if st.button("Kiểm tra", key=f"{key_prefix}-test", use_container_width=True):
        try:
            result = admin_request(
                "POST",
                "/api/admin/schema/relationship/test",
                payload={
                    "source_schema": source_schema,
                    "source_table": source_table,
                    "source_column": source_column,
                    "target_schema": target_schema,
                    "target_table": target_table,
                    "target_column": target_column,
                    "replaces_relationship_id": relationship.get("id"),
                },
                timeout=45.0,
            )
            st.session_state[validation_state_key] = result
        except httpx.HTTPStatusError as exc:
            st.error(response_detail(exc.response))
        except Exception:
            st.error("Không thể kiểm tra relationship.")

    result = st.session_state.get(validation_state_key)
    if not result:
        return

    tested_source = result.get("source") or {}
    tested_target = result.get("target") or {}
    tested_mapping = (
        tested_source.get("schema"),
        tested_source.get("table"),
        tested_source.get("column"),
        tested_target.get("schema"),
        tested_target.get("table"),
        tested_target.get("column"),
    )
    current_mapping = (
        source_schema,
        source_table,
        source_column,
        target_schema,
        target_table,
        target_column,
    )
    if tested_mapping != current_mapping:
        st.session_state.pop(validation_state_key, None)
        st.info("Lựa chọn mapping đã thay đổi. Hãy bấm Kiểm tra lại trước khi Xác nhận.")
        return

    st.markdown(
        f"**{result['source']['schema']}.{result['source']['table']}.{result['source']['column']}** "
        f"→ **{result['target']['schema']}.{result['target']['table']}.{result['target']['column']}**"
    )
    for check in result.get("checks", []):
        icon = _relationship_check_icon(str(check.get("status")))
        display = check.get("display")
        suffix = f" — {display}" if display else ""
        if check.get("status") == "error":
            st.error(f"{icon} {check.get('label')}{suffix}")
        elif check.get("status") == "warning":
            st.warning(f"{icon} {check.get('label')}{suffix}")
        else:
            st.success(f"{icon} {check.get('label')}{suffix}")

    if result.get("can_confirm"):
        if st.button(
            "Xác nhận relationship",
            type="primary",
            key=f"{key_prefix}-confirm",
            use_container_width=True,
        ):
            try:
                admin_request(
                    "POST",
                    "/api/admin/schema/relationship/save",
                    payload={"validation_id": result["validation_id"]},
                )
                st.session_state.pop(validation_state_key, None)
                st.session_state.admin_notice = "Đã xác nhận relationship. Hãy Cập nhật cho AI để áp dụng."
                st.rerun()
            except httpx.HTTPStatusError as exc:
                st.session_state.pop(validation_state_key, None)
                st.error(response_detail(exc.response))
            except Exception:
                st.error("Không thể lưu relationship.")
    else:
        st.caption("Mapping này có lỗi nghiêm trọng nên chưa thể Xác nhận.")


def render_admin_dashboard() -> None:
    st.markdown(
        """
        <div class="dh-admin-header">
            <div>
                <div class="dh-page-kicker">DH Media Administration</div>
                <h1>Quản trị hệ thống</h1>
                <div class="dh-admin-caption">Theo dõi hoạt động và quản lý quyền truy cập của người dùng.</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    notice = st.session_state.pop("admin_notice", None)
    if notice:
        st.success(notice)

    admin_sections = [
        "Tổng quan",
        "Tạo tài khoản",
        "Quản lý người dùng",
        "Nhật ký quản trị",
        "Data Model",
    ]
    if st.session_state.get("admin_section") not in admin_sections:
        st.session_state.admin_section = admin_sections[0]
    admin_section = st.segmented_control(
        "Mục quản trị",
        options=admin_sections,
        key="admin_section",
        label_visibility="collapsed",
        width="stretch",
    )

    if admin_section == "Tổng quan":
        days = st.select_slider(
            "Khoảng thời gian biểu đồ",
            options=[7, 14, 30, 60, 90],
            value=30,
            format_func=lambda value: f"{value} ngày",
        )
        try:
            overview = admin_request("GET", "/api/admin/overview")
            activity = admin_request(
                "GET", "/api/admin/activity", params={"days": days}
            ).get("activity", [])
        except AuthenticationExpiredError:
            clear_auth_state()
            st.session_state.auth_notice = "Phiên đăng nhập đã hết hạn."
            st.rerun()
        except httpx.HTTPStatusError as exc:
            st.error(response_detail(exc.response))
            overview = {}
            activity = []
        except Exception:
            st.error("Không thể tải dữ liệu quản trị lúc này.")
            overview = {}
            activity = []

        metric_columns = st.columns(4)
        metric_columns[0].metric("Tổng tài khoản", overview.get("total_users", 0))
        metric_columns[1].metric("User đang active", overview.get("active_users", 0))
        metric_columns[2].metric("Phiên đăng nhập", overview.get("active_sessions", 0))
        metric_columns[3].metric("Câu hỏi · 7 ngày", overview.get("questions_7d", 0))
        st.caption(
            f'{overview.get("conversations", 0)} cuộc trò chuyện · '
            f'{overview.get("active_chat_users_7d", 0)} user có hoạt động trong 7 ngày qua · '
            f'{overview.get("inactive_users", 0)} tài khoản đã khóa'
        )

        if activity:
            activity_frame = pd.DataFrame(activity)
            activity_frame["date"] = pd.to_datetime(activity_frame["date"])
            activity_frame = activity_frame.rename(
                columns={
                    "date": "Ngày",
                    "questions": "Câu hỏi",
                    "active_users": "User hoạt động",
                }
            )
            figure = px.line(
                activity_frame,
                x="Ngày",
                y=["Câu hỏi", "User hoạt động"],
                markers=True,
                color_discrete_sequence=[BRAND_RED, BRAND_GREEN],
                title="Hoạt động sử dụng theo ngày",
            )
            figure.update_layout(
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
                font={"color": "#27312C"},
                legend_title_text="",
                hovermode="x unified",
                margin={"l": 10, "r": 10, "t": 60, "b": 10},
            )
            figure.update_xaxes(gridcolor="#E7EEE9")
            figure.update_yaxes(gridcolor="#E7EEE9", rangemode="tozero")
            st.plotly_chart(figure, use_container_width=True, key="admin-activity-chart")
        else:
            st.info("Chưa có dữ liệu hoạt động trong khoảng thời gian này.")

    if admin_section == "Tạo tài khoản":
        st.markdown(
            '<div class="dh-admin-note">Tài khoản mới phải đổi mật khẩu tạm ngay lần đăng nhập đầu tiên.</div>',
            unsafe_allow_html=True,
        )
        with st.form("admin-create-user", clear_on_submit=True):
            create_name = st.text_input("Họ và tên", placeholder="Nguyễn Văn A")
            create_email = st.text_input(
                "Gmail",
                placeholder="nhanvien@gmail.com",
                help="Chỉ chấp nhận địa chỉ @gmail.com hợp lệ.",
            )
            create_username = st.text_input(
                "Tên đăng nhập",
                placeholder="nguyenvana",
                help="Dùng chữ thường, số, dấu chấm, gạch ngang hoặc gạch dưới.",
            )
            create_password = st.text_input(
                "Mật khẩu tạm",
                type="password",
                help="Tối thiểu 10 ký tự, có ít nhất một chữ cái và một chữ số.",
            )
            create_confirmation = st.text_input(
                "Nhập lại mật khẩu tạm", type="password"
            )
            create_submitted = st.form_submit_button(
                "Tạo tài khoản", type="primary", use_container_width=True
            )
        if create_submitted:
            if create_password != create_confirmation:
                st.error("Hai mật khẩu tạm chưa trùng khớp.")
            else:
                try:
                    created = admin_request(
                        "POST",
                        "/api/admin/users",
                        payload={
                            "full_name": create_name,
                            "email": create_email,
                            "username": create_username,
                            "password": create_password,
                        },
                    )
                    st.session_state.admin_notice = (
                        f'Đã tạo tài khoản @{created["username"]}. '
                        "Hãy chuyển mật khẩu tạm qua kênh an toàn."
                    )
                    st.rerun()
                except AuthenticationExpiredError:
                    clear_auth_state()
                    st.session_state.auth_notice = "Phiên đăng nhập đã hết hạn."
                    st.rerun()
                except httpx.HTTPStatusError as exc:
                    st.error(response_detail(exc.response))
                except Exception:
                    st.error("Không thể tạo tài khoản lúc này.")

    if admin_section == "Quản lý người dùng":
        filter_columns = st.columns([2, 1])
        user_query = filter_columns[0].text_input(
            "Tìm người dùng", placeholder="Tên, email hoặc username"
        )
        status_label = filter_columns[1].selectbox(
            "Trạng thái", ["Tất cả", "Đang active", "Đã khóa"]
        )
        status_value = {
            "Tất cả": "all",
            "Đang active": "active",
            "Đã khóa": "inactive",
        }[status_label]
        try:
            users = admin_request(
                "GET",
                "/api/admin/users",
                params={"query": user_query, "account_status": status_value},
            ).get("users", [])
        except AuthenticationExpiredError:
            clear_auth_state()
            st.session_state.auth_notice = "Phiên đăng nhập đã hết hạn."
            st.rerun()
        except httpx.HTTPStatusError as exc:
            st.error(response_detail(exc.response))
            users = []
        except Exception:
            st.error("Không thể tải danh sách người dùng.")
            users = []

        if users:
            table_rows = [
                {
                    "Họ tên": item["full_name"],
                    "Username": f'@{item["username"]}',
                    "Vai trò": item["role"],
                    "Trạng thái": "Active" if item["is_active"] else "Đã khóa",
                    "Phiên": item["active_session_count"],
                    "Hội thoại": item["conversation_count"],
                    "Câu hỏi": item["question_count"],
                    "Hoạt động gần nhất": display_timestamp(item.get("last_activity_at")),
                }
                for item in users
            ]
            st.dataframe(
                pd.DataFrame(table_rows),
                use_container_width=True,
                hide_index=True,
                key="admin-users-table",
            )
        else:
            st.info("Không tìm thấy người dùng phù hợp.")

        managed_users = [item for item in users if item.get("role") == "user"]
        if managed_users:
            users_by_id = {str(item["id"]): item for item in managed_users}
            selected_id = st.selectbox(
                "Chọn tài khoản để chỉnh sửa",
                options=list(users_by_id),
                format_func=lambda user_id: (
                    f'{users_by_id[user_id]["full_name"]} '
                    f'(@{users_by_id[user_id]["username"]})'
                ),
            )
            selected = users_by_id[selected_id]
            with st.form(f"admin-edit-user-{selected_id}"):
                edit_name = st.text_input("Họ và tên", value=selected["full_name"])
                edit_email = st.text_input(
                    "Gmail",
                    value=selected["email"],
                    help="Chỉ chấp nhận địa chỉ @gmail.com hợp lệ.",
                )
                edit_username = st.text_input(
                    "Tên đăng nhập", value=selected["username"]
                )
                edit_active = st.checkbox(
                    "Cho phép đăng nhập", value=bool(selected["is_active"])
                )
                edit_password = st.text_input(
                    "Đặt lại mật khẩu tạm (không bắt buộc)",
                    type="password",
                    help="Nếu nhập, mọi phiên hiện tại sẽ bị thu hồi và user phải đổi mật khẩu ở lần đăng nhập tới.",
                )
                edit_unlock = st.checkbox(
                    "Mở khóa do đăng nhập sai",
                    value=False,
                    disabled=not bool(selected.get("is_locked")),
                )
                edit_submitted = st.form_submit_button(
                    "Lưu thay đổi", type="primary", use_container_width=True
                )
            if edit_submitted:
                try:
                    admin_request(
                        "PATCH",
                        f"/api/admin/users/{selected_id}",
                        payload={
                            "full_name": edit_name,
                            "email": edit_email,
                            "username": edit_username,
                            "is_active": edit_active,
                            "password": edit_password or None,
                            "unlock": edit_unlock,
                        },
                    )
                    st.session_state.admin_notice = "Đã cập nhật tài khoản."
                    st.rerun()
                except AuthenticationExpiredError:
                    clear_auth_state()
                    st.session_state.auth_notice = "Phiên đăng nhập đã hết hạn."
                    st.rerun()
                except httpx.HTTPStatusError as exc:
                    st.error(response_detail(exc.response))
                except Exception:
                    st.error("Không thể cập nhật tài khoản.")

            action_columns = st.columns(2)
            if action_columns[0].button(
                "Thu hồi mọi phiên đăng nhập",
                key=f"revoke-{selected_id}",
                use_container_width=True,
            ):
                try:
                    result = admin_request(
                        "POST", f"/api/admin/users/{selected_id}/revoke-sessions"
                    )
                    st.session_state.admin_notice = (
                        f'Đã thu hồi {result.get("revoked_sessions", 0)} phiên đăng nhập.'
                    )
                    st.rerun()
                except httpx.HTTPStatusError as exc:
                    st.error(response_detail(exc.response))
                except Exception:
                    st.error("Không thể thu hồi phiên đăng nhập.")
            if action_columns[1].button(
                "Xóa tài khoản",
                key=f"request-delete-user-{selected_id}",
                use_container_width=True,
            ):
                st.session_state.admin_pending_delete = {
                    "id": selected_id,
                    "label": f'{selected["full_name"]} (@{selected["username"]})',
                }
                st.rerun()

            pending_user_delete = st.session_state.get("admin_pending_delete")
            if pending_user_delete:
                st.warning(
                    f'Xóa {pending_user_delete["label"]}? Toàn bộ phiên và lịch sử hội thoại của user này cũng sẽ bị xóa.'
                )
                confirm_column, cancel_column = st.columns(2)
                if confirm_column.button(
                    "Xác nhận xóa",
                    type="primary",
                    key="confirm-delete-user",
                    use_container_width=True,
                ):
                    try:
                        admin_request(
                            "DELETE",
                            f'/api/admin/users/{pending_user_delete["id"]}',
                        )
                        st.session_state.admin_pending_delete = None
                        st.session_state.admin_notice = "Đã xóa tài khoản và dữ liệu liên quan."
                        st.rerun()
                    except httpx.HTTPStatusError as exc:
                        st.error(response_detail(exc.response))
                    except Exception:
                        st.error("Không thể xóa tài khoản.")
                if cancel_column.button(
                    "Hủy", key="cancel-delete-user", use_container_width=True
                ):
                    st.session_state.admin_pending_delete = None
                    st.rerun()
        else:
            st.caption("Tài khoản admin duy nhất được bảo vệ và không thể sửa hoặc xóa tại đây.")

    if admin_section == "Nhật ký quản trị":
        try:
            events = admin_request(
                "GET", "/api/admin/audit-log", params={"limit": 200}
            ).get("events", [])
        except AuthenticationExpiredError:
            clear_auth_state()
            st.session_state.auth_notice = "Phiên đăng nhập đã hết hạn."
            st.rerun()
        except Exception:
            events = []
            st.error("Không thể tải nhật ký quản trị.")
        if events:
            action_labels = {
                "bootstrap_admin": "Khởi tạo admin",
                "create_user": "Tạo user",
                "update_user": "Cập nhật user",
                "delete_user": "Xóa user",
                "revoke_sessions": "Thu hồi phiên",
                "change_own_password": "Đổi mật khẩu",
            }
            audit_rows = [
                {
                    "Thời gian": display_timestamp(item.get("created_at")),
                    "Người thao tác": f'@{item.get("actor_username", "system")}',
                    "Hành động": action_labels.get(item["action"], item["action"]),
                    "Chi tiết": json.dumps(
                        item.get("details") or {}, ensure_ascii=False
                    ),
                }
                for item in events
            ]
            st.dataframe(
                pd.DataFrame(audit_rows),
                use_container_width=True,
                hide_index=True,
                key="admin-audit-table",
            )
        else:
            st.info("Chưa có thao tác quản trị nào được ghi nhận.")


    if admin_section == "Data Model":
        st.subheader("Database Structure")
        st.caption(
            "Quét cấu trúc PostgreSQL, review thay đổi và cập nhật metadata AI. "
            "Chức năng này chỉ đọc business database; không chạy DDL/DML."
        )
        try:
            schema_state = admin_request("GET", "/api/admin/schema/changes")
        except AuthenticationExpiredError:
            clear_auth_state()
            st.session_state.auth_notice = "Phiên đăng nhập đã hết hạn."
            st.rerun()
        except httpx.HTTPStatusError as exc:
            st.error(response_detail(exc.response))
            schema_state = {}
        except Exception:
            st.error("Không thể tải trạng thái Data Model.")
            schema_state = {}

        scan_snapshot = schema_state.get("last_scan") or {}
        top_left, top_right = st.columns([2, 1])
        top_left.markdown(
            f"**Last Scan:** {display_timestamp(scan_snapshot.get('scanned_at'))}"
            if scan_snapshot
            else "**Last Scan:** Chưa có"
        )
        if top_right.button(
            "Scan Database", type="primary", key="schema-sync-scan", use_container_width=True
        ):
            try:
                admin_request("POST", "/api/admin/schema/scan", timeout=45.0)
                _clear_schema_validation_state()
                st.session_state.admin_notice = "Scan Database hoàn tất."
                st.rerun()
            except httpx.HTTPStatusError as exc:
                st.error(response_detail(exc.response))
            except Exception:
                st.error("Scan Database thất bại. Metadata hiện tại không bị thay đổi.")

        if not scan_snapshot:
            st.info("Bấm Scan Database để lấy cấu trúc hiện tại trước khi review hoặc mapping relationship.")
        else:
            counts = scan_snapshot.get("counts") or {}
            metrics = st.columns(4)
            metrics[0].metric("Schema", counts.get("schemas", 0))
            metrics[1].metric("Table/View", counts.get("objects", 0))
            metrics[2].metric("Column", counts.get("columns", 0))
            metrics[3].metric("Thay đổi", (schema_state.get("diff") or {}).get("change_count", 0))

            diff = schema_state.get("diff") or {}
            changes = diff.get("changes") or []
            st.markdown("#### Review Changes")
            if changes:
                action_symbol = {"added": "+", "removed": "−", "changed": "~"}
                change_rows = [
                    {
                        "": action_symbol.get(item.get("action"), "~"),
                        "Loại": item.get("category"),
                        "Object": item.get("object"),
                        "Chi tiết": item.get("detail"),
                        "Mức độ": item.get("severity"),
                    }
                    for item in changes
                ]
                st.dataframe(
                    pd.DataFrame(change_rows),
                    use_container_width=True,
                    hide_index=True,
                    key="schema-sync-change-table",
                )
            else:
                st.success("Không phát hiện thay đổi so với metadata AI đang hoạt động.")

            metadata_impact = schema_state.get("metadata_impact") or {}
            if metadata_impact.get("error"):
                st.error(
                    "Không thể dựng preview ảnh hưởng semantic metadata: "
                    f"{metadata_impact['error']}"
                )
            else:
                impact_rows = []
                for layer, report in (
                    ("Semantic Mart", metadata_impact.get("semantic") or {}),
                    ("Warehouse", metadata_impact.get("warehouse") or {}),
                ):
                    for item in report.get("added_datasets", []):
                        impact_rows.append(
                            {
                                "Lớp": layer,
                                "Thay đổi khi Apply": f"Thêm dataset queryable: {item}",
                            }
                        )
                    for item in report.get("updated_datasets", []):
                        impact_rows.append(
                            {
                                "Lớp": layer,
                                "Thay đổi khi Apply": f"Đồng bộ dataset vật lý: {item}",
                            }
                        )
                    for item in report.get("added_fields", []):
                        impact_rows.append(
                            {"Lớp": layer, "Thay đổi khi Apply": f"Thêm field queryable: {item}"}
                        )
                    for item in report.get("executable_relationship_datasets", []):
                        impact_rows.append(
                            {
                                "Lớp": layer,
                                "Thay đổi khi Apply": f"Bật JOIN executable: {item}",
                            }
                        )
                    for item in report.get("removed_marts", []):
                        impact_rows.append(
                            {"Lớp": layer, "Thay đổi khi Apply": f"Bỏ Mart: {item}"}
                        )
                    for item in report.get("removed_datasets", []):
                        impact_rows.append(
                            {
                                "Lớp": layer,
                                "Thay đổi khi Apply": f"Bỏ dataset: {item}",
                            }
                        )
                    for item in report.get("removed_fields", []):
                        impact_rows.append(
                            {"Lớp": layer, "Thay đổi khi Apply": f"Bỏ field: {item}"}
                        )
                if impact_rows:
                    with st.expander("Ảnh hưởng dự kiến lên semantic metadata", expanded=True):
                        st.info(
                            "Preview chính xác các dataset/field/JOIN sẽ được thêm, đồng bộ "
                            "hoặc loại bỏ khi Cập nhật cho AI."
                        )
                        st.dataframe(
                            pd.DataFrame(impact_rows),
                            use_container_width=True,
                            hide_index=True,
                            key="schema-sync-impact-table",
                        )

            unresolved = schema_state.get("unresolved_relationships") or []
            if unresolved:
                st.markdown("#### Relationship cần cập nhật")
                st.warning(
                    f"Có {len(unresolved)} join path không còn hợp lệ. "
                    "Cần Kiểm tra và Xác nhận trước khi Cập nhật cho AI."
                )
                for index, relationship in enumerate(unresolved, start=1):
                    title = _relationship_label(relationship)
                    with st.expander(title, expanded=index == 1):
                        st.caption(relationship.get("reason") or "Join path cần Admin review.")
                        render_relationship_mapper(
                            scan_snapshot,
                            key_prefix=f"schema-sync-broken-{relationship.get('id')}",
                            relationship=relationship,
                        )

            managed_relationships = schema_state.get("managed_relationships") or []
            with st.expander("Chỉnh relationship hiện tại"):
                st.caption(
                    "Có thể đổi key JOIN ngay cả khi relationship hiện tại vẫn còn hợp lệ. "
                    "Mapping mới vẫn phải qua Kiểm tra và Xác nhận."
                )
                if managed_relationships:
                    relationship_by_id = {str(item.get("id")): item for item in managed_relationships if item.get("id")}
                    selected_relationship_id = st.selectbox(
                        "Relationship",
                        options=list(relationship_by_id),
                        format_func=lambda relationship_id: _relationship_label(
                            relationship_by_id[relationship_id]
                        ),
                        key="schema-sync-existing-relationship",
                    )
                    render_relationship_mapper(
                        scan_snapshot,
                        key_prefix=f"schema-sync-edit-{selected_relationship_id}",
                        relationship=relationship_by_id[selected_relationship_id],
                    )
                else:
                    st.info("Chưa có relationship hiện hành để chỉnh.")

            with st.expander("Thêm relationship nghiệp vụ không có Foreign Key"):
                st.caption(
                    "Dùng khi database không khai báo FK nhưng nghiệp vụ xác nhận hai bảng cần JOIN. "
                    "Relationship chỉ được lưu sau khi kiểm tra dữ liệu."
                )
                render_relationship_mapper(
                    scan_snapshot, key_prefix="schema-sync-manual", relationship=None
                )

            pending = schema_state.get("pending_relationships") or []
            if pending:
                st.markdown("#### Relationship đã xác nhận, chờ Apply")
                for item in pending:
                    source = item.get("source") or {}
                    target = item.get("target") or {}
                    validation = item.get("validation") or {}
                    st.success(
                        f"{source.get('schema')}.{source.get('table')}.{source.get('column')} → "
                        f"{target.get('schema')}.{target.get('table')}.{target.get('column')} · "
                        f"match {validation.get('match_rate_pct', 0):.2f}% · "
                        f"unique {validation.get('target_uniqueness_pct', 0):.2f}% · "
                        f"explosion x{validation.get('row_explosion_ratio', 1):.4f}"
                    )

            st.divider()
            apply_disabled = not bool(schema_state.get("can_apply"))
            if apply_disabled and unresolved:
                st.caption("Cập nhật cho AI đang khóa vì còn relationship chưa được xác nhận.")
            if st.button(
                "Cập nhật cho AI",
                type="primary",
                key="schema-sync-apply",
                disabled=apply_disabled,
                use_container_width=True,
            ):
                try:
                    result = admin_request("POST", "/api/admin/schema/apply", timeout=90.0)
                    _clear_schema_validation_state()
                    updated = len(result.get("updated_files") or [])
                    st.session_state.admin_notice = (
                        f"Đã cập nhật {updated} metadata file, rebuild RAG và reload AI runtime. "
                        "Các hội thoại cũ sẽ dùng metadata mới từ câu hỏi tiếp theo; "
                        "lịch sử cũ vẫn được giữ lại nhưng không còn làm ngữ cảnh cho AI. "
                        f"Backup: {result.get('backup_path', '—')}"
                    )
                    st.rerun()
                except httpx.HTTPStatusError as exc:
                    st.error(response_detail(exc.response))
                except Exception:
                    st.error("Apply thất bại. Metadata đang hoạt động được giữ nguyên hoặc rollback từ backup.")

            last_apply = schema_state.get("last_apply") or {}
            if last_apply:
                st.caption(
                    f"Last Apply: {display_timestamp(last_apply.get('applied_at'))} · "
                    f"RAG chunks: {last_apply.get('rag_chunk_count', '—')} · "
                    f"Backup: {last_apply.get('backup_path', '—')}"
                )


if not st.session_state.get("access_token") or not st.session_state.get("auth_user"):
    render_authentication()
    st.stop()


current_user = st.session_state.auth_user
if current_user.get("must_change_password"):
    render_required_password_change()
    st.stop()

current_user_id = str(current_user["id"])
if st.session_state.get("active_user_id") != current_user_id:
    st.session_state.active_user_id = current_user_id
    st.session_state.chat_owner_id = current_user_id
    st.session_state.admin_chat_owner_selector = current_user_id
    start_new_conversation()
if "session_id" not in st.session_state:
    start_new_conversation()
if "messages" not in st.session_state:
    st.session_state.messages = []
if "pending_question" not in st.session_state:
    st.session_state.pending_question = None
if st.session_state.get("current_view") not in {"chat", "admin"}:
    st.session_state.current_view = "chat"
if current_user.get("role") != "admin":
    st.session_state.current_view = "chat"
    st.session_state.chat_owner_id = current_user_id
elif "chat_owner_id" not in st.session_state:
    st.session_state.chat_owner_id = current_user_id


chat_users_error: str | None = None
chat_users = [current_user]
if current_user.get("role") == "admin":
    try:
        chat_users = admin_request(
            "GET",
            "/api/admin/users",
            params={"account_status": "all", "limit": 500},
        ).get("users", [])
    except AuthenticationExpiredError:
        clear_auth_state()
        st.session_state.auth_notice = "Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại."
        st.rerun()
    except Exception:
        chat_users = [current_user]
        chat_users_error = "Chưa thể tải danh sách người dùng."

chat_users_by_id = {str(item["id"]): item for item in chat_users}
chat_users_by_id.setdefault(current_user_id, current_user)
chat_owner_id = str(st.session_state.get("chat_owner_id") or current_user_id)
selector_owner_id = str(
    st.session_state.get("admin_chat_owner_selector") or chat_owner_id
)
if selector_owner_id in chat_users_by_id and selector_owner_id != chat_owner_id:
    chat_owner_id = selector_owner_id
    st.session_state.chat_owner_id = chat_owner_id
    start_new_conversation()
if chat_owner_id not in chat_users_by_id:
    chat_owner_id = current_user_id
    st.session_state.chat_owner_id = current_user_id
    st.session_state.admin_chat_owner_selector = current_user_id
    start_new_conversation()
elif "admin_chat_owner_selector" not in st.session_state:
    st.session_state.admin_chat_owner_selector = chat_owner_id

chat_owner = chat_users_by_id[chat_owner_id]
read_only_chat = (
    current_user.get("role") == "admin" and chat_owner_id != current_user_id
)
if read_only_chat:
    st.session_state.pending_question = None


history_error: str | None = None
try:
    conversations = fetch_conversations(chat_owner_id)
except AuthenticationExpiredError:
    clear_auth_state()
    st.session_state.auth_notice = "Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại."
    st.rerun()
except Exception:
    conversations = []
    history_error = "Chưa thể tải lịch sử hội thoại."


with st.sidebar:
    with st.container(key="sidebar_header"):
        st.markdown(
            """
            <div class="dh-brand">
                <div class="dh-wordmark">DH <span>MEDIA</span></div>
                <div class="dh-brand-subtitle">Data Assistant</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        if (
            current_user.get("role") == "admin"
            and st.session_state.current_view == "chat"
        ):
            st.markdown(
                '<div class="dh-sidebar-label">Xem hội thoại của</div>',
                unsafe_allow_html=True,
            )
            owner_options = [current_user_id] + sorted(
                [user_id for user_id in chat_users_by_id if user_id != current_user_id],
                key=lambda user_id: str(
                    chat_users_by_id[user_id].get("full_name") or ""
                ).lower(),
            )

            def owner_label(user_id: str) -> str:
                item = chat_users_by_id[user_id]
                name = str(item.get("full_name") or item.get("username") or "User")
                username = str(item.get("username") or "")
                if user_id == current_user_id:
                    return "Tài khoản của tôi"
                status_suffix = "" if item.get("is_active") else " · Đã khóa"
                return f"{name} · @{username}{status_suffix}"

            st.selectbox(
                "Chọn người dùng",
                options=owner_options,
                format_func=owner_label,
                key="admin_chat_owner_selector",
                label_visibility="collapsed",
            )
            if chat_users_error:
                st.warning(chat_users_error)
            if read_only_chat:
                safe_owner_name = escape(
                    str(chat_owner.get("full_name") or chat_owner.get("username"))
                )
                st.markdown(
                    f'<div class="dh-readonly-note">Đang xem lịch sử của <strong>{safe_owner_name}</strong>. Chế độ chỉ đọc.</div>',
                    unsafe_allow_html=True,
                )

        if st.button(
            "＋  Cuộc trò chuyện mới",
            type="primary",
            use_container_width=True,
            disabled=read_only_chat,
            help=(
                "Chọn lại tài khoản admin để tạo cuộc trò chuyện."
                if read_only_chat
                else None
            ),
        ):
            start_new_conversation()
            st.session_state.current_view = "chat"
            st.rerun()

        search = st.text_input(
            "Tìm kiếm",
            placeholder="Tìm cuộc trò chuyện",
            label_visibility="collapsed",
        ).strip().lower()

    with st.container(key="sidebar_history"):
        st.markdown(
            '<div class="dh-sidebar-label dh-history-title">Lịch sử hội thoại</div>',
            unsafe_allow_html=True,
        )
        filtered = [
            item
            for item in conversations
            if not search
            or search in str(item.get("title", "")).lower()
            or search in str(item.get("preview", "")).lower()
        ]
        grouped: dict[str, list[dict]] = {
            "Hôm nay": [],
            "Hôm qua": [],
            "7 ngày qua": [],
            "Trước đó": [],
        }
        for item in filtered:
            grouped[history_group(str(item.get("updated_at") or ""))].append(item)

        if history_error:
            st.warning(history_error)
        elif not filtered:
            message = (
                "Không tìm thấy cuộc trò chuyện phù hợp."
                if search
                else (
                    "User này chưa có lịch sử hội thoại."
                    if read_only_chat
                    else "Chưa có lịch sử. Hãy bắt đầu bằng một câu hỏi mới."
                )
            )
            st.markdown(
                f'<div class="dh-empty-history">{message}</div>',
                unsafe_allow_html=True,
            )
        else:
            for group_name, items in grouped.items():
                if not items:
                    continue
                st.caption(group_name)
                for item in items:
                    session_id = str(item["session_id"])
                    title = str(item.get("title") or "Cuộc trò chuyện")
                    history_key = f"history-{chat_owner_id}-{session_id}"
                    row_key = f"conversation_row_{session_id.replace('-', '_')}"
                    with st.container(key=row_key):
                        if read_only_chat:
                            open_clicked = st.button(
                                title,
                                key=history_key,
                                type=(
                                    "primary"
                                    if session_id == st.session_state.session_id
                                    else "secondary"
                                ),
                                help=str(item.get("preview") or title),
                                use_container_width=True,
                            )
                        else:
                            conversation_col, delete_col = st.columns(
                                [0.84, 0.16], gap="small"
                            )
                            with conversation_col:
                                open_clicked = st.button(
                                    title,
                                    key=history_key,
                                    type=(
                                        "primary"
                                        if session_id == st.session_state.session_id
                                        else "secondary"
                                    ),
                                    help=str(item.get("preview") or title),
                                    use_container_width=True,
                                )
                            with delete_col:
                                if st.button(
                                    "🗑",
                                    key=f"delete-{chat_owner_id}-{session_id}",
                                    help=f"Xóa: {title}",
                                    use_container_width=True,
                                ):
                                    confirm_conversation_deletion(session_id, title)
                    if open_clicked:
                        try:
                            open_conversation(chat_owner_id, session_id)
                            st.rerun()
                        except AuthenticationExpiredError:
                            clear_auth_state()
                            st.session_state.auth_notice = "Phiên đăng nhập đã hết hạn."
                            st.rerun()
                        except Exception:
                            st.error("Không thể mở cuộc trò chuyện này.")

    with st.container(key="sidebar_footer"):
        safe_name = escape(
            str(current_user.get("full_name") or current_user["username"])
        )
        role_label = "Admin" if current_user.get("role") == "admin" else "User"
        st.markdown(
            f"""
            <div class="dh-account">
                <div class="dh-account-name">{safe_name}</div>
                <div class="dh-role-pill">{role_label}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if st.button("Đăng xuất", key="logout", use_container_width=True):
            try:
                authenticated_request("POST", "/api/auth/logout", timeout=5.0)
            except Exception:
                pass
            clear_auth_state()
            st.session_state.auth_notice = "Bạn đã đăng xuất."
            st.rerun()


if current_user.get("role") == "admin":
    with st.container(key="top_navigation"):
        assistant_nav, admin_nav = st.columns(2, gap="small")
        if assistant_nav.button(
            "Trợ lý",
            key="top-nav-assistant",
            type=(
                "primary"
                if st.session_state.current_view == "chat"
                else "secondary"
            ),
            use_container_width=True,
        ):
            st.session_state.current_view = "chat"
            st.rerun()
        if admin_nav.button(
            "Quản trị",
            key="top-nav-admin",
            type=(
                "primary"
                if st.session_state.current_view == "admin"
                else "secondary"
            ),
            use_container_width=True,
        ):
            st.session_state.current_view = "admin"
            st.rerun()


if st.session_state.get("current_view") == "admin":
    render_admin_dashboard()
    st.stop()

post_auth_notice = st.session_state.pop("auth_notice", None)
if post_auth_notice:
    st.success(post_auth_notice)


safe_chat_owner_name = escape(
    str(chat_owner.get("full_name") or chat_owner.get("username") or "User")
)
page_caption = (
    f"Bạn đang xem lịch sử hội thoại của {safe_chat_owner_name}. Không thể gửi hoặc xóa nội dung."
    if read_only_chat
    else "Hỏi bằng tiếng Việt, nhận câu trả lời từ dữ liệu đã được quản trị."
)
page_badge = "Chế độ chỉ đọc" if read_only_chat else "Dữ liệu chỉ đọc"

st.markdown(
    f"""
    <div class="dh-page-header">
        <div>
            <div class="dh-page-kicker">DH Media Intelligence</div>
            <h1 class="dh-page-title">Trợ lý dữ liệu</h1>
            <div class="dh-page-caption">{page_caption}</div>
        </div>
        <div class="dh-readonly">{page_badge}</div>
    </div>
    """,
    unsafe_allow_html=True,
)


if not st.session_state.messages:
    if read_only_chat:
        st.markdown(
            f"""
            <div class="dh-welcome">
                <h2>Chưa chọn cuộc trò chuyện</h2>
                <p>Chọn một mục trong lịch sử bên trái để xem nội dung của {safe_chat_owner_name}. Nếu danh sách trống, user này chưa từng trò chuyện.</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            """
            <div class="dh-welcome">
                <h2>Hôm nay bạn muốn khám phá điều gì?</h2>
                <p>Tôi có thể hỗ trợ phân tích hiệu suất dự án, doanh thu, lượt xem, mức sử dụng tài nguyên và định nghĩa KPI của DH Media.</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        starter_columns = st.columns(2)
        for index, item in enumerate(STARTER_QUESTIONS):
            with starter_columns[index % 2]:
                if st.button(item, key=f"starter-{index}", use_container_width=True):
                    st.session_state.pending_question = item


for message_index, message in enumerate(st.session_state.messages):
    with st.chat_message(message["role"]):
        st.markdown(message["content"])
        if message["role"] == "assistant":
            render_result(
                message.get("result"),
                message.get("message_id", f"history-{message_index}"),
            )
            if message.get("suggestions"):
                st.caption("Gợi ý: " + " · ".join(message["suggestions"]))
            traces = message.get("traces") or []
            if traces:
                with st.expander("Trace kỹ thuật"):
                    st.json(traces)


prompt = st.chat_input(
    (
        "Chế độ chỉ đọc — chọn lại tài khoản admin để đặt câu hỏi"
        if read_only_chat
        else "Hỏi về doanh thu, lượt xem, dự án hoặc KPI…"
    ),
    disabled=read_only_chat,
    key=f"chat-input-{chat_owner_id}",
)
if st.session_state.pending_question and not read_only_chat:
    prompt = st.session_state.pending_question
    st.session_state.pending_question = None


if prompt and not read_only_chat:
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)
    with st.chat_message("assistant"):
        message_id = uuid.uuid4().hex
        try:
            with st.spinner("Đang phân tích dữ liệu DH Media…"):
                payload = call_api(prompt)
            st.markdown(payload["answer"])
            render_result(payload.get("result"), message_id)
            if payload.get("suggestions"):
                st.caption("Gợi ý: " + " · ".join(payload["suggestions"]))
            if payload.get("traces"):
                with st.expander("Trace kỹ thuật"):
                    st.json(payload["traces"])
            st.session_state.messages.append(
                {
                    "role": "assistant",
                    "message_id": message_id,
                    "content": payload["answer"],
                    "result": payload.get("result"),
                    "traces": payload.get("traces", []),
                    "suggestions": payload.get("suggestions", []),
                }
            )
            st.rerun()
        except AuthenticationExpiredError:
            st.session_state.resume_question = prompt
            clear_auth_state(keep_resume_question=True)
            st.session_state.auth_notice = "Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại."
            st.rerun()
        except httpx.HTTPStatusError as exc:
            st.error(response_detail(exc.response))
        except Exception:
            st.error("Không thể kết nối tới hệ thống phân tích. Vui lòng thử lại.")
