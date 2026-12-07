from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime
import json
from typing import Any, Iterator
import uuid

from .config import settings


class DuplicateUserError(ValueError):
    """Raised when an email address or username already exists."""


class ConversationAccessError(PermissionError):
    """Raised when a conversation belongs to a different user."""


class UserNotFoundError(LookupError):
    """Raised when an administrator targets an unknown user."""


class ProtectedAdminError(PermissionError):
    """Raised when an operation would alter or remove the sole administrator."""


def _conversation_title(question: str, max_length: int = 64) -> str:
    title = " ".join(question.split()) or "Cuộc trò chuyện mới"
    if len(title) <= max_length:
        return title
    return title[: max_length - 1].rstrip() + "…"


def _iso(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _public_user(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "email": row["email"],
        "username": row["username"],
        "full_name": row["full_name"],
        "role": row["role"],
        "is_active": bool(row.get("is_active", True)),
        "must_change_password": bool(row.get("must_change_password", False)),
        "created_at": _iso(row.get("created_at")),
        "last_login_at": _iso(row.get("last_login_at")),
    }


class ApplicationStore:
    """Read-write store for accounts, login sessions and chat transcripts."""

    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn or settings.app_db_dsn

    @contextmanager
    def connection(self) -> Iterator[Any]:
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            yield connection

    def health(self) -> dict[str, Any]:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        current_database() AS database,
                        current_user AS db_user,
                        (SELECT COUNT(*) FROM auth.users) AS user_count
                    """
                )
                return dict(cursor.fetchone())

    def create_user(
        self,
        *,
        email: str,
        username: str,
        full_name: str,
        password_hash: str,
        role: str = "user",
        must_change_password: bool = False,
    ) -> dict[str, Any]:
        if role not in {"user", "admin"}:
            raise ValueError("Unsupported user role")
        user_id = uuid.uuid4()
        try:
            with self.connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO auth.users (
                            id, email, username, full_name, password_hash,
                            role, must_change_password
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                        RETURNING id, email, username, full_name, role,
                                  is_active, must_change_password,
                                  created_at, last_login_at
                        """,
                        (
                            user_id,
                            email,
                            username,
                            full_name,
                            password_hash,
                            role,
                            must_change_password,
                        ),
                    )
                    row = dict(cursor.fetchone())
        except Exception as exc:
            if getattr(exc, "sqlstate", None) == "23505":
                raise DuplicateUserError("Email hoặc tên đăng nhập đã được sử dụng.") from exc
            raise
        return _public_user(row)

    def get_admin(self) -> dict[str, Any] | None:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, email, username, full_name, role, is_active,
                           must_change_password, created_at, last_login_at
                    FROM auth.users
                    WHERE role = 'admin'
                    LIMIT 1
                    """
                )
                row = cursor.fetchone()
                return _public_user(dict(row)) if row else None

    def ensure_initial_admin(
        self,
        *,
        email: str,
        username: str,
        full_name: str,
        password_hash: str,
    ) -> dict[str, Any]:
        """Create or promote exactly one bootstrap administrator."""
        try:
            with self.connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_xact_lock(7246032026)")
                    cursor.execute(
                        """
                        SELECT id, email, username, full_name, role, is_active,
                               must_change_password, created_at, last_login_at
                        FROM auth.users
                        WHERE role = 'admin'
                        LIMIT 1
                        FOR UPDATE
                        """
                    )
                    existing_admin = cursor.fetchone()
                    if existing_admin:
                        return _public_user(dict(existing_admin))

                    cursor.execute(
                        """
                        SELECT id
                        FROM auth.users
                        WHERE email = %s OR username = %s
                        FOR UPDATE
                        """,
                        (email, username),
                    )
                    matches = cursor.fetchall()
                    if len(matches) > 1:
                        raise RuntimeError(
                            "ADMIN_EMAIL and ADMIN_USERNAME belong to different existing users."
                        )

                    if matches:
                        admin_id = matches[0]["id"]
                        cursor.execute(
                            """
                            UPDATE auth.users
                            SET email = %s,
                                username = %s,
                                full_name = %s,
                                password_hash = %s,
                                role = 'admin',
                                is_active = true,
                                must_change_password = true,
                                failed_login_count = 0,
                                locked_until = NULL,
                                updated_at = now()
                            WHERE id = %s
                            RETURNING id, email, username, full_name, role,
                                      is_active, must_change_password,
                                      created_at, last_login_at
                            """,
                            (email, username, full_name, password_hash, admin_id),
                        )
                        row = dict(cursor.fetchone())
                        cursor.execute(
                            "DELETE FROM auth.sessions WHERE user_id = %s", (admin_id,)
                        )
                    else:
                        admin_id = uuid.uuid4()
                        cursor.execute(
                            """
                            INSERT INTO auth.users (
                                id, email, username, full_name, password_hash,
                                role, must_change_password
                            ) VALUES (%s, %s, %s, %s, %s, 'admin', true)
                            RETURNING id, email, username, full_name, role,
                                      is_active, must_change_password,
                                      created_at, last_login_at
                            """,
                            (admin_id, email, username, full_name, password_hash),
                        )
                        row = dict(cursor.fetchone())
                    self._insert_audit(
                        cursor,
                        actor_user_id=admin_id,
                        action="bootstrap_admin",
                        target_user_id=admin_id,
                        details={"username": username},
                    )
                    return _public_user(row)
        except Exception as exc:
            if getattr(exc, "sqlstate", None) == "23505":
                raise DuplicateUserError(
                    "Email hoặc tên đăng nhập admin đã được sử dụng."
                ) from exc
            raise

    def get_user_for_login(self, identifier: str) -> dict[str, Any] | None:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, email, username, full_name, role, password_hash,
                           is_active, must_change_password,
                           failed_login_count, locked_until,
                           created_at, last_login_at
                    FROM auth.users
                    WHERE email = %s OR username = %s
                    LIMIT 1
                    """,
                    (identifier, identifier),
                )
                row = cursor.fetchone()
                return dict(row) if row else None

    def reset_expired_lock(self, user_id: str) -> None:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE auth.users
                    SET failed_login_count = 0, locked_until = NULL, updated_at = now()
                    WHERE id = %s AND locked_until IS NOT NULL AND locked_until <= now()
                    """,
                    (user_id,),
                )

    def record_failed_login(
        self, user_id: str, *, max_attempts: int, lock_minutes: int
    ) -> dict[str, Any]:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE auth.users
                    SET failed_login_count = failed_login_count + 1,
                        locked_until = CASE
                            WHEN failed_login_count + 1 >= %s
                            THEN now() + make_interval(mins => %s)
                            ELSE locked_until
                        END,
                        updated_at = now()
                    WHERE id = %s
                    RETURNING failed_login_count, locked_until
                    """,
                    (max_attempts, lock_minutes, user_id),
                )
                return dict(cursor.fetchone())

    def record_successful_login(self, user_id: str) -> None:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE auth.users
                    SET failed_login_count = 0,
                        locked_until = NULL,
                        last_login_at = now(),
                        updated_at = now()
                    WHERE id = %s
                    """,
                    (user_id,),
                )

    def create_auth_session(
        self,
        *,
        token_hash: str,
        user_id: str,
        expires_at: datetime,
        user_agent: str | None,
    ) -> None:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM auth.sessions WHERE expires_at <= now()")
                cursor.execute(
                    """
                    INSERT INTO auth.sessions (
                        token_hash, user_id, expires_at, user_agent
                    ) VALUES (%s, %s, %s, %s)
                    """,
                    (token_hash, user_id, expires_at, (user_agent or "")[:300]),
                )

    def get_user_by_token_hash(self, token_hash: str) -> dict[str, Any] | None:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT u.id, u.email, u.username, u.full_name, u.role,
                           u.is_active, u.must_change_password,
                           u.created_at, u.last_login_at
                    FROM auth.sessions AS s
                    JOIN auth.users AS u ON u.id = s.user_id
                    WHERE s.token_hash = %s
                      AND s.expires_at > now()
                      AND u.is_active = true
                    """,
                    (token_hash,),
                )
                row = cursor.fetchone()
                if not row:
                    return None
                cursor.execute(
                    """
                    UPDATE auth.sessions
                    SET last_seen_at = now()
                    WHERE token_hash = %s
                      AND last_seen_at < now() - interval '5 minutes'
                    """,
                    (token_hash,),
                )
                return _public_user(dict(row))

    def delete_auth_session(self, token_hash: str) -> None:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM auth.sessions WHERE token_hash = %s", (token_hash,)
                )

    @staticmethod
    def _insert_audit(
        cursor: Any,
        *,
        actor_user_id: str | uuid.UUID,
        action: str,
        target_user_id: str | uuid.UUID | None,
        details: dict[str, Any] | None = None,
    ) -> None:
        from psycopg.types.json import Jsonb

        cursor.execute(
            """
            INSERT INTO auth.admin_audit_log (
                actor_user_id, action, target_user_id, details
            ) VALUES (%s, %s, %s, %s)
            """,
            (actor_user_id, action, target_user_id, Jsonb(details or {})),
        )

    def get_password_record(self, user_id: str) -> dict[str, Any] | None:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, password_hash, is_active, must_change_password
                    FROM auth.users
                    WHERE id = %s
                    """,
                    (user_id,),
                )
                row = cursor.fetchone()
                return dict(row) if row else None

    def change_own_password(
        self,
        *,
        user_id: str,
        password_hash: str,
        keep_token_hash: str,
    ) -> dict[str, Any]:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE auth.users
                    SET password_hash = %s,
                        must_change_password = false,
                        failed_login_count = 0,
                        locked_until = NULL,
                        updated_at = now()
                    WHERE id = %s AND is_active = true
                    RETURNING id, email, username, full_name, role, is_active,
                              must_change_password, created_at, last_login_at
                    """,
                    (password_hash, user_id),
                )
                row = cursor.fetchone()
                if not row:
                    raise UserNotFoundError("Không tìm thấy tài khoản đang hoạt động.")
                cursor.execute(
                    """
                    DELETE FROM auth.sessions
                    WHERE user_id = %s AND token_hash <> %s
                    """,
                    (user_id, keep_token_hash),
                )
                self._insert_audit(
                    cursor,
                    actor_user_id=user_id,
                    action="change_own_password",
                    target_user_id=user_id,
                )
                return _public_user(dict(row))

    def admin_overview(self) -> dict[str, int]:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        (SELECT COUNT(*) FROM auth.users) AS total_users,
                        (SELECT COUNT(*) FROM auth.users WHERE is_active) AS active_users,
                        (SELECT COUNT(*) FROM auth.users WHERE NOT is_active) AS inactive_users,
                        (
                            SELECT COUNT(*) FROM auth.sessions
                            WHERE expires_at > now()
                        ) AS active_sessions,
                        (SELECT COUNT(*) FROM chat.conversations) AS conversations,
                        (
                            SELECT COUNT(*) FROM chat.messages
                            WHERE role = 'user'
                              AND created_at >= now() - interval '7 days'
                        ) AS questions_7d,
                        (
                            SELECT COUNT(DISTINCT c.user_id)
                            FROM chat.messages AS m
                            JOIN chat.conversations AS c
                              ON c.id = m.conversation_id
                            WHERE m.role = 'user'
                              AND m.created_at >= now() - interval '7 days'
                        ) AS active_chat_users_7d
                    """
                )
                row = dict(cursor.fetchone())
                return {key: int(value or 0) for key, value in row.items()}

    def admin_activity(self, days: int = 30) -> list[dict[str, Any]]:
        safe_days = max(7, min(days, 90))
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    WITH dates AS (
                        SELECT generate_series(
                            current_date - (%s::integer - 1),
                            current_date,
                            interval '1 day'
                        ) AS day
                    )
                    SELECT
                        d.day::date AS date,
                        COUNT(m.id) FILTER (WHERE m.role = 'user') AS questions,
                        COUNT(DISTINCT c.user_id)
                            FILTER (WHERE m.role = 'user') AS active_users,
                        COUNT(DISTINCT c.id)
                            FILTER (WHERE m.role = 'user') AS conversations
                    FROM dates AS d
                    LEFT JOIN chat.messages AS m
                      ON m.created_at >= d.day
                     AND m.created_at < d.day + interval '1 day'
                    LEFT JOIN chat.conversations AS c
                      ON c.id = m.conversation_id
                    GROUP BY d.day
                    ORDER BY d.day
                    """,
                    (safe_days,),
                )
                rows = cursor.fetchall()
        return [
            {
                "date": _iso(row["date"]),
                "questions": int(row["questions"] or 0),
                "active_users": int(row["active_users"] or 0),
                "conversations": int(row["conversations"] or 0),
            }
            for row in rows
        ]

    def admin_get_user(self, user_id: str) -> dict[str, Any]:
        """Resolve an account before an administrator reads its chat history."""
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, email, username, full_name, role, is_active,
                           must_change_password, created_at, last_login_at
                    FROM auth.users
                    WHERE id = %s
                    """,
                    (user_id,),
                )
                row = cursor.fetchone()
        if not row:
            raise UserNotFoundError("Không tìm thấy người dùng.")
        return _public_user(dict(row))

    def admin_list_users(
        self,
        *,
        query: str = "",
        status: str = "all",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        normalized_query = query.strip()
        normalized_status = status if status in {"all", "active", "inactive"} else "all"
        safe_limit = max(1, min(limit, 500))
        pattern = f"%{normalized_query}%"
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        u.id, u.email, u.username, u.full_name, u.role,
                        u.is_active, u.must_change_password,
                        u.failed_login_count, u.locked_until,
                        u.created_at, u.last_login_at,
                        (u.locked_until IS NOT NULL AND u.locked_until > now()) AS is_locked,
                        (
                            SELECT COUNT(*) FROM auth.sessions AS s
                            WHERE s.user_id = u.id AND s.expires_at > now()
                        ) AS active_session_count,
                        (
                            SELECT COUNT(*) FROM chat.conversations AS c
                            WHERE c.user_id = u.id
                        ) AS conversation_count,
                        (
                            SELECT COUNT(*)
                            FROM chat.messages AS m
                            JOIN chat.conversations AS c
                              ON c.id = m.conversation_id
                            WHERE c.user_id = u.id AND m.role = 'user'
                        ) AS question_count,
                        (
                            SELECT MAX(c.updated_at) FROM chat.conversations AS c
                            WHERE c.user_id = u.id
                        ) AS last_activity_at
                    FROM auth.users AS u
                    WHERE (
                        %s = '' OR u.email ILIKE %s OR u.username ILIKE %s
                        OR u.full_name ILIKE %s
                    )
                      AND (
                        %s = 'all'
                        OR (%s = 'active' AND u.is_active)
                        OR (%s = 'inactive' AND NOT u.is_active)
                      )
                    ORDER BY (u.role = 'admin') DESC, u.created_at DESC
                    LIMIT %s
                    """,
                    (
                        normalized_query,
                        pattern,
                        pattern,
                        pattern,
                        normalized_status,
                        normalized_status,
                        normalized_status,
                        safe_limit,
                    ),
                )
                rows = cursor.fetchall()

        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["id"] = str(item["id"])
            for key in ("created_at", "last_login_at", "locked_until", "last_activity_at"):
                item[key] = _iso(item.get(key))
            for key in ("active_session_count", "conversation_count", "question_count"):
                item[key] = int(item.get(key) or 0)
            result.append(item)
        return result

    def admin_create_user(
        self,
        *,
        actor_user_id: str,
        email: str,
        username: str,
        full_name: str,
        password_hash: str,
    ) -> dict[str, Any]:
        user_id = uuid.uuid4()
        try:
            with self.connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO auth.users (
                            id, email, username, full_name, password_hash,
                            role, must_change_password
                        ) VALUES (%s, %s, %s, %s, %s, 'user', true)
                        RETURNING id, email, username, full_name, role, is_active,
                                  must_change_password, created_at, last_login_at
                        """,
                        (user_id, email, username, full_name, password_hash),
                    )
                    row = dict(cursor.fetchone())
                    self._insert_audit(
                        cursor,
                        actor_user_id=actor_user_id,
                        action="create_user",
                        target_user_id=user_id,
                        details={"email": email, "username": username},
                    )
                    return _public_user(row)
        except Exception as exc:
            if getattr(exc, "sqlstate", None) == "23505":
                raise DuplicateUserError("Email hoặc tên đăng nhập đã được sử dụng.") from exc
            raise

    def admin_update_user(
        self,
        *,
        actor_user_id: str,
        user_id: str,
        email: str | None,
        username: str | None,
        full_name: str | None,
        is_active: bool | None,
        password_hash: str | None,
        unlock: bool,
    ) -> dict[str, Any]:
        try:
            with self.connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT id, role, username
                        FROM auth.users
                        WHERE id = %s
                        FOR UPDATE
                        """,
                        (user_id,),
                    )
                    target = cursor.fetchone()
                    if not target:
                        raise UserNotFoundError("Không tìm thấy người dùng.")
                    if target["role"] == "admin":
                        raise ProtectedAdminError(
                            "Tài khoản admin duy nhất không thể sửa từ trang quản lý user."
                        )

                    assignments: list[str] = []
                    values: list[Any] = []
                    changed_fields: list[str] = []
                    for column, value in (
                        ("email", email),
                        ("username", username),
                        ("full_name", full_name),
                        ("is_active", is_active),
                    ):
                        if value is not None:
                            assignments.append(f"{column} = %s")
                            values.append(value)
                            changed_fields.append(column)
                    if password_hash is not None:
                        assignments.extend(
                            ["password_hash = %s", "must_change_password = true"]
                        )
                        values.append(password_hash)
                        changed_fields.append("password_reset")
                    if unlock:
                        assignments.extend(
                            ["failed_login_count = 0", "locked_until = NULL"]
                        )
                        changed_fields.append("unlock")
                    assignments.append("updated_at = now()")
                    values.append(user_id)
                    cursor.execute(
                        """
                        UPDATE auth.users
                        SET """
                        + ", ".join(assignments)
                        + """
                        WHERE id = %s
                        RETURNING id, email, username, full_name, role, is_active,
                                  must_change_password, created_at, last_login_at
                        """,
                        tuple(values),
                    )
                    row = dict(cursor.fetchone())
                    if is_active is False or password_hash is not None:
                        cursor.execute(
                            "DELETE FROM auth.sessions WHERE user_id = %s", (user_id,)
                        )
                    self._insert_audit(
                        cursor,
                        actor_user_id=actor_user_id,
                        action="update_user",
                        target_user_id=user_id,
                        details={"changed_fields": changed_fields},
                    )
                    return _public_user(row)
        except Exception as exc:
            if getattr(exc, "sqlstate", None) == "23505":
                raise DuplicateUserError("Email hoặc tên đăng nhập đã được sử dụng.") from exc
            raise

    def admin_delete_user(self, *, actor_user_id: str, user_id: str) -> dict[str, Any]:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, role, email, username
                    FROM auth.users
                    WHERE id = %s
                    FOR UPDATE
                    """,
                    (user_id,),
                )
                target = cursor.fetchone()
                if not target:
                    raise UserNotFoundError("Không tìm thấy người dùng.")
                if target["role"] == "admin":
                    raise ProtectedAdminError("Không thể xóa tài khoản admin duy nhất.")
                self._insert_audit(
                    cursor,
                    actor_user_id=actor_user_id,
                    action="delete_user",
                    target_user_id=user_id,
                    details={"email": target["email"], "username": target["username"]},
                )
                cursor.execute("DELETE FROM auth.users WHERE id = %s", (user_id,))
                return {"id": str(target["id"]), "username": target["username"]}

    def admin_revoke_sessions(
        self, *, actor_user_id: str, user_id: str
    ) -> int:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT role FROM auth.users WHERE id = %s FOR UPDATE", (user_id,)
                )
                target = cursor.fetchone()
                if not target:
                    raise UserNotFoundError("Không tìm thấy người dùng.")
                if target["role"] == "admin":
                    raise ProtectedAdminError(
                        "Không thể thu hồi phiên admin từ trang quản lý user."
                    )
                cursor.execute("DELETE FROM auth.sessions WHERE user_id = %s", (user_id,))
                revoked = int(cursor.rowcount)
                self._insert_audit(
                    cursor,
                    actor_user_id=actor_user_id,
                    action="revoke_sessions",
                    target_user_id=user_id,
                    details={"revoked_sessions": revoked},
                )
                return revoked

    def admin_audit_log(self, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(limit, 500))
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT l.id, l.action, l.target_user_id, l.details, l.created_at,
                           actor.username AS actor_username
                    FROM auth.admin_audit_log AS l
                    LEFT JOIN auth.users AS actor ON actor.id = l.actor_user_id
                    WHERE l.target_user_id IS DISTINCT FROM l.actor_user_id
                    ORDER BY l.id DESC
                    LIMIT %s
                    """,
                    (safe_limit,),
                )
                rows = cursor.fetchall()
        return [
            {
                "id": int(row["id"]),
                "action": row["action"],
                "target_user_id": (
                    str(row["target_user_id"]) if row["target_user_id"] else None
                ),
                "details": row["details"] or {},
                "created_at": _iso(row["created_at"]),
                "actor_username": row["actor_username"] or "system",
            }
            for row in rows
        ]

    @staticmethod
    def _assert_conversation_owner(
        cursor: Any, session_id: str, user_id: str, *, for_update: bool = False
    ) -> dict[str, Any] | None:
        suffix = " FOR UPDATE" if for_update else ""
        cursor.execute(
            """
            SELECT id, user_id, title, created_at, updated_at
            FROM chat.conversations
            WHERE id = %s
            """
            + suffix,
            (session_id,),
        )
        row = cursor.fetchone()
        if row is not None and str(row["user_id"]) != str(user_id):
            raise ConversationAccessError("Conversation is not owned by this user")
        return dict(row) if row else None

    def list_conversations(self, user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(limit, 200))
        with self.connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        c.id AS session_id,
                        c.title,
                        c.created_at,
                        c.updated_at,
                        COUNT(m.id) AS message_count,
                        COALESCE(
                            (
                                SELECT left(recent.content, 160)
                                FROM chat.messages AS recent
                                WHERE recent.conversation_id = c.id
                                ORDER BY recent.id DESC
                                LIMIT 1
                            ),
                            ''
                        ) AS preview
                    FROM chat.conversations AS c
                    LEFT JOIN chat.messages AS m ON m.conversation_id = c.id
                    WHERE c.user_id = %s
                    GROUP BY c.id
                    ORDER BY c.updated_at DESC
                    LIMIT %s
                    """,
                    (user_id, safe_limit),
                )
                rows = cursor.fetchall()
        return [
            {
                **dict(row),
                "session_id": str(row["session_id"]),
                "created_at": _iso(row["created_at"]),
                "updated_at": _iso(row["updated_at"]),
            }
            for row in rows
        ]

    def get_conversation(self, user_id: str, session_id: str) -> dict[str, Any] | None:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                conversation = self._assert_conversation_owner(
                    cursor, session_id, user_id
                )
                if conversation is None:
                    return None
                cursor.execute(
                    """
                    SELECT id, role, content, payload, created_at
                    FROM chat.messages
                    WHERE conversation_id = %s
                    ORDER BY id
                    """,
                    (session_id,),
                )
                rows = cursor.fetchall()

        messages: list[dict[str, Any]] = []
        for row in rows:
            message: dict[str, Any] = {
                "message_id": str(row["id"]),
                "role": row["role"],
                "content": row["content"],
                "created_at": _iso(row["created_at"]),
            }
            payload = row.get("payload")
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except json.JSONDecodeError:
                    payload = None
            if isinstance(payload, dict):
                message.update(payload)
            messages.append(message)

        return {
            "session_id": str(conversation["id"]),
            "title": conversation["title"],
            "created_at": _iso(conversation["created_at"]),
            "updated_at": _iso(conversation["updated_at"]),
            "messages": messages,
        }

    def append_exchange(
        self,
        *,
        user_id: str,
        session_id: str,
        question: str,
        response: dict[str, Any],
        metadata_version: str | None = None,
    ) -> None:
        from psycopg.types.json import Jsonb

        payload = {
            "result": response.get("result"),
            "traces": response.get("traces") or [],
            "suggestions": response.get("suggestions") or [],
            "metadata_version": metadata_version,
        }
        with self.connection() as connection:
            with connection.cursor() as cursor:
                conversation = self._assert_conversation_owner(
                    cursor, session_id, user_id, for_update=True
                )
                if conversation is None:
                    cursor.execute(
                        """
                        INSERT INTO chat.conversations (id, user_id, title)
                        VALUES (%s, %s, %s)
                        """,
                        (session_id, user_id, _conversation_title(question)),
                    )
                cursor.execute(
                    """
                    INSERT INTO chat.messages (conversation_id, role, content)
                    VALUES (%s, 'user', %s)
                    """,
                    (session_id, question),
                )
                cursor.execute(
                    """
                    INSERT INTO chat.messages (
                        conversation_id, role, content, payload
                    ) VALUES (%s, 'assistant', %s, %s)
                    """,
                    (session_id, str(response.get("answer") or ""), Jsonb(payload)),
                )
                cursor.execute(
                    """
                    UPDATE chat.conversations
                    SET updated_at = now()
                    WHERE id = %s
                    """,
                    (session_id,),
                )

    def delete_conversation(self, user_id: str, session_id: str) -> bool:
        with self.connection() as connection:
            with connection.cursor() as cursor:
                conversation = self._assert_conversation_owner(
                    cursor, session_id, user_id, for_update=True
                )
                if conversation is None:
                    return False
                cursor.execute(
                    "DELETE FROM chat.conversations WHERE id = %s", (session_id,)
                )
                return True
