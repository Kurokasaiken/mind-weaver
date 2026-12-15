#!/usr/bin/env python3
"""Operation runner with retry, deduplication, terminal states and remote/local reconciliation.

Reliability rules:
- Pure operations (side_effecting: false) can be retried and deduplicated safely.
- Side-effecting operations can only retry if an explicit side_effect_retry_strategy is declared.
- A single result is accepted per operation_id; late remote results do not override a locally accepted result unless the Director explicitly overrides.
"""

import hashlib
import json
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from data_boundary import Operation


class OpState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMEOUT = "timeout"
    DEAD_LETTER = "dead_letter"


@dataclass
class Attempt:
    attempt_id: str
    operation_id: str
    destination: str
    state: OpState
    result: Any = None
    error: str | None = None
    usage: dict | None = None
    timestamp: float = field(default_factory=time.time)
    is_late: bool = False


@dataclass
class RetryPolicy:
    max: int = 3
    backoff: str = "exponential"  # or "fixed"
    base_seconds: float = 2.0


def attempt_key(operation_id: str, payload: dict) -> str:
    """Stable idempotency key for a logical operation attempt."""
    body = json.dumps({"operation_id": operation_id, "payload": payload}, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def can_retry(operation: Operation, policy: RetryPolicy, attempt_count: int) -> bool:
    """Fail-closed: side-effecting without a declared strategy cannot retry."""
    if attempt_count >= policy.max:
        return False
    if operation.side_effecting:
        return operation.side_effect_retry_strategy is not None
    return True


def run_with_retry(
    operation: Operation,
    destination: str,
    executor: Callable[[Operation, str], Attempt],
    policy: RetryPolicy = RetryPolicy(),
    timeout_seconds: float = 60.0,
) -> Attempt:
    """Run an operation with retry and deduplication key.

    `executor` must return an Attempt with state in {COMPLETED, FAILED, TIMEOUT}.
    """
    start = time.time()
    attempt_count = 0
    last_attempt = None

    while True:
        if time.time() - start > timeout_seconds:
            return Attempt(
                attempt_id=attempt_key(operation.operation_id, {"n": attempt_count}),
                operation_id=operation.operation_id,
                destination=destination,
                state=OpState.TIMEOUT,
                error="global timeout exceeded",
            )

        attempt_count += 1
        attempt_id = attempt_key(operation.operation_id, {"dest": destination, "n": attempt_count})
        last_attempt = executor(operation, destination)
        last_attempt.attempt_id = attempt_id

        if last_attempt.state == OpState.COMPLETED:
            return last_attempt

        if not can_retry(operation, policy, attempt_count):
            if operation.side_effecting and not operation.side_effect_retry_strategy:
                last_attempt.state = OpState.DEAD_LETTER
                last_attempt.error = (
                    last_attempt.error or ""
                ) + "; side-effecting without retry strategy -> dead-letter"
            return last_attempt

        delay = policy.base_seconds * (2 ** (attempt_count - 1))
        if delay > timeout_seconds - (time.time() - start):
            delay = timeout_seconds - (time.time() - start) + 0.1
        if delay > 0:
            time.sleep(delay)


def _sort_attempts(attempts: list[Attempt]) -> list[Attempt]:
    return sorted(attempts, key=lambda a: (a.timestamp, a.attempt_id))


@dataclass
class Reconciled:
    accepted: Attempt | None = None
    rejected: list[Attempt] = field(default_factory=list)
    late: list[Attempt] = field(default_factory=list)


def reconcile_attempts(
    operation: Operation,
    attempts: list[Attempt],
    director_override: str | None = None,
) -> Reconciled:
    """Accept a single result per operation_id.

    - For pure operations, the first COMPLETED attempt is accepted.
    - For side-effecting operations, the first COMPLETED attempt is accepted; late
      results are rejected unless the Director explicitly overrides by attempt_id.
    - Failed/timeout attempts are recorded as rejected.
    """
    attempts = _sort_attempts(attempts)
    result = Reconciled()
    has_accepted = False

    for a in attempts:
        if a.state != OpState.COMPLETED:
            result.rejected.append(a)
            continue

        if not has_accepted:
            result.accepted = a
            has_accepted = True
            continue

        # This is a duplicate/late COMPLETED result.
        a.is_late = True
        if director_override == a.attempt_id:
            # Swap: the late attempt becomes the accepted one, previous accepted becomes rejected.
            old = result.accepted
            result.rejected.append(old) if old else None
            result.accepted = a
        else:
            result.late.append(a)

    return result


if __name__ == "__main__":
    # Smoke test

    def fake_executor(op: Operation, dest: str) -> Attempt:
        # Simulates: first attempt fails, second succeeds.
        fake_executor.call_count = fake_executor.call_count + 1
        if fake_executor.call_count == 1:
            return Attempt("", op.operation_id, dest, OpState.FAILED, error="network")
        return Attempt("", op.operation_id, dest, OpState.COMPLETED, result="done")

    fake_executor.call_count = 0

    op = Operation(
        operation_id="op-001",
        task="pure task",
        internal_allowed=True,
        allowed_destinations=["groq"],
        side_effecting=False,
    )
    final = run_with_retry(op, "groq", fake_executor, RetryPolicy(max=3))
    print("pure retry:", final)

    side_op = Operation(
        operation_id="op-002",
        task="side task",
        internal_allowed=True,
        allowed_destinations=["local-agent"],
        side_effecting=True,
        agent_mode="auto-apply",
        side_effect_retry_strategy=None,
    )

    def side_executor(op: Operation, dest: str) -> Attempt:
        return Attempt("", op.operation_id, dest, OpState.FAILED, error="side-effect fail")

    side_final = run_with_retry(side_op, "local-agent", side_executor, RetryPolicy(max=3))
    print("side no-retry:", side_final)

    # Reconciliation
    a1 = Attempt("a1", "op-001", "local", OpState.COMPLETED, result="local result", timestamp=1.0)
    a2 = Attempt("a2", "op-001", "remote", OpState.COMPLETED, result="remote result", timestamp=2.0)
    rec = reconcile_attempts(op, [a1, a2])
    print("reconcile:", rec)
