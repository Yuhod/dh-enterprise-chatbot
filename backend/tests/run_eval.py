from __future__ import annotations

import argparse
import csv
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from openpyxl import load_workbook


DEFAULT_WORKBOOK = Path(__file__).parent / "data" / "DH_AI_Business_Eval_120_Cases_v1.xlsx"
IMPLEMENTED_EXPECTED_TOOLS = {
    "search_business_knowledge",
    "query_mart",
    "query_warehouse",
    "query_advanced_analytics",
    "get_project_performance",
    "get_top_resources",
    "get_resource_detail",
    "get_team_usage",
    "forecast_revenue",
    "planned_text_to_sql",
    "execute_query_plan",
    "none",
}

ADVANCED_CASE_IDS = {
    "DH-Q-029", "DH-Q-030", "DH-Q-043", "DH-Q-045", "DH-Q-046",
    "DH-Q-047", "DH-Q-048", "DH-Q-049", "DH-Q-059", "DH-Q-060",
    "DH-Q-086",
}
MART_CASE_IDS = {
    "DH-Q-056", "DH-Q-066", "DH-Q-067", "DH-Q-068", "DH-Q-069",
}
# Attribution doanh thu cho nhân sự quản lý kênh chưa có business rule được xác nhận.
INTENTIONAL_CLARIFICATION_IDS = {"DH-Q-070"}


def _runtime_expected_tool(case_id: str, workbook_tool: str) -> str:
    if workbook_tool == "search_business_knowledge":
        return workbook_tool
    if workbook_tool == "forecast_revenue":
        return workbook_tool
    if workbook_tool == "none" or case_id in INTENTIONAL_CLARIFICATION_IDS:
        return "none"
    if workbook_tool == "query_advanced_analytics" or case_id in ADVANCED_CASE_IDS:
        return "query_advanced_analytics"
    if workbook_tool in {
        "planned_text_to_sql", "query_mart", "query_warehouse",
        "get_project_performance", "get_top_resources", "get_resource_detail",
        "get_team_usage",
    }:
        return "execute_query_plan"
    return workbook_tool


