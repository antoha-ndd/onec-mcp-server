from __future__ import annotations

import os
import re
from dataclasses import dataclass


class SafetyError(RuntimeError):
    """Raised when a requested write operation violates policy."""


def _parse_csv_env(name: str) -> set[str]:
    raw_value = os.getenv(name, "")
    return {
        item.strip()
        for item in raw_value.split(",")
        if item.strip()
    }


def _parse_fields_env(name: str) -> dict[str, set[str]]:
    raw_value = os.getenv(name, "")
    result: dict[str, set[str]] = {}

    for chunk in raw_value.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        manager_path, raw_fields = chunk.split("=", 1)
        fields = {field.strip() for field in raw_fields.split(",") if field.strip()}
        if fields:
            result[manager_path.strip()] = fields

    return result


@dataclass(slots=True)
class WritePlan:
    action: str
    manager_path: str
    lookup: dict[str, str] | None
    fields: dict[str, object]
    tabular_sections: dict[str, object]
    allowed: bool
    warnings: list[str]


class SafetyPolicy:
    def __init__(self) -> None:
        self.write_enabled = os.getenv("ONEC_WRITE_ENABLED", "false").lower() == "true"
        self.code_execution_enabled = (
            os.getenv("ONEC_CODE_EXECUTION_ENABLED", "false").lower() == "true"
        )
        self.allowed_managers = _parse_csv_env("ONEC_ALLOWED_WRITE_MANAGERS")
        self.allowed_fields = _parse_fields_env("ONEC_ALLOWED_WRITE_FIELDS")
        raw_max_rows = os.getenv("ONEC_MAX_ROWS")
        self.max_rows = int(raw_max_rows) if raw_max_rows else None
        self.forbidden_query_patterns = (
            r"\bINSERT\b",
            r"\bUPDATE\b",
            r"\bDELETE\b",
            r"\bDROP\b",
            r"\bALTER\b",
            r"\bEXEC\b",
            r"\bВСТАВИТЬ\b",
            r"\bИЗМЕНИТЬ\b",
            r"\bУДАЛИТЬ\b",
            r"\bУНИЧТОЖИТЬ\b",
            r"\bВЫПОЛНИТЬ\b",
        )

    def ensure_readonly_query(self, query_text: str) -> None:
        normalized = query_text.upper()
        for pattern in self.forbidden_query_patterns:
            if re.search(pattern, normalized):
                raise SafetyError(
                    "Only readonly queries are allowed by execute_query and analyze_data."
                )

    def plan_write(
        self,
        *,
        action: str,
        manager_path: str,
        fields: dict[str, object],
        tabular_sections: dict[str, object],
        lookup: dict[str, str] | None,
        confirm: bool,
    ) -> WritePlan:
        warnings: list[str] = []

        if not self.write_enabled:
            warnings.append("Write operations are disabled. Set ONEC_WRITE_ENABLED=true to allow them.")

        if not confirm:
            warnings.append("confirm=true is required for mutating tools.")

        if self.allowed_managers and manager_path not in self.allowed_managers:
            warnings.append(
                f"Manager '{manager_path}' is not in ONEC_ALLOWED_WRITE_MANAGERS."
            )

        allowed_field_names = self.allowed_fields.get(manager_path)
        if allowed_field_names is not None:
            forbidden = sorted(set(fields) - allowed_field_names)
            if forbidden:
                warnings.append(
                    "Fields are not allowed for this manager: " + ", ".join(forbidden)
                )

        return WritePlan(
            action=action,
            manager_path=manager_path,
            lookup=lookup,
            fields=fields,
            tabular_sections=tabular_sections,
            allowed=not warnings,
            warnings=warnings,
        )

    def ensure_write_allowed(
        self,
        *,
        action: str,
        manager_path: str,
        fields: dict[str, object],
        tabular_sections: dict[str, object],
        lookup: dict[str, str] | None,
        confirm: bool,
    ) -> None:
        plan = self.plan_write(
            action=action,
            manager_path=manager_path,
            fields=fields,
            tabular_sections=tabular_sections,
            lookup=lookup,
            confirm=confirm,
        )
        if not plan.allowed:
            raise SafetyError(" ".join(plan.warnings))

    def ensure_code_execution_allowed(self, *, confirm: bool) -> None:
        warnings: list[str] = []
        if not self.code_execution_enabled:
            warnings.append(
                "Arbitrary 1C code execution is disabled. Set "
                "ONEC_CODE_EXECUTION_ENABLED=true to allow it."
            )
        if not confirm:
            warnings.append("confirm=true is required for arbitrary 1C code execution.")
        if warnings:
            raise SafetyError(" ".join(warnings))
