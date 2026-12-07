from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
from typing import Any

from .run_eval import _authenticate, _post_chat, _sql_is_safe


DEFAULT_CASES = Path(__file__).parent / "data" / "DH_AI_Failure_Regression.json"


def _check_case(case: dict[str, Any], status: int, payload: dict[str, Any]) -> dict[str, Any]:
    result = payload.get("result") or {}
    plan = result.get("query_plan") or {}
    actual_tool = result.get("tool") or "none"
    checks: dict[str, bool] = {
        "http": status == 200,
        "tool": actual_tool == case["expected_tool"],
        "clarification": bool(payload.get("clarification_required"))
        == bool(case.get("clarification_required", False)),
    }
    if case.get("expected_source"):
        checks["source"] = plan.get("source_name") == case["expected_source"]
    if case.get("required_dimensions"):
        checks["dimensions"] = set(case["required_dimensions"]).issubset(
            set(plan.get("dimensions") or [])
        )
    if case.get("required_metrics"):
        checks["metrics"] = set(case["required_metrics"]).issubset(
            set(plan.get("metrics") or [])
        )
    if case.get("expected_order"):
        checks["order"] = case["expected_order"] in (plan.get("order_by") or [])
    if case.get("expected_limit"):
        checks["limit"] = plan.get("limit") == case["expected_limit"]
    if case.get("expected_chart_axis"):
        checks["chart"] = (result.get("chart") or {}).get("y_axis_mode") == case["expected_chart_axis"]
    if actual_tool not in {"none", "search_business_knowledge"}:
        checks["sql"] = _sql_is_safe(actual_tool, result.get("sql"))
    answer = str(payload.get("answer") or payload.get("detail") or "")
    checks["answer"] = bool(answer) and "đã trả" not in answer.lower()
    passed = all(checks.values())
    return {
        "id": case["id"],
        "question": case["question"],
        "status": "PASS" if passed else "FAIL",
        "checks": json.dumps(checks, ensure_ascii=False),
        "expected_tool": case["expected_tool"],
        "actual_tool": actual_tool,
        "source": plan.get("source_name") or result.get("source") or "",
        "answer": answer,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run failure-regression cases against the live backend")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--output", type=Path, default=Path("failure_regression_v6.csv"))
    parser.add_argument("--auth-token", default=os.getenv("DH_EVAL_AUTH_TOKEN", ""))
    parser.add_argument("--auth-identifier", default=os.getenv("DH_EVAL_IDENTIFIER", ""))
    parser.add_argument("--auth-password", default=os.getenv("DH_EVAL_PASSWORD", ""))
    args = parser.parse_args()
    args.auth_token = _authenticate(args)
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    rows = []
    for case in cases:
        session = f"failure-{case.get('flow') or case['id']}"
        status, payload = _post_chat(args.base_url, case["question"], session, args.auth_token)
        row = _check_case(case, status, payload)
        rows.append(row)
        print(f"{row['id']}: {row['status']} {row['checks']}")
    with args.output.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    passed = sum(row["status"] == "PASS" for row in rows)
    print(f"Summary: {passed}/{len(rows)} PASS. Report: {args.output}")
    raise SystemExit(0 if passed == len(rows) else 1)


if __name__ == "__main__":
    main()

