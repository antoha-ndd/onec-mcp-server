from __future__ import annotations

import os
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from onec_mcp_server.safety import SafetyError, SafetyPolicy


class SafetyPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = {
            "ONEC_WRITE_ENABLED": os.environ.get("ONEC_WRITE_ENABLED"),
            "ONEC_CODE_EXECUTION_ENABLED": os.environ.get("ONEC_CODE_EXECUTION_ENABLED"),
            "ONEC_ALLOWED_WRITE_MANAGERS": os.environ.get("ONEC_ALLOWED_WRITE_MANAGERS"),
            "ONEC_ALLOWED_WRITE_FIELDS": os.environ.get("ONEC_ALLOWED_WRITE_FIELDS"),
            "ONEC_MAX_ROWS": os.environ.get("ONEC_MAX_ROWS"),
        }

    def tearDown(self) -> None:
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_write_plan_blocks_when_confirmation_is_missing(self) -> None:
        os.environ["ONEC_WRITE_ENABLED"] = "true"
        policy = SafetyPolicy()
        plan = policy.plan_write(
            action="update",
            manager_path="Catalogs.Customers",
            fields={"Comment": "x"},
            tabular_sections={},
            lookup={"code": "0001"},
            confirm=False,
        )
        self.assertFalse(plan.allowed)
        self.assertTrue(any("confirm=true" in warning for warning in plan.warnings))

    def test_write_plan_respects_manager_and_field_allowlists(self) -> None:
        os.environ["ONEC_WRITE_ENABLED"] = "true"
        os.environ["ONEC_ALLOWED_WRITE_MANAGERS"] = "Catalogs.Customers"
        os.environ["ONEC_ALLOWED_WRITE_FIELDS"] = "Catalogs.Customers=Comment"
        policy = SafetyPolicy()

        blocked = policy.plan_write(
            action="update",
            manager_path="Catalogs.Customers",
            fields={"Description": "x"},
            tabular_sections={},
            lookup={"code": "0001"},
            confirm=True,
        )
        allowed = policy.plan_write(
            action="update",
            manager_path="Catalogs.Customers",
            fields={"Comment": "x"},
            tabular_sections={},
            lookup={"code": "0001"},
            confirm=True,
        )

        self.assertFalse(blocked.allowed)
        self.assertTrue(allowed.allowed)

    def test_readonly_query_guard_rejects_mutating_text(self) -> None:
        policy = SafetyPolicy()
        with self.assertRaises(SafetyError):
            policy.ensure_readonly_query("DELETE FROM Catalog.Customers")

    def test_max_rows_is_unlimited_by_default(self) -> None:
        os.environ.pop("ONEC_MAX_ROWS", None)
        policy = SafetyPolicy()
        self.assertIsNone(policy.max_rows)

    def test_code_execution_requires_separate_flag_and_confirmation(self) -> None:
        os.environ["ONEC_CODE_EXECUTION_ENABLED"] = "false"
        policy = SafetyPolicy()
        with self.assertRaises(SafetyError):
            policy.ensure_code_execution_allowed(confirm=True)

        os.environ["ONEC_CODE_EXECUTION_ENABLED"] = "true"
        policy = SafetyPolicy()
        with self.assertRaises(SafetyError):
            policy.ensure_code_execution_allowed(confirm=False)

        policy.ensure_code_execution_allowed(confirm=True)


if __name__ == "__main__":
    unittest.main()
