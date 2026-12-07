from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import time

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool

from . import __version__
from .app_store import (
    ApplicationStore,
    ConversationAccessError,
    DuplicateUserError,
    ProtectedAdminError,
    UserNotFoundError,
)
from .auth import (
    AccountLockedError,
    AuthContext,
    AuthService,
    InvalidCredentialsError,
)
from .config import settings
from .engine import ChatEngine
from .models import (
    AdminCreateUserRequest,
    AdminUpdateUserRequest,
    AuthConfigResponse,
    AuthResponse,
    ChangePasswordRequest,
    ChatRequest,
    ChatResponse,
    LoginRequest,
    RelationshipSaveRequest,
    RelationshipTestRequest,
    UserProfile,
)
from .schema_sync import SchemaSyncError, SchemaSyncService



logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

engine = ChatEngine()
app_store = ApplicationStore()
auth_service = AuthService(app_store)
schema_sync_service = SchemaSyncService(engine.direct_tools.db)
bearer_scheme = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await run_in_threadpool(auth_service.ensure_initial_admin)
    yield


app = FastAPI(
    title="DH Media Data Assistant API",
    version=__version__,
    description=(
        "Authenticated data assistant backed by governed analytics tools and "
        "user-scoped PostgreSQL conversation history."
    ),
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:8501", "http://127.0.0.1:8501"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

def require_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthContext:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Vui lòng đăng nhập để tiếp tục.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return auth_service.authenticate(credentials.credentials)
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def require_ready_auth(auth: AuthContext = Depends(require_auth)) -> AuthContext:
    if auth.user.get("must_change_password"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn cần đổi mật khẩu tạm trước khi tiếp tục.",
        )
    return auth


def require_admin(auth: AuthContext = Depends(require_ready_auth)) -> AuthContext:
    if auth.user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Chức năng này chỉ dành cho quản trị viên.",
        )
    return auth


def _auth_response(user: dict[str, object], token: str, expires_in: int) -> AuthResponse:
    return AuthResponse(
        access_token=token,
        expires_in=expires_in,
        user=UserProfile.model_validate(user),
    )


def _engine_session_id(auth: AuthContext, session_id: str) -> str:
    """Keep in-memory model context isolated even if clients reuse a session id."""
    return f"{auth.user_id}:{session_id}"


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/docs")


@app.get("/health")
def health() -> dict[str, object]:
    try:
        analytics_rows = engine.tools.db.query(
            "SELECT current_database() AS database, current_user AS db_user"
        )
        app_database = app_store.health()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"database unavailable: {exc}") from exc
    response: dict[str, object] = {
        "status": "ok",
        "mode": engine.mode,
        "tool_transport": engine.tool_transport,
        "database": str(analytics_rows[0]["database"]),
        "db_user": str(analytics_rows[0]["db_user"]),
        "app_database": str(app_database["database"]),
        "app_db_user": str(app_database["db_user"]),
    }
    if engine.tool_transport == "mcp":
        try:
            response["mcp_tools"] = len(engine.list_connected_tools())
            response["mcp_status"] = "connected"
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"MCP unavailable: {exc}") from exc
    return response


@app.get("/api/auth/config", response_model=AuthConfigResponse)
def auth_config() -> AuthConfigResponse:
    return AuthConfigResponse()


@app.post("/api/auth/login", response_model=AuthResponse)
def login(payload: LoginRequest, request: Request) -> AuthResponse:
    try:
        user, token, expires_in = auth_service.login(
            identifier=payload.identifier,
            password=payload.password,
            user_agent=request.headers.get("user-agent"),
        )
    except AccountLockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    return _auth_response(user, token, expires_in)


@app.get("/api/auth/me", response_model=UserProfile)
def me(auth: AuthContext = Depends(require_auth)) -> UserProfile:
    return UserProfile.model_validate(auth.user)


@app.post("/api/auth/logout")
def logout(auth: AuthContext = Depends(require_auth)) -> dict[str, str]:
    auth_service.logout(auth.raw_token)
    return {"status": "logged_out"}


@app.post("/api/auth/change-password", response_model=UserProfile)
def change_password(
    payload: ChangePasswordRequest,
    auth: AuthContext = Depends(require_auth),
) -> UserProfile:
    try:
        user = auth_service.change_password(
            auth=auth,
            current_password=payload.current_password,
            new_password=payload.new_password,
        )
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    return UserProfile.model_validate(user)


@app.get("/api/admin/overview")
def admin_overview(auth: AuthContext = Depends(require_admin)) -> dict[str, int]:
    return app_store.admin_overview()


@app.get("/api/admin/activity")
def admin_activity(
    days: int = Query(default=30, ge=7, le=90),
    auth: AuthContext = Depends(require_admin),
) -> dict[str, object]:
    return {"days": days, "activity": app_store.admin_activity(days)}


