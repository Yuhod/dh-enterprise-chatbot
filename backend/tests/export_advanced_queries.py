from __future__ import annotations

import json

from app.tools import ToolService


ANALYSES = [
    "team_declining_usage_rising_revenue",
    "team_revenue_growth_contribution",
    "resource_high_views_low_rpm",
    "top_resource_revenue_contribution",
    "resource_revenue_pareto",
    "project_high_rpm_below_average_views",
    "resource_acceptance_cohort",
    "resource_revenue_anomaly",
    "sla_vs_revenue_growth",
    "sla_contribution_drilldown",
    "project_roi",
]


class CaptureDatabase:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []

    def query(self, sql: str, params=()):
        self.calls.append((sql, tuple(params)))
        return []


def main() -> None:
    database = CaptureDatabase()
    service = ToolService(db=database)
    output = []
    for analysis in ANALYSES:
        service.query_advanced_analytics(
            analysis,
            project_name=None,
            target_month="2026-08-01",
            lookback_months=6,
            limit=20,
            threshold=80 if analysis == "resource_revenue_pareto" else 2,
        )
        sql, params = database.calls[-1]
        output.append({"name": f"advanced_{analysis}", "sql": sql, "params": params})
    print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
