from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import patch

from app.auth import (
    AccountLockedError,
    AuthService,
    InvalidCredentialsError,
    hash_password,
    hash_token,
    verify_password,
)
from app.models import (
    AdminCreateUserRequest,
    AdminUpdateUserRequest,
    ChangePasswordRequest,
    ChatRequest,
)


class FakeApplicationStore:
    def __init__(self) -> None:
        self.users: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}

    def create_user(
        self,
        *,
        email: str,
        username: str,
        full_name: str,
        password_hash: str,
        role: str = "user",
        must_change_password: bool = False,
    ) -> dict:
        now = datetime.now(timezone.utc)
        row = {
            "id": str(uuid.uuid4()),
            "email": email,
            "username": username,
            "full_name": full_name,
            "password_hash": password_hash,
            "role": role,
            "is_active": True,
            "must_change_password": must_change_password,
            "failed_login_count": 0,
            "locked_until": None,
            "created_at": now,
            "last_login_at": None,
        }
        self.users[row["id"]] = row
        return self._public(row)

    @staticmethod
    def _public(row: dict) -> dict:
        return {
            key: row.get(key)
            for key in (
                "id",
                "email",
                "username",
                "full_name",
                "role",
                "is_active",
                "must_change_password",
                "created_at",
                "last_login_at",
            )
        }

    def get_admin(self) -> dict | None:
        for row in self.users.values():
            if row["role"] == "admin":
                return self._public(row)
        return None

    def ensure_initial_admin(
        self, *, email: str, username: str, full_name: str, password_hash: str
    ) -> dict:
        existing = self.get_admin()
        if existing:
            return existing
        return self.create_user(
            email=email,
            username=username,
            full_name=full_name,
            password_hash=password_hash,
            role="admin",
            must_change_password=True,
        )

    def get_user_for_login(self, identifier: str) -> dict | None:
        for row in self.users.values():
            if identifier in {row["email"], row["username"]}:
                return dict(row)
        return None

    def reset_expired_lock(self, user_id: str) -> None:
        row = self.users[user_id]
        row["failed_login_count"] = 0
        row["locked_until"] = None

    def record_failed_login(
        self, user_id: str, *, max_attempts: int, lock_minutes: int
    ) -> dict:
        row = self.users[user_id]
        row["failed_login_count"] += 1
        if row["failed_login_count"] >= max_attempts:
            row["locked_until"] = datetime.now(timezone.utc) + timedelta(
                minutes=lock_minutes
            )
        return {
            "failed_login_count": row["failed_login_count"],
            "locked_until": row["locked_until"],
        }

    def record_successful_login(self, user_id: str) -> None:
        row = self.users[user_id]
        row["failed_login_count"] = 0
        row["locked_until"] = None
        row["last_login_at"] = datetime.now(timezone.utc)

    def create_auth_session(
        self,
        *,
        token_hash: str,
        user_id: str,
        expires_at: datetime,
        user_agent: str | None,
    ) -> None:
        self.sessions[token_hash] = {
            "user_id": user_id,
            "expires_at": expires_at,
            "user_agent": user_agent,
        }

    def get_user_by_token_hash(self, token_hash_value: str) -> dict | None:
        session = self.sessions.get(token_hash_value)
        if not session or session["expires_at"] <= datetime.now(timezone.utc):
            return None
        row = self.users[session["user_id"]]
        return self._public(row) if row["is_active"] else None

    def delete_auth_session(self, token_hash_value: str) -> None:
        self.sessions.pop(token_hash_value, None)

    def get_password_record(self, user_id: str) -> dict | None:
        row = self.users.get(user_id)
        return dict(row) if row else None

    def change_own_password(
        self, *, user_id: str, password_hash: str, keep_token_hash: str
    ) -> dict:
        row = self.users[user_id]
        row["password_hash"] = password_hash
        row["must_change_password"] = False
        self.sessions = {
            key: value
            for key, value in self.sessions.items()
            if value["user_id"] != user_id or key == keep_token_hash
        }
        return self._public(row)

    def admin_create_user(
        self,
        *,
        actor_user_id: str,
        email: str,
        username: str,
        full_name: str,
        password_hash: str,
    ) -> dict:
        return self.create_user(
            email=email,
            username=username,
            full_name=full_name,
            password_hash=password_hash,
            must_change_password=True,
        )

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
    ) -> dict:
        row = self.users[user_id]
        for key, value in (
            ("email", email),
            ("username", username),
            ("full_name", full_name),
            ("is_active", is_active),
        ):
            if value is not None:
                row[key] = value
        if password_hash:
            row["password_hash"] = password_hash
            row["must_change_password"] = True
        if unlock:
            row["failed_login_count"] = 0
            row["locked_until"] = None
        return self._public(row)


TEST_SETTINGS = SimpleNamespace(
    admin_email="admin.dhmedia@gmail.com",
    admin_username="admin",
    admin_full_name="DH Media Administrator",
    admin_initial_password="TemporaryAdmin2026",
    auth_session_ttl_hours=12,
    auth_max_attempts=3,
    auth_lock_minutes=5,
)


