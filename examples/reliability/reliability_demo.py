#!/usr/bin/env python3
"""Credential-free demonstration of Mind Weaver reliability primitives.

The executor is deliberately deterministic and local. The retry runner,
reconciliation logic, fan-in reducer, internal-data boundary gate and run journals are the real
implementation modules from scripts/.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from fan_in import reduce_run  # noqa: E402
from operation_runner import (  # noqa: E402
    Attempt,
    OpState,
    Reconciled,
    RetryPolicy,
    reconcile_attempts,
    run_with_retry,
)
from run_logger import RunManifest, append_record, log_event, write_manifest  # noqa: E402
from data_boundary import Operation, enforce  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "examples" / "reliability" / "output",
    )
    args = parser.parse_args()

    run_dir = args.output_dir / "reliability-run"
    run_dir.mkdir(parents=True, exist_ok=True)
    write_manifest(
        run_dir,
        RunManifest(
            run_id="reliability-demo",
            job_package="examples/reliability/reliability_demo.py",
            started_at=datetime.now(timezone.utc).isoformat(),
            director="portfolio-demo",
            cost_ceiling_dollars=0.0,
        ),
    )

    # 1. A pure operation may retry. This deterministic executor fails once and
    # then completes; no network or model provider is involved.
    pure = Operation(
        operation_id="OP-PURE-RETRY",
        task="pure deterministic transformation",
        internal_allowed=True,
        allowed_destinations=["local"],
        side_effecting=False,
    )
    gate = enforce(pure, "local")
    calls = {"count": 0}

    def flaky_executor(operation: Operation, destination: str) -> Attempt:
        calls["count"] += 1
        if calls["count"] == 1:
            return Attempt("", operation.operation_id, destination, OpState.FAILED, error="simulated transient failure")
        return Attempt("", operation.operation_id, destination, OpState.COMPLETED, result={"value": 42})

    started = time.time()
    final = run_with_retry(
        pure,
        "local",
        flaky_executor,
        RetryPolicy(max=3, backoff="exponential", base_seconds=0.05),
        timeout_seconds=5,
    )
    log_event(run_dir, "INFO", f"{pure.operation_id}: {final.state.value} after {calls['count']} attempts")

    # 2. A side-effecting operation without an explicit retry strategy fails
    # closed into dead-letter instead of being blindly retried.
    side = Operation(
        operation_id="OP-SIDE-EFFECT",
        task="simulated externally visible write",
        internal_allowed=True,
        allowed_destinations=["local"],
        side_effecting=True,
        side_effect_retry_strategy=None,
    )

    def failing_side_effect(operation: Operation, destination: str) -> Attempt:
        return Attempt("", operation.operation_id, destination, OpState.FAILED, error="simulated write failure")

    side_final = run_with_retry(
        side,
        "local",
        failing_side_effect,
        RetryPolicy(max=3, backoff="exponential", base_seconds=0.05),
        timeout_seconds=5,
    )
    log_event(run_dir, "INFO", f"{side.operation_id}: {side_final.state.value}; retry refused by policy")

    # 3. Reconciliation accepts one completed result and classifies the later
    # completion as late rather than silently overwriting the accepted result.
    early = Attempt("att-local-001", pure.operation_id, "local", OpState.COMPLETED, result="local accepted", timestamp=time.time() - 2)
    late = Attempt("att-remote-002", pure.operation_id, "remote", OpState.COMPLETED, result="late duplicate", timestamp=time.time() - 1)
    reconciled = {
        pure.operation_id: reconcile_attempts(pure, [early, late]),
        side.operation_id: Reconciled(accepted=None, rejected=[side_final]),
    }

    job = {
        "operations": [
            {"operation_id": pure.operation_id, "depends_on": []},
            {"operation_id": side.operation_id, "depends_on": [pure.operation_id]},
        ]
    }
    fan_in = reduce_run(job, reconciled, started, timebox_seconds=30)

    evidence = {
        "credential_free": True,
        "executor": "deterministic local simulator",
        "pure_retry": {
            "state": final.state.value,
            "attempts": calls["count"],
            "attempt_id": final.attempt_id,
        },
        "side_effect_policy": {
            "state": side_final.state.value,
            "error": side_final.error,
        },
        "data_boundary_gate": {"allowed": gate.allowed, "reason": gate.reason},
        "reconciliation": {
            "accepted_attempt": reconciled[pure.operation_id].accepted.attempt_id,
            "late_attempts": [a.attempt_id for a in reconciled[pure.operation_id].late],
        },
        "fan_in": {
            "completed": sorted(fan_in.completed),
            "dead_letter": [a.operation_id for a in fan_in.dead_letter],
            "late": [a.attempt_id for a in fan_in.late],
            "components": [
                {
                    "component": sorted(c.component),
                    "completed": c.completed,
                    "missing": c.missing,
                    "quorum_met": c.quorum_met,
                }
                for c in fan_in.components
            ],
        },
    }
    append_record(run_dir, "evidence", evidence)
    (run_dir / "summary.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")

    print(json.dumps(evidence, indent=2))
    print(f"\nDemo completed. Evidence written under: {run_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