@app.get("/api/admin/users")
def admin_users(
    query: str = Query(default="", max_length=120),
    account_status: str = Query(default="all", pattern="^(all|active|inactive)$"),
    limit: int = Query(default=200, ge=1, le=500),
    auth: AuthContext = Depends(require_admin),
) -> dict[str, object]:
    return {
        "users": app_store.admin_list_users(
            query=query, status=account_status, limit=limit
        )
    }


@app.get("/api/admin/users/{user_id}/conversations")
def admin_user_conversations(
    user_id: str,
    limit: int = Query(default=100, ge=1, le=200),
    auth: AuthContext = Depends(require_admin),
) -> dict[str, object]:
    """Let the sole administrator inspect a user's conversation index read-only."""
    try:
        target_user = app_store.admin_get_user(user_id)
    except UserNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    return {
        "user": target_user,
        "conversations": app_store.list_conversations(user_id, limit),
        "read_only": True,
    }


@app.get("/api/admin/users/{user_id}/conversations/{session_id}")
def admin_user_conversation(
    user_id: str,
    session_id: str,
    auth: AuthContext = Depends(require_admin),
) -> dict[str, object]:
    """Return one owned transcript without exposing any write operation."""
    try:
        target_user = app_store.admin_get_user(user_id)
        conversation = app_store.get_conversation(user_id, session_id)
    except (UserNotFoundError, ConversationAccessError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy cuộc trò chuyện của người dùng này.",
        ) from exc
    if conversation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy cuộc trò chuyện của người dùng này.",
        )
    return {
        "user": target_user,
        "conversation": conversation,
        "read_only": True,
    }


@app.post(
    "/api/admin/users",
    response_model=UserProfile,
    status_code=status.HTTP_201_CREATED,
)
def admin_create_user(
    payload: AdminCreateUserRequest,
    auth: AuthContext = Depends(require_admin),
) -> UserProfile:
    try:
        user = auth_service.create_managed_user(
            actor_user_id=auth.user_id,
            email=payload.email,
            username=payload.username,
            full_name=payload.full_name,
            password=payload.password,
        )
    except DuplicateUserError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return UserProfile.model_validate(user)


@app.patch("/api/admin/users/{user_id}", response_model=UserProfile)
def admin_update_user(
    user_id: str,
    payload: AdminUpdateUserRequest,
    auth: AuthContext = Depends(require_admin),
) -> UserProfile:
    try:
        user = auth_service.update_managed_user(
            actor_user_id=auth.user_id,
            user_id=user_id,
            email=payload.email,
            username=payload.username,
            full_name=payload.full_name,
            is_active=payload.is_active,
            password=payload.password,
            unlock=payload.unlock,
        )
    except DuplicateUserError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except UserNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProtectedAdminError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return UserProfile.model_validate(user)


@app.delete("/api/admin/users/{user_id}")
def admin_delete_user(
    user_id: str,
    auth: AuthContext = Depends(require_admin),
) -> dict[str, object]:
    try:
        deleted = app_store.admin_delete_user(
            actor_user_id=auth.user_id, user_id=user_id
        )
    except UserNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProtectedAdminError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return {"status": "deleted", "user": deleted}


@app.post("/api/admin/users/{user_id}/revoke-sessions")
def admin_revoke_sessions(
    user_id: str,
    auth: AuthContext = Depends(require_admin),
) -> dict[str, int | str]:
    try:
        revoked = app_store.admin_revoke_sessions(
            actor_user_id=auth.user_id, user_id=user_id
        )
    except UserNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProtectedAdminError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return {"status": "revoked", "revoked_sessions": revoked}


@app.get("/api/admin/audit-log")
def admin_audit_log(
    limit: int = Query(default=100, ge=1, le=500),
    auth: AuthContext = Depends(require_admin),
) -> dict[str, object]:
    return {"events": app_store.admin_audit_log(limit)}


@app.post("/api/admin/schema/scan")
def admin_schema_scan(
    auth: AuthContext = Depends(require_admin),
) -> dict[str, object]:
    try:
        return schema_sync_service.scan_database_schema()
    except SchemaSyncError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@app.get("/api/admin/schema/changes")
def admin_schema_changes(
    auth: AuthContext = Depends(require_admin),
) -> dict[str, object]:
    try:
        return schema_sync_service.get_changes()
    except SchemaSyncError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@app.post("/api/admin/schema/relationship/test")
def admin_schema_relationship_test(
    payload: RelationshipTestRequest,
    auth: AuthContext = Depends(require_admin),
) -> dict[str, object]:
    try:
        return schema_sync_service.test_relationship(**payload.model_dump())
    except SchemaSyncError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@app.post("/api/admin/schema/relationship/save")
def admin_schema_relationship_save(
    payload: RelationshipSaveRequest,
    auth: AuthContext = Depends(require_admin),
) -> dict[str, object]:
    try:
        return schema_sync_service.save_relationship(payload.validation_id)
    except SchemaSyncError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@app.post("/api/admin/schema/apply")
