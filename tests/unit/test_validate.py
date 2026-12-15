import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).parents[2]
SCHEMA_TP = REPO / "execution" / "schemas" / "task_package.schema.yaml"
SCHEMA_EG = REPO / "execution" / "schemas" / "execution_graph.schema.yaml"

sys.path.insert(0, str(REPO / "execution"))
import validate  # noqa: E402


class TestTaskPackageValidator(unittest.TestCase):
    def test_valid_task_package(self):
        data = {
            "task_package": {
                "id": "T-001",
                "intent": "test",
                "scope": {"files": ["a.py"]},
                "acceptance": ["ok"],
                "expected_output": "patch",
            }
        }
        errors = validate.validate_object(data["task_package"], validate.load_yaml(str(SCHEMA_TP))["fields"])
        self.assertEqual(errors, [])

    def test_missing_required_fields(self):
        data = {"task_package": {"id": "T-001"}}
        errors = validate.validate_object(data["task_package"], validate.load_yaml(str(SCHEMA_TP))["fields"])
        missing = {e.split(":")[0] for e in errors if "missing" in e}
        self.assertIn("root.intent", missing)
        self.assertIn("root.scope", missing)
        self.assertIn("root.acceptance", missing)
        self.assertIn("root.expected_output", missing)

    def test_wrong_types(self):
        data = {
            "task_package": {
                "id": 123,
                "intent": "test",
                "scope": {"files": [1, 2]},
                "acceptance": ["ok"],
                "expected_output": "patch",
            }
        }
        errors = validate.validate_object(data["task_package"], validate.load_yaml(str(SCHEMA_TP))["fields"])
        self.assertTrue(any("expected string" in e for e in errors))


class TestExecutionGraphValidator(unittest.TestCase):
    def test_valid_graph(self):
        data = {
            "execution_graph": {
                "id": "g1",
                "source_plan_id": "p1",
                "waves": [{"id": "w1", "tasks": ["T-001"]}],
                "task_packages": [{"id": "T-001", "intent": "x", "scope": {"files": ["a.py"]}, "acceptance": ["ok"], "expected_output": "patch"}],
            }
        }
        errors = validate.validate_object(data["execution_graph"], validate.load_yaml(str(SCHEMA_EG))["fields"])
        self.assertEqual(errors, [])

    def test_missing_waves(self):
        data = {"execution_graph": {"id": "g1", "source_plan_id": "p1", "task_packages": []}}
        errors = validate.validate_object(data["execution_graph"], validate.load_yaml(str(SCHEMA_EG))["fields"])
        self.assertTrue(any("missing" in e and "waves" in e for e in errors))


if __name__ == "__main__":
    unittest.main()


def test_job_package_schema_matches_orchestrator_shape():
    schema = validate.load_yaml(str(REPO / "execution" / "schemas" / "job_package.schema.yaml"))
    job = {
        "contract_version": "1.0",
        "run_id": "run",
        "operations": [{
            "operation_id": "T-001",
            "intent": "x",
            "execution": {"run_id": "run"},
            "identity": {"idempotency_key": "abc", "intent_source": "execution_graph"},
            "binding": {
                "endpoint_id": "e",
                "provider": "p",
                "model_id": "m",
                "dispatch_policy": {"mode": "auto"},
                "retry_policy": {
                    "max": 2,
                    "backoff": "exponential",
                    "initial_delay_seconds": 2,
                    "max_delay_seconds": 30,
                    "max_total_duration_seconds": 120,
                },
                "error_policy": {},
                "termination_contract": {"timeout_seconds": 120},
            },
        }],
        "execution_profile": {
            "max_workers": 4,
            "run_timeout_seconds": 600,
            "global_cost_ceiling": {"tokens": 1000, "dollars": 1.0},
            "global_abort_on_budget_exceeded": True,
        },
    }
    assert validate.validate_object(job, schema["fields"]) == []


def test_integer_type_rejects_boolean():
    errors = validate.validate_node(True, {"type": "integer"}, "root")
    assert errors
