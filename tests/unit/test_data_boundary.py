import sys
import unittest
from pathlib import Path

REPO = Path(__file__).parents[2]

sys.path.insert(0, str(REPO / "scripts"))
from data_boundary import Operation, enforce, validate_job_package  # noqa: E402


class TestDataBoundary(unittest.TestCase):
    def test_internal_allowed_false_remote_denied(self):
        op = Operation("op-1", "process internal", False, ["local"])
        result = enforce(op, "groq")
        self.assertFalse(result.allowed)
        self.assertIn("internal_allowed=false", result.reason)

    def test_internal_allowed_true_allowed(self):
        op = Operation("op-2", "summarize public", True, ["groq", "openrouter"])
        result = enforce(op, "groq")
        self.assertTrue(result.allowed)

    def test_destination_not_allowed(self):
        op = Operation("op-3", "test", True, ["groq"])
        result = enforce(op, "openrouter")
        self.assertFalse(result.allowed)

    def test_side_effect_auto_apply_no_strategy_denied(self):
        op = Operation("op-4", "apply patch", True, ["local-agent"], side_effecting=True, agent_mode="auto-apply")
        result = enforce(op, "local-agent")
        self.assertFalse(result.allowed)
        self.assertIn("no side_effect_retry_strategy", result.reason)

    def test_side_effect_auto_apply_with_strategy_allowed(self):
        op = Operation("op-5", "apply patch", True, ["local-agent"], side_effecting=True, agent_mode="auto-apply", side_effect_retry_strategy="isolated_sandbox")
        result = enforce(op, "local-agent")
        self.assertTrue(result.allowed)

    def test_validate_job_package(self):
        job = {
            "operations": [
                {"operation_id": "op-ok", "task": "public", "internal_allowed": True, "allowed_destinations": ["groq"], "attempted_destinations": ["groq"]},
                {"operation_id": "op-no", "task": "internal", "internal_allowed": False, "allowed_destinations": ["local"], "attempted_destinations": ["groq"]},
            ]
        }
        results = validate_job_package(job)
        self.assertTrue(results[0].allowed)
        self.assertFalse(results[1].allowed)


if __name__ == "__main__":
    unittest.main()
