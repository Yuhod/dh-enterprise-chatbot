from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
from typing import Any

from .app_store import ApplicationStore
from .config import settings
from .models import USERNAME_PATTERN, is_valid_gmail


SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 64


class InvalidCredentialsError(ValueError):
    pass


class AccountLockedError(ValueError):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("Tài khoản đang tạm khóa do đăng nhập sai nhiều lần.")
        self.retry_after_seconds = max(1, retry_after_seconds)


@dataclass(frozen=True)
class AuthContext:
    user: dict[str, Any]
    raw_token: str

    @property
    def user_id(self) -> str:
        return str(self.user["id"])


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    salt_text = base64.urlsafe_b64encode(salt).decode("ascii").rstrip("=")
    hash_text = base64.urlsafe_b64encode(derived).decode("ascii").rstrip("=")
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt_text}${hash_text}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n_text, r_text, p_text, salt_text, hash_text = encoded.split("$", 5)
        n = int(n_text)
        r = int(r_text)
        p = int(p_text)
        if scheme != "scrypt" or (n, r, p) != (SCRYPT_N, SCRYPT_R, SCRYPT_P):
            return False
        salt = base64.urlsafe_b64decode(salt_text + "=" * (-len(salt_text) % 4))
        expected = base64.urlsafe_b64decode(hash_text + "=" * (-len(hash_text) % 4))
        if len(salt) != 16 or len(expected) != SCRYPT_DKLEN:
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=SCRYPT_DKLEN,
        )
        return hmac.compare_digest(actual, expected)
    except (TypeError, ValueError):
        return False


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


_DUMMY_PASSWORD_HASH = hash_password("not-a-real-account-password")


class AuthService:
    def __init__(self, store: ApplicationStore) -> None:
        self.store = store

    @staticmethod
    def _public_login_user(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "email": row["email"],
            "username": row["username"],
            "full_name": row["full_name"],
            "role": row["role"],
            "is_active": bool(row.get("is_active", True)),
            "must_change_password": bool(row.get("must_change_password", False)),
            "created_at": (
                row["created_at"].isoformat()
                if isinstance(row.get("created_at"), datetime)
                else row.get("created_at")
            ),
            "last_login_at": (
                row["last_login_at"].isoformat()
                if isinstance(row.get("last_login_at"), datetime)
                else row.get("last_login_at")
            ),
        }

    def _issue_session(
        self, user: dict[str, Any], user_agent: str | None
    ) -> tuple[dict[str, Any], str, int]:
        raw_token = secrets.token_urlsafe(48)
        expires_in_seconds = settings.auth_session_ttl_hours * 60 * 60
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in_seconds)
        self.store.create_auth_session(
            token_hash=hash_token(raw_token),
            user_id=str(user["id"]),
            expires_at=expires_at,
            user_agent=user_agent,
        )
        return user, raw_token, expires_in_seconds

    def ensure_initial_admin(self) -> dict[str, Any]:
        existing = self.store.get_admin()
        if existing:
            return existing
        if not is_valid_gmail(settings.admin_email):
            raise RuntimeError("ADMIN_EMAIL must be a valid @gmail.com address.")
        if not USERNAME_PATTERN.fullmatch(settings.admin_username):
            raise RuntimeError("ADMIN_USERNAME is invalid.")
        if len(settings.admin_full_name) < 2:
            raise RuntimeError("ADMIN_FULL_NAME must contain at least 2 characters.")
        password = settings.admin_initial_password
        if (
            len(password) < 10
            or not any(character.isalpha() for character in password)
            or not any(character.isdigit() for character in password)
        ):
            raise RuntimeError(
                "ADMIN_INITIAL_PASSWORD must contain at least 10 characters, "
                "including a letter and a number."
            )
        return self.store.ensure_initial_admin(
            email=settings.admin_email,
            username=settings.admin_username,
            full_name=settings.admin_full_name,
            password_hash=hash_password(password),
        )

    def login(
        self, *, identifier: str, password: str, user_agent: str | None
    ) -> tuple[dict[str, Any], str, int]:
        normalized = identifier.strip().lower()
        row = self.store.get_user_for_login(normalized)
        if row is None:
            verify_password(password, _DUMMY_PASSWORD_HASH)
            raise InvalidCredentialsError("Thông tin đăng nhập không chính xác.")

        now = datetime.now(timezone.utc)
        locked_until = row.get("locked_until")
        if isinstance(locked_until, datetime) and locked_until > now:
            raise AccountLockedError(int((locked_until - now).total_seconds()))
        if isinstance(locked_until, datetime):
            self.store.reset_expired_lock(str(row["id"]))

        if not row.get("is_active") or not verify_password(password, row["password_hash"]):
            failure = self.store.record_failed_login(
                str(row["id"]),
                max_attempts=settings.auth_max_attempts,
                lock_minutes=settings.auth_lock_minutes,
            )
            new_lock = failure.get("locked_until")
            if isinstance(new_lock, datetime) and new_lock > now:
                raise AccountLockedError(int((new_lock - now).total_seconds()))
            raise InvalidCredentialsError("Thông tin đăng nhập không chính xác.")

        self.store.record_successful_login(str(row["id"]))
        user = self._public_login_user(row)
        user["last_login_at"] = now.isoformat()
        return self._issue_session(user, user_agent)

    def authenticate(self, raw_token: str) -> AuthContext:
        if not raw_token or len(raw_token) > 512:
            raise InvalidCredentialsError("Phiên đăng nhập không hợp lệ.")
        user = self.store.get_user_by_token_hash(hash_token(raw_token))
        if user is None:
            raise InvalidCredentialsError("Phiên đăng nhập đã hết hạn hoặc không hợp lệ.")
        return AuthContext(user=user, raw_token=raw_token)

    def change_password(
        self,
        *,
        auth: AuthContext,
        current_password: str,
        new_password: str,
    ) -> dict[str, Any]:
        record = self.store.get_password_record(auth.user_id)
        if not record or not verify_password(current_password, record["password_hash"]):
            raise InvalidCredentialsError("Mật khẩu hiện tại không chính xác.")
        return self.store.change_own_password(
            user_id=auth.user_id,
            password_hash=hash_password(new_password),
            keep_token_hash=hash_token(auth.raw_token),
        )

    def create_managed_user(
        self,
        *,
        actor_user_id: str,
        email: str,
        username: str,
        full_name: str,
        password: str,
    ) -> dict[str, Any]:
        return self.store.admin_create_user(
            actor_user_id=actor_user_id,
            email=email,
            username=username,
            full_name=full_name,
            password_hash=hash_password(password),
        )

    def update_managed_user(
        self,
        *,
        actor_user_id: str,
        user_id: str,
        email: str | None,
        username: str | None,
        full_name: str | None,
        is_active: bool | None,
        password: str | None,
        unlock: bool,
    ) -> dict[str, Any]:
        return self.store.admin_update_user(
            actor_user_id=actor_user_id,
            user_id=user_id,
            email=email,
            username=username,
            full_name=full_name,
            is_active=is_active,
            password_hash=hash_password(password) if password else None,
            unlock=unlock,
        )

    def logout(self, raw_token: str) -> None:
        self.store.delete_auth_session(hash_token(raw_token))
