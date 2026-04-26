from __future__ import annotations

from collections import Counter
from datetime import date, datetime

from mcp.server.fastmcp import FastMCP

from ..connection import OneCGateway
from ..models import AnalyzeDataRequest
from ..safety import SafetyPolicy


def _parse_datetime(value: object) -> datetime | date | None:
    if isinstance(value, (datetime, date)):
        return value
    if not isinstance(value, str):
        return None

    for parser in (datetime.fromisoformat, date.fromisoformat):
        try:
            return parser(value)
        except ValueError:
            continue
    return None


def register_analysis_tools(
    mcp: FastMCP,
    gateway: OneCGateway,
    safety: SafetyPolicy,
) -> None:
    def _effective_max_rows(requested_max_rows: int | None) -> int | None:
        if requested_max_rows is None:
            return safety.max_rows
        if safety.max_rows is None:
            return requested_max_rows
        return min(requested_max_rows, safety.max_rows)

    @mcp.tool()
    def analyze_data(request: AnalyzeDataRequest) -> dict:
        """Run a readonly query and calculate lightweight analytics over the result set."""
        effective_max_rows = _effective_max_rows(request.max_rows)
        safety.ensure_readonly_query(request.query)
        query_result = gateway.execute_query(request, request.query, effective_max_rows)
        rows = query_result["rows"]
        connector_info = gateway.ping(request)

        summary = {
            "row_count": query_result["row_count"],
            "returned_rows": len(rows),
            "truncated": query_result["truncated"],
            "columns": query_result["columns"],
            "null_counts": {
                column: sum(1 for row in rows if row.get(column) in (None, ""))
                for column in query_result["columns"]
            },
        }

        if request.mode == "summary":
            return {**summary, **connector_info}

        if not request.field:
            raise ValueError("field is required for top_values and date_range analysis modes")

        values = [row.get(request.field) for row in rows]

        if request.mode == "top_values":
            top_values = Counter(str(value) for value in values if value not in (None, "")).most_common(
                request.top_n
            )
            return {
                **summary,
                **connector_info,
                "field": request.field,
                "top_values": [
                    {"value": value, "count": count}
                    for value, count in top_values
                ],
            }

        parsed_values = [parsed for parsed in (_parse_datetime(value) for value in values) if parsed is not None]
        if not parsed_values:
            return {
                **summary,
                **connector_info,
                "field": request.field,
                "warning": "No date-like values were found in the selected field.",
            }

        return {
            **summary,
            **connector_info,
            "field": request.field,
            "min": min(parsed_values).isoformat(),
            "max": max(parsed_values).isoformat(),
        }
