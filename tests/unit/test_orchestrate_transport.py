import importlib.util
import logging
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("mw_orchestrate", ROOT / "scripts" / "mw-orchestrate.py")
mw_orchestrate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mw_orchestrate)


def operation(provider="gemini", transport="api"):
    return {
        "operation_id": "T-001",
        "intent": "dry run task",
        "binding": {
            "provider": provider,
            "model_id": "model",
            "transport": transport,
            "routing_profile": "explore",
        },
        "acceptance": [],
        "expected_output": "patch",
    }


def packages():
    return {"T-001": {"id": "T-001", "intent": "dry run task", "scope": {"files": []}, "acceptance": [], "constraints": [], "task_id": "T-001"}}


def test_api_transport_on_web_capable_provider_is_not_skipped():
    result = mw_orchestrate.execute_operation.fn(operation("gemini", "api"), packages(), live=False)
    assert result["status"] == "completed"


def test_web_transport_is_skipped():
    result = mw_orchestrate.execute_operation.fn(operation("gemini", "web"), packages(), live=False)
    assert result["status"] == "skipped"


def test_missing_transport_keeps_conservative_web_provider_skip():
    op = operation("gemini", None)
    op["binding"].pop("transport")
    result = mw_orchestrate.execute_operation.fn(op, packages(), live=False)
    assert result["status"] == "skipped"


@pytest.fixture(autouse=True)
def prefect_logger(monkeypatch):
    monkeypatch.setattr(mw_orchestrate, "get_run_logger", lambda: logging.getLogger("test.orchestrate"))


def test_compile_job_package_fails_closed_on_unresolved_binding():
    execution = {
        "execution_graph": {
            "source_plan_id": "plan",
            "task_packages": [{"id": "T-001", "intent": "x", "dependencies": []}],
        }
    }
    resolved = {
        "resolved_execution_graph": {
            "task_packages": [{"task_id": "T-001", "endpoint_id": None, "provider": None, "model_id": None}]
        }
    }
    try:
        mw_orchestrate.compile_job_package(execution, resolved, "run")
    except ValueError as exc:
        assert "unresolved endpoint" in str(exc)
    else:
        raise AssertionError("compile_job_package accepted an unresolved binding")