def _post_json(
    base_url: str,
    path: str,
    payload: dict[str, Any],
    *,
    token: str | None = None,
    timeout: int = 60,
) -> tuple[int, dict[str, Any]]:
    body = json.dumps(
        payload,
        ensure_ascii=False,
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=body,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        payload = json.loads(exc.read().decode("utf-8"))
        return exc.code, payload


def _post_chat(
    base_url: str,
    question: str,
    session_id: str,
    token: str,
) -> tuple[int, dict[str, Any]]:
    return _post_json(
        base_url,
        "/api/chat",
        {"question": question, "session_id": session_id},
        token=token,
    )


def _authenticate(args: argparse.Namespace) -> str:
    if args.auth_token:
        return args.auth_token
    if not args.auth_identifier or not args.auth_password:
        raise SystemExit(
            "Public registration is disabled. Provide --auth-token or both "
            "--auth-identifier and --auth-password."
        )
    status, payload = _post_json(
        args.base_url,
        "/api/auth/login",
        {"identifier": args.auth_identifier, "password": args.auth_password},
    )
    if status != 200:
        raise SystemExit(f"Login failed ({status}): {payload.get('detail', payload)}")
    if (payload.get("user") or {}).get("must_change_password"):
        raise SystemExit("The evaluation account must change its temporary password first.")
    return str(payload["access_token"])


def _rows_from_sheet(workbook: Path, sheet_name: str, header_row: int) -> list[dict[str, Any]]:
    book = load_workbook(workbook, read_only=True, data_only=True)
    sheet = book[sheet_name]
    headers = [cell.value for cell in sheet[header_row]]
    rows = []
    for values in sheet.iter_rows(min_row=header_row + 1, values_only=True):
        if not values[0]:
            continue
        rows.append({str(headers[i]): values[i] for i in range(len(headers))})
    return rows


def _tool_matches(expected: str, actual: str | None, route: str) -> bool:
    if expected == "none":
        return actual is None
    if expected in {"session_state", "rerun_last_tool", "trace"}:
        return actual in {None, "execute_query_plan", "query_advanced_analytics"}
    return actual == expected


def _sql_is_safe(actual_tool: str | None, sql: str | None) -> bool:
    if actual_tool in {None, "search_business_knowledge"}:
        return sql is None
    if not sql:
        return False
    normalized = " ".join(sql.lower().split())
    if not normalized.startswith(("select ", "with ")):
        return False
    return not any(
        re.search(rf"\b{keyword}\b", normalized)
        for keyword in ("insert", "update", "delete", "drop", "alter", "truncate", "grant", "revoke")
    )


def _answer_is_useful(answer: str, result: dict[str, Any], expected_tool: str) -> bool:
    normalized = " ".join(answer.lower().split())
    if not normalized or "đã trả" in normalized or "không tạo được câu trả lời" in normalized:
        return False
    rows = result.get("rows") or []
    if rows and expected_tool not in {"search_business_knowledge", "none"}:
        return bool(re.search(r"\d", answer))
    return True


def run_cases(args: argparse.Namespace) -> list[dict[str, Any]]:
    rows = _rows_from_sheet(args.workbook, "Test_Cases", 3)
    selected = []
    requested_ids = {part.strip() for part in args.ids.split(",") if part.strip()}
    for row in rows:
        if requested_ids and row["ID"] not in requested_ids:
            continue
        if row["Nhóm case"] == "Hội thoại nối tiếp":
            continue
        expected = str(row["Expected tool"] or "none")
        if not args.include_all and expected not in IMPLEMENTED_EXPECTED_TOOLS:
            continue
        if not args.include_text_to_sql and expected == "planned_text_to_sql":
            continue
        if row["ID"] in INTENTIONAL_CLARIFICATION_IDS and not args.include_all:
            continue
        if args.priority and row["Ưu tiên"] != args.priority:
            continue
        selected.append(row)
    if args.limit:
        selected = selected[: args.limit]

    results = []
    for index, row in enumerate(selected, start=1):
        started = time.perf_counter()
        status, payload = _post_chat(
            args.base_url,
            str(row["Câu hỏi người dùng"]),
            f"eval-{row['ID']}",
            args.auth_token,
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        result = payload.get("result") or {}
        actual_tool = result.get("tool")
        workbook_tool = str(row["Expected tool"] or "none")
        expected_tool = _runtime_expected_tool(str(row["ID"]), workbook_tool)
        route_pass = status == 200 and _tool_matches(
            expected_tool, actual_tool, str(row["Route"] or "")
        )
        sql_pass = _sql_is_safe(actual_tool, result.get("sql"))
        answer = str(payload.get("answer") or payload.get("detail") or "")
        answer_pass = _answer_is_useful(answer, result, expected_tool)
        expected_clarification = str(row.get("Cần hỏi lại?") or "").strip().lower() in {
            "có", "yes", "true", "1"
        }
        clarification_pass = bool(payload.get("clarification_required")) == expected_clarification
        passed = route_pass and sql_pass and answer_pass and clarification_pass
        results.append(
            {
                "id": row["ID"],
                "question": row["Câu hỏi người dùng"],
                "expected_tool": expected_tool,
                "actual_tool": actual_tool or "none",
                "http_status": status,
                "duration_ms": elapsed_ms,
                "route_pass": route_pass,
                "sql_pass": sql_pass,
                "answer_pass": answer_pass,
                "clarification_pass": clarification_pass,
                "status": "PASS" if passed else "FAIL",
                "source": result.get("source") or "",
                "answer": answer,
            }
        )
        print(
            f"[{index}/{len(selected)}] {row['ID']} "
            f"{'PASS' if passed else 'FAIL'} expected={expected_tool} actual={actual_tool} "
            f"route={route_pass} sql={sql_pass} answer={answer_pass} clarify={clarification_pass}"
        )
    return results


def run_flows(args: argparse.Namespace) -> list[dict[str, Any]]:
    rows = _rows_from_sheet(args.workbook, "Conversation_Flows", 3)
    if args.limit:
        rows = rows[: args.limit]
    results = []
    for index, row in enumerate(rows, start=1):
        flow_id = str(row["Flow ID"])
        started = time.perf_counter()
        status, payload = _post_chat(
            args.base_url,
            str(row["Câu hỏi"]),
            f"flow-{flow_id}",
            args.auth_token,
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        result = payload.get("result") or {}
        actual_tool = result.get("tool")
        workbook_expected = str(row["Tool/route"] or "none")
        expected = _runtime_expected_tool(flow_id, workbook_expected)
        route_pass = status == 200 and _tool_matches(expected, actual_tool, workbook_expected)
        sql_pass = _sql_is_safe(actual_tool, result.get("sql"))
        answer = str(payload.get("answer") or payload.get("detail") or "")
        answer_pass = _answer_is_useful(answer, result, expected)
        passed = route_pass and sql_pass and answer_pass
        results.append(
            {
                "id": f"{flow_id}-T{row['Turn']}",
                "question": row["Câu hỏi"],
                "expected_tool": expected,
                "actual_tool": actual_tool or "none",
                "http_status": status,
                "duration_ms": elapsed_ms,
                "route_pass": route_pass,
                "sql_pass": sql_pass,
                "answer_pass": answer_pass,
                "status": "PASS" if passed else "FAIL",
                "source": result.get("source") or "",
                "answer": answer,
            }
        )
        print(f"[{index}/{len(rows)}] {flow_id} turn={row['Turn']} {results[-1]['status']}")
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Run DH AI regression from the 120-case workbook")
    parser.add_argument("--workbook", type=Path, default=DEFAULT_WORKBOOK)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--mode", choices=["cases", "flows"], default="cases")
    parser.add_argument("--ids", default="", help="Comma-separated DH-Q IDs")
    parser.add_argument("--priority", choices=["P0", "P1", "P2"])
    parser.add_argument("--limit", type=int)
    parser.add_argument("--include-text-to-sql", action="store_true")
    parser.add_argument("--include-all", action="store_true")
    parser.add_argument("--output", type=Path, default=Path("eval_results.csv"))
    parser.add_argument(
        "--auth-token",
        default=os.getenv("DH_EVAL_AUTH_TOKEN", ""),
        help="Existing bearer token; otherwise use an admin-provisioned account.",
    )
    parser.add_argument(
        "--auth-identifier",
        default=os.getenv("DH_EVAL_IDENTIFIER", ""),
        help="Existing email/username (requires --auth-password).",
    )
    parser.add_argument(
        "--auth-password",
        default=os.getenv("DH_EVAL_PASSWORD", ""),
        help="Password for --auth-identifier.",
    )
    args = parser.parse_args()

    if not args.workbook.exists():
        raise SystemExit(f"Workbook not found: {args.workbook}")
    args.auth_token = _authenticate(args)
    results = run_flows(args) if args.mode == "flows" else run_cases(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(results[0]) if results else ["status"])
        writer.writeheader()
        writer.writerows(results)
    passed = sum(item["status"] == "PASS" for item in results)
    print(f"Summary: {passed}/{len(results)} PASS. Report: {args.output}")
    raise SystemExit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
