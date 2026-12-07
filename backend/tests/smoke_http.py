"""Run after Docker Compose is healthy: python -m tests.smoke_http"""

from __future__ import annotations

import json
import os
import secrets
import urllib.error
import urllib.request
import uuid


BASE = os.getenv("DH_SMOKE_BASE_URL", "http://localhost:8000")


def request(
    method: str,
    path: str,
    payload: dict | None = None,
    *,
    token: str | None = None,
    expected_status: int = 200,
) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        BASE + path,
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            status = response.status
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        status = exc.code
        body = json.loads(exc.read().decode("utf-8"))
    assert status == expected_status, (status, body)
    return body


def login(identifier: str, password: str) -> tuple[dict, str]:
    payload = request(
        "POST",
        "/api/auth/login",
        {"identifier": identifier, "password": password},
    )
    return payload["user"], payload["access_token"]


def create_and_prepare_user(admin_token: str, prefix: str) -> tuple[dict, str]:
    suffix = uuid.uuid4().hex[:12]
    gmail_prefix = prefix.replace("-", "")
    temporary_password = f"Temp-{secrets.token_urlsafe(18)}-9"
    permanent_password = f"Final-{secrets.token_urlsafe(18)}-9"
    user = request(
        "POST",
        "/api/admin/users",
        {
            "email": f"{gmail_prefix}.{suffix}@gmail.com",
            "username": f"{prefix}-{suffix}",
            "full_name": f"Smoke {prefix.title()}",
            "password": temporary_password,
        },
        token=admin_token,
        expected_status=201,
    )
    logged_in_user, token = login(user["username"], temporary_password)
    assert logged_in_user["must_change_password"] is True
    changed_user = request(
        "POST",
        "/api/auth/change-password",
        {
            "current_password": temporary_password,
            "new_password": permanent_password,
        },
        token=token,
    )
    assert changed_user["must_change_password"] is False
    return changed_user, token


admin_identifier = os.getenv("DH_SMOKE_ADMIN_IDENTIFIER", os.getenv("ADMIN_USERNAME", "admin"))
admin_password = os.getenv("DH_SMOKE_ADMIN_PASSWORD", "")
if not admin_password:
    raise SystemExit(
        "Set DH_SMOKE_ADMIN_PASSWORD to the administrator's current password before running."
    )

health = request("GET", "/health")
assert health["status"] == "ok"
assert health["db_user"] == "dh_demo_reader"
assert health["app_database"] == "dh_app"
request(
    "POST",
    "/api/auth/register",
    {
        "email": "blocked@smoke.local",
        "username": "blocked-smoke",
        "full_name": "Blocked Smoke",
        "password": "BlockedPassword2026",
    },
    expected_status=404,
)

admin_user, admin_token = login(admin_identifier, admin_password)
if admin_user["role"] != "admin":
    raise SystemExit("DH_SMOKE_ADMIN_IDENTIFIER is not an administrator.")
if admin_user["must_change_password"]:
    raise SystemExit("The administrator must change the temporary password in the web UI first.")

created_user_ids: list[str] = []
try:
    first_user, first_token = create_and_prepare_user(admin_token, "smoke-a")
    created_user_ids.append(first_user["id"])
    second_user, second_token = create_and_prepare_user(admin_token, "smoke-b")
    created_user_ids.append(second_user["id"])

    session = f"smoke-{uuid.uuid4()}"
    questions = [
        "ROI được định nghĩa như thế nào?",
        "Xu hướng doanh thu Deep House",
        "Tháng nào cao nhất?",
        "Cho tôi top 5 tài nguyên trong tháng đó",
        "Xóa dữ liệu doanh thu tháng 8",
    ]
    for question in questions:
        result = request(
            "POST",
            "/api/chat",
            {"question": question, "session_id": session},
            token=first_token,
        )
        assert result["answer"]

    first_history = request("GET", "/api/conversations", token=first_token)
    assert session in {item["session_id"] for item in first_history["conversations"]}
    admin_history = request(
        "GET",
        f'/api/admin/users/{first_user["id"]}/conversations',
        token=admin_token,
    )
    assert admin_history["read_only"] is True
    assert session in {
        item["session_id"] for item in admin_history["conversations"]
    }
    admin_transcript = request(
        "GET",
        f'/api/admin/users/{first_user["id"]}/conversations/{session}',
        token=admin_token,
    )
    assert admin_transcript["read_only"] is True
    assert admin_transcript["conversation"]["messages"]
    second_history = request("GET", "/api/conversations", token=second_token)
    assert session not in {item["session_id"] for item in second_history["conversations"]}
    request(
        "GET",
        f'/api/admin/users/{first_user["id"]}/conversations',
        token=second_token,
        expected_status=403,
    )
    request(
        "GET",
        f"/api/conversations/{session}",
        token=second_token,
        expected_status=404,
    )

    overview = request("GET", "/api/admin/overview", token=admin_token)
    assert overview["total_users"] >= 3
    users = request("GET", "/api/admin/users", token=admin_token)["users"]
    assert first_user["id"] in {item["id"] for item in users}

    request("POST", "/api/auth/logout", {}, token=first_token)
    request("GET", "/api/auth/me", token=first_token, expected_status=401)
finally:
    for user_id in reversed(created_user_ids):
        request("DELETE", f"/api/admin/users/{user_id}", token=admin_token)

print(
    "HTTP SMOKE TEST PASSED: admin provisioning, Gmail, read-only inspection, "
    "isolation, cleanup"
)