class PasswordTests(unittest.TestCase):
    def test_scrypt_hash_round_trip_and_random_salt(self) -> None:
        first = hash_password("SecurePassword2026")
        second = hash_password("SecurePassword2026")
        self.assertNotEqual(first, second)
        self.assertTrue(verify_password("SecurePassword2026", first))
        self.assertFalse(verify_password("wrong-password", first))

    def test_untrusted_hash_parameters_are_rejected(self) -> None:
        encoded = hash_password("SecurePassword2026")
        self.assertFalse(
            verify_password(
                "SecurePassword2026", encoded.replace("$16384$", "$2$")
            )
        )
        self.assertFalse(verify_password("SecurePassword2026", "not-a-valid-hash"))

    def test_tokens_are_stored_as_sha256_hashes(self) -> None:
        digest = hash_token("raw-secret-token")
        self.assertEqual(len(digest), 64)
        self.assertNotIn("raw-secret-token", digest)


class AuthServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = FakeApplicationStore()
        self.service = AuthService(self.store)  # type: ignore[arg-type]
        self.settings_patch = patch("app.auth.settings", TEST_SETTINGS)
        self.settings_patch.start()

    def tearDown(self) -> None:
        self.settings_patch.stop()

    def _bootstrap_admin(self) -> dict:
        return self.service.ensure_initial_admin()

    def _login_admin(self) -> tuple[dict, str, int]:
        self._bootstrap_admin()
        return self.service.login(
            identifier="admin",
            password=TEST_SETTINGS.admin_initial_password,
            user_agent="unit-test",
        )

    def test_bootstrap_creates_exactly_one_admin(self) -> None:
        first = self._bootstrap_admin()
        second = self._bootstrap_admin()
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["role"], "admin")
        self.assertTrue(first["must_change_password"])
        self.assertEqual(
            sum(user["role"] == "admin" for user in self.store.users.values()), 1
        )

    def test_login_authenticate_change_password_and_logout(self) -> None:
        user, token, expires_in = self._login_admin()
        self.assertEqual(expires_in, 12 * 60 * 60)
        context = self.service.authenticate(token)
        self.assertEqual(context.user_id, user["id"])
        changed = self.service.change_password(
            auth=context,
            current_password=TEST_SETTINGS.admin_initial_password,
            new_password="NewSecurePassword2027",
        )
        self.assertFalse(changed["must_change_password"])
        self.service.logout(token)
        with self.assertRaises(InvalidCredentialsError):
            self.service.authenticate(token)

    def test_failed_logins_temporarily_lock_account(self) -> None:
        self._bootstrap_admin()
        for _ in range(2):
            with self.assertRaises(InvalidCredentialsError):
                self.service.login(identifier="admin", password="wrong", user_agent=None)
        with self.assertRaises(AccountLockedError):
            self.service.login(identifier="admin", password="wrong", user_agent=None)
        with self.assertRaises(AccountLockedError):
            self.service.login(
                identifier="admin",
                password=TEST_SETTINGS.admin_initial_password,
                user_agent=None,
            )

    def test_admin_creates_managed_user_with_temporary_password(self) -> None:
        admin = self._bootstrap_admin()
        user = self.service.create_managed_user(
            actor_user_id=admin["id"],
            email="user.dhmedia@gmail.com",
            username="dh-user",
            full_name="DH User",
            password="TemporaryUser2026",
        )
        self.assertEqual(user["role"], "user")
        self.assertTrue(user["must_change_password"])
        logged_in, _, _ = self.service.login(
            identifier="DH-USER", password="TemporaryUser2026", user_agent=None
        )
        self.assertEqual(logged_in["id"], user["id"])

    def test_public_registration_method_does_not_exist(self) -> None:
        self.assertFalse(hasattr(self.service, "register"))


class RequestValidationTests(unittest.TestCase):
    def test_admin_create_normalizes_identity(self) -> None:
        payload = AdminCreateUserRequest(
            email=" User.DHMedia@Gmail.com ",
            username=" DH.User ",
            full_name="  Nguyễn   Văn A  ",
            password="MatKhau2026",
        )
        self.assertEqual(payload.email, "user.dhmedia@gmail.com")
        self.assertEqual(payload.username, "dh.user")
        self.assertEqual(payload.full_name, "Nguyễn Văn A")

    def test_admin_create_rejects_non_gmail_and_invalid_dots(self) -> None:
        invalid_addresses = [
            "user@dhmedia.vn",
            "user@yahoo.com",
            "user..name@gmail.com",
            ".username@gmail.com",
        ]
        for email in invalid_addresses:
            with self.subTest(email=email), self.assertRaises(ValueError):
                AdminCreateUserRequest(
                    email=email,
                    username="valid-user",
                    full_name="Valid User",
                    password="MatKhau2026",
                )

    def test_admin_update_requires_a_change(self) -> None:
        with self.assertRaises(ValueError):
            AdminUpdateUserRequest()

    def test_change_password_rejects_same_password(self) -> None:
        with self.assertRaises(ValueError):
            ChangePasswordRequest(
                current_password="SamePassword2026",
                new_password="SamePassword2026",
            )

    def test_chat_request_has_no_client_controlled_user_id(self) -> None:
        payload = ChatRequest(question="Doanh thu tháng này?", session_id="demo")
        self.assertEqual(set(payload.model_dump()), {"question", "session_id"})


if __name__ == "__main__":
    unittest.main()
