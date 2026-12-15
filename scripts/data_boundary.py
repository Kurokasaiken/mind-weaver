#!/usr/bin/env python3
"""Internal-data boundary gate for remote AI operations.

Fail-closed: any operation that cannot be proven safe is denied.
"""

from dataclasses import dataclass
from typing import List


@dataclass
class Operation:
    operation_id: str
    task: str
    internal_allowed: bool
    allowed_destinations: List[str]
    side_effecting: bool = False
    side_effect_retry_strategy: str | None = None
    agent_mode: str | None = None


@dataclass
class EnforcementResult:
    allowed: bool
    reason: str
    destination: str | None = None


def enforce(operation: Operation, destination: str) -> EnforcementResult:
    """Evaluate whether `operation` may be dispatched to `destination`.

    The gate is fail-closed:
    - `internal_allowed: false` -> only `local` destination is allowed.
    - `internal_allowed: true` -> destination must be in `allowed_destinations`.
    - `side_effecting: true` with `agent_mode == "auto-apply"` is allowed only
      if an explicit side_effect_retry_strategy is declared.
    """
    if not operation.internal_allowed and destination != "local":
        return EnforcementResult(
            allowed=False,
            reason=f"operation {operation.operation_id} has internal_allowed=false; destination '{destination}' is not local",
        )

    if destination not in operation.allowed_destinations:
        return EnforcementResult(
            allowed=False,
            reason=f"destination '{destination}' not in allowed_destinations for {operation.operation_id}",
        )

    if operation.side_effecting:
        if operation.agent_mode == "auto-apply" and not operation.side_effect_retry_strategy:
            return EnforcementResult(
                allowed=False,
                reason=f"operation {operation.operation_id} is side_effecting with auto-apply but no side_effect_retry_strategy",
            )

    return EnforcementResult(
        allowed=True,
        reason="ok",
        destination=destination,
    )


def validate_job_package(job_package: dict) -> List[EnforcementResult]:
    """Run the internal-data boundary gate over every operation/destination pair in a job package.

    Returns one result per (operation, destination) attempt.
    """
    results = []
    for op in job_package.get("operations", []):
        operation = Operation(
            operation_id=op["operation_id"],
            task=op["task"],
            internal_allowed=op.get("internal_allowed", False),
            allowed_destinations=op.get("allowed_destinations", []),
            side_effecting=op.get("side_effecting", False),
            side_effect_retry_strategy=op.get("side_effect_retry_strategy"),
            agent_mode=op.get("agent_mode"),
        )
        for destination in op.get("attempted_destinations", ["local"]):
            results.append(enforce(operation, destination))
    return results


if __name__ == "__main__":
    # Smoke test
    ok_op = Operation(
        operation_id="op-ok",
        task="summarize public docs",
        internal_allowed=True,
        allowed_destinations=["groq", "openrouter"],
    )
    denied_op = Operation(
        operation_id="op-denied",
        task="process internal ticket",
        internal_allowed=False,
        allowed_destinations=["local"],
    )
    auto_op = Operation(
        operation_id="op-auto",
        task="apply code patch",
        internal_allowed=True,
        allowed_destinations=["local-agent"],
        side_effecting=True,
        agent_mode="auto-apply",
        side_effect_retry_strategy="isolated_sandbox",
    )

    print(enforce(ok_op, "groq"))
    print(enforce(denied_op, "openrouter"))
    print(enforce(auto_op, "local-agent"))
