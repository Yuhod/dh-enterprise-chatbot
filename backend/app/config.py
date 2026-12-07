from __future__ import annotations

import os
from dataclasses import dataclass


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("APP_NAME", "DH Data Assistant")
    app_env: str = os.getenv("APP_ENV", "demo")
    db_dsn: str = os.getenv(
        "DATABASE_URL",
        "postgresql://dh_demo_reader:dh_demo_reader_2026@localhost:55432/dh_demo",
    )
    app_db_dsn: str = os.getenv(
        "APP_DATABASE_URL",
        "postgresql://dh_app:dh_app_demo_2026@localhost:55432/dh_app",
    )
    ai_provider: str = os.getenv("AI_PROVIDER", "auto").strip().lower()
    openai_api_key: str | None = os.getenv("OPENAI_API_KEY")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-5-mini")
    gemini_api_key: str | None = os.getenv("GEMINI_API_KEY")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    gemini_base_url: str = os.getenv(
        "GEMINI_BASE_URL",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
    )
    show_sql: bool = _as_bool(os.getenv("SHOW_SQL"), True)
    query_timeout_ms: int = int(os.getenv("QUERY_TIMEOUT_MS", "10000"))
    max_rows: int = min(int(os.getenv("MAX_ROWS", "100")), 500)
    tool_transport: str = os.getenv("TOOL_TRANSPORT", "direct").strip().lower()
    mcp_server_url: str = os.getenv("MCP_SERVER_URL", "http://localhost:8001/mcp")
    mcp_call_timeout_seconds: float = float(
        os.getenv("MCP_CALL_TIMEOUT_SECONDS", "20")
    )
    admin_email: str = os.getenv("ADMIN_EMAIL", "admin@gmail.com").strip().lower()
    admin_username: str = os.getenv("ADMIN_USERNAME", "admin").strip().lower()
    admin_full_name: str = os.getenv("ADMIN_FULL_NAME", "DH Media Admin").strip()
    admin_initial_password: str = os.getenv("ADMIN_INITIAL_PASSWORD", "")
    auth_session_ttl_hours: int = max(
        1, min(int(os.getenv("AUTH_SESSION_TTL_HOURS", "168")), 24 * 30)
    )
    auth_max_attempts: int = max(
        3, min(int(os.getenv("AUTH_MAX_ATTEMPTS", "5")), 20)
    )
    auth_lock_minutes: int = max(
        1, min(int(os.getenv("AUTH_LOCK_MINUTES", "15")), 24 * 60)
    )

    @property
    def active_tool_transport(self) -> str:
        if self.tool_transport not in {"direct", "mcp"}:
            raise ValueError("TOOL_TRANSPORT must be 'direct' or 'mcp'")
        return self.tool_transport

    @property
    def active_provider(self) -> str:
        allowed = {"auto", "openai", "gemini"}
        if self.ai_provider not in allowed:
            raise ValueError(
                f"AI_PROVIDER must be one of {sorted(allowed)}, got {self.ai_provider!r}"
            )
        if self.ai_provider == "gemini":
            if not self.gemini_api_key:
                raise ValueError("GEMINI_API_KEY is required when AI_PROVIDER=gemini")
            return "gemini"
        if self.ai_provider == "openai":
            if not self.openai_api_key:
                raise ValueError("OPENAI_API_KEY is required when AI_PROVIDER=openai")
            return "openai"
        if self.gemini_api_key:
            return "gemini"
        if self.openai_api_key:
            return "openai"
        raise ValueError(
            "Cần đặt GEMINI_API_KEY hoặc OPENAI_API_KEY (AI_PROVIDER=auto|gemini|openai)."
        )


settings = Settings()
