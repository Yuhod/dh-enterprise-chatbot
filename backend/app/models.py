from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


EMAIL_PATTERN = re.compile(
    r"^[a-z0-9](?:[a-z0-9.]{0,62}[a-z0-9])?@gmail\.com$"
)
USERNAME_PATTERN = re.compile(r"^[a-z0-9._-]+$")


def is_valid_gmail(value: str) -> bool:
    normalized = value.strip().lower()
    local_part = normalized.partition("@")[0]
    return bool(EMAIL_PATTERN.fullmatch(normalized)) and ".." not in local_part


def _validate_gmail(value: str) -> str:
    normalized = value.strip().lower()
    if not is_valid_gmail(normalized):
        raise ValueError(
            "Email phải là địa chỉ Gmail hợp lệ, ví dụ: tennguoidung@gmail.com."
        )
    return normalized


def _validate_password_strength(password: str) -> str:
    if not any(character.isalpha() for character in password):
        raise ValueError("Mật khẩu phải có ít nhất một chữ cái.")
    if not any(character.isdigit() for character in password):
        raise ValueError("Mật khẩu phải có ít nhất một chữ số.")
    return password


class AdminCreateUserRequest(BaseModel):
    email: str = Field(min_length=5, max_length=320)
    username: str = Field(min_length=3, max_length=50)
    full_name: str = Field(min_length=2, max_length=120)
    password: str = Field(min_length=10, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return _validate_gmail(value)

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not USERNAME_PATTERN.fullmatch(normalized):
            raise ValueError(
                "Tên đăng nhập chỉ được chứa chữ, số, dấu chấm, gạch ngang hoặc gạch dưới."
            )
        return normalized

    @field_validator("full_name")
    @classmethod
    def normalize_full_name(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if len(normalized) < 2:
            raise ValueError("Họ và tên phải có ít nhất 2 ký tự.")
        return normalized

    @model_validator(mode="after")
    def validate_password_strength(self) -> "AdminCreateUserRequest":
        _validate_password_strength(self.password)
        return self


class AdminUpdateUserRequest(BaseModel):
    email: str | None = Field(default=None, min_length=5, max_length=320)
    username: str | None = Field(default=None, min_length=3, max_length=50)
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=10, max_length=128)
    unlock: bool = False

    @field_validator("email")
    @classmethod
    def normalize_optional_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_gmail(value)

    @field_validator("username")
    @classmethod
    def normalize_optional_username(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if not USERNAME_PATTERN.fullmatch(normalized):
            raise ValueError(
                "Tên đăng nhập chỉ được chứa chữ, số, dấu chấm, gạch ngang hoặc gạch dưới."
            )
        return normalized

    @field_validator("full_name")
    @classmethod
    def normalize_optional_full_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = " ".join(value.split())
        if len(normalized) < 2:
            raise ValueError("Họ và tên phải có ít nhất 2 ký tự.")
        return normalized

    @model_validator(mode="after")
    def validate_update(self) -> "AdminUpdateUserRequest":
        if self.password is not None:
            _validate_password_strength(self.password)
        if not self.unlock and all(
            value is None
            for value in (self.email, self.username, self.full_name, self.is_active, self.password)
        ):
            raise ValueError("Cần có ít nhất một thay đổi.")
        return self


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=10, max_length=128)

    @model_validator(mode="after")
    def validate_new_password(self) -> "ChangePasswordRequest":
        _validate_password_strength(self.new_password)
        if self.current_password == self.new_password:
            raise ValueError("Mật khẩu mới phải khác mật khẩu hiện tại.")
        return self


class LoginRequest(BaseModel):
    identifier: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("identifier")
    @classmethod
    def normalize_identifier(cls, value: str) -> str:
        normalized = value.strip().lower()
        if len(normalized) < 3:
            raise ValueError("Email hoặc tên đăng nhập không hợp lệ.")
        return normalized


class UserProfile(BaseModel):
    id: str
    email: str
    username: str
    full_name: str
    role: Literal["user", "admin"] = "user"
    is_active: bool = True
    must_change_password: bool = False
    created_at: str | None = None
    last_login_at: str | None = None


class AuthResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserProfile


class AuthConfigResponse(BaseModel):
    registration_enabled: Literal[False] = False
    account_creation_mode: Literal["admin_only"] = "admin_only"
    password_min_length: int = 10


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    session_id: str = Field(default="demo", min_length=1, max_length=100)


class QueryFilter(BaseModel):
    field: str
    operator: Literal["eq", "ne", "gte", "lte", "gt", "lt", "contains"]
    value: Any


class MetricFilter(BaseModel):
    metric: str
    operator: Literal["eq", "ne", "gte", "lte", "gt", "lt"]
    value: Any


class QueryOrder(BaseModel):
    field: str
    direction: Literal["asc", "desc"] = "desc"


class QueryPlan(BaseModel):
    """Provider-independent, governed plan produced by the online LLM."""

    source_kind: Literal["mart", "warehouse"]
    source_name: str
    dimensions: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    filters: list[QueryFilter] = Field(default_factory=list)
    metric_filters: list[MetricFilter] = Field(default_factory=list)
    order_by: list[QueryOrder] = Field(default_factory=list)
    limit: int = Field(default=100, ge=1, le=100)
    last_n_months: int | None = Field(default=None, ge=1, le=60)
    exclude_null_dimensions: bool = True


class ChartSpec(BaseModel):
    type: Literal["bar", "line"]
    x: str
    y: list[str]
    title: str
    labels: dict[str, str] = Field(default_factory=dict)
    units: dict[str, str] = Field(default_factory=dict)
    y_axis_mode: Literal["single", "dual"] = "single"


class ToolResult(BaseModel):
    tool: str
    title: str
    source: str
    rows: list[dict[str, Any]] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
    chart: ChartSpec | None = None
    sql: str | None = None
    note: str | None = None
    query_plan: QueryPlan | None = None
    warnings: list[str] = Field(default_factory=list)


class TraceItem(BaseModel):
    tool: str
    source: str
    row_count: int
    duration_ms: int
    sql: str | None = None


class ChatResponse(BaseModel):
    session_id: str
    answer: str
    mode: Literal["openai", "gemini"]
    # The backend persists this with the assistant exchange so restored chats
    # cannot cross a metadata boundary. It is deliberately excluded from the
    # public API contract because clients do not need the internal content hash.
    metadata_version: str | None = Field(default=None, exclude=True)
    tool_transport: Literal["direct", "mcp"] = "direct"
    result: ToolResult | None = None
    traces: list[TraceItem] = Field(default_factory=list)
    clarification_required: bool = False
    suggestions: list[str] = Field(default_factory=list)


class RelationshipTestRequest(BaseModel):
    source_schema: str = Field(min_length=1, max_length=128)
    source_table: str = Field(min_length=1, max_length=128)
    source_column: str = Field(min_length=1, max_length=128)
    target_schema: str = Field(min_length=1, max_length=128)
    target_table: str = Field(min_length=1, max_length=128)
    target_column: str = Field(min_length=1, max_length=128)
    replaces_relationship_id: str | None = Field(default=None, max_length=64)


class RelationshipSaveRequest(BaseModel):
    validation_id: str = Field(min_length=16, max_length=64)