def admin_schema_apply(
    auth: AuthContext = Depends(require_admin),
) -> dict[str, object]:
    try:
        result = schema_sync_service.apply_schema_changes()
        # The same staged files have already passed all runtime loaders. Reload
        # the backend direct tool instance now; the MCP service reloads the same
        # shared metadata automatically before its next governed tool call.
        sessions_invalidated = engine.refresh_metadata_context()
        result["backend_runtime_reloaded"] = True
        result["conversation_contexts_invalidated"] = sessions_invalidated
        result["conversation_context"] = "refresh_on_next_message"
        result["mcp_reload"] = "automatic_on_next_tool_call"
        return result
    except SchemaSyncError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc



@app.post("/api/chat", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    auth: AuthContext = Depends(require_ready_auth),
) -> ChatResponse:
    started = time.perf_counter()
    engine_session_id = _engine_session_id(auth, request.session_id)
    try:
        history = await run_in_threadpool(
            app_store.get_conversation, auth.user_id, request.session_id
        )
        if history:
            engine.restore(engine_session_id, history["messages"])
        response = await run_in_threadpool(engine.chat, request.question, engine_session_id)
        response.session_id = request.session_id
        duration_ms = round((time.perf_counter() - started) * 1000)
        result = response.result
        engine.tools.db.log(
            user_id=auth.user_id,
            question=request.question,
            tool_name=result.tool if result else None,
            status="success",
            duration_ms=duration_ms,
            row_count=len(result.rows) if result else 0,
            generated_sql=result.sql if result else None,
        )
        if not settings.show_sql:
            if response.result:
                response.result.sql = None
            for trace in response.traces:
                trace.sql = None
        await run_in_threadpool(
            app_store.append_exchange,
            user_id=auth.user_id,
            session_id=request.session_id,
            question=request.question,
            response=response.model_dump(mode="json"),
            metadata_version=response.metadata_version,
        )
        return response
    except ConversationAccessError as exc:
        raise HTTPException(status_code=404, detail="Không tìm thấy cuộc trò chuyện.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        duration_ms = round((time.perf_counter() - started) * 1000)
        engine.tools.db.log(
            user_id=auth.user_id,
            question=request.question,
            tool_name=None,
            status="error",
            duration_ms=duration_ms,
            row_count=0,
            error_message=str(exc)[:1000],
        )
        raise HTTPException(
            status_code=500,
            detail="Không thể xử lý câu hỏi; kiểm tra log backend.",
        ) from exc


@app.delete("/api/sessions/{session_id}")
def reset_session(
    session_id: str,
    auth: AuthContext = Depends(require_ready_auth),
) -> dict[str, str]:
    try:
        conversation = app_store.get_conversation(auth.user_id, session_id)
    except ConversationAccessError as exc:
        raise HTTPException(status_code=404, detail="Không tìm thấy cuộc trò chuyện.") from exc
    if conversation is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy cuộc trò chuyện.")
    engine.reset(_engine_session_id(auth, session_id))
    return {"status": "reset", "session_id": session_id}


@app.get("/api/conversations")
def list_conversations(
    limit: int = Query(default=100, ge=1, le=200),
    auth: AuthContext = Depends(require_ready_auth),
) -> dict[str, object]:
    return {"conversations": app_store.list_conversations(auth.user_id, limit)}


@app.get("/api/conversations/{session_id}")
def get_conversation(
    session_id: str,
    auth: AuthContext = Depends(require_ready_auth),
) -> dict[str, object]:
    try:
        conversation = app_store.get_conversation(auth.user_id, session_id)
    except ConversationAccessError as exc:
        raise HTTPException(status_code=404, detail="Không tìm thấy cuộc trò chuyện.") from exc
    if conversation is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy cuộc trò chuyện.")
    return conversation


@app.delete("/api/conversations/{session_id}")
def delete_conversation(
    session_id: str,
    auth: AuthContext = Depends(require_ready_auth),
) -> dict[str, object]:
    try:
        deleted = app_store.delete_conversation(auth.user_id, session_id)
    except ConversationAccessError as exc:
        raise HTTPException(status_code=404, detail="Không tìm thấy cuộc trò chuyện.") from exc
    if deleted:
        engine.reset(_engine_session_id(auth, session_id))
    return {"status": "deleted" if deleted else "not_found", "session_id": session_id}


@app.get("/api/tools")
def tools(auth: AuthContext = Depends(require_ready_auth)) -> dict[str, object]:
    try:
        definitions = engine.list_connected_tools()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Cannot list MCP tools: {exc}") from exc
    return {
        "mode": engine.mode,
        "tool_transport": engine.tool_transport,
        "tools": definitions,
        "requested_by": auth.user_id,
    }
