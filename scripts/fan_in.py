#!/usr/bin/env python3
"""Fan-in reducer with timebox, per-component DAG quorum, dead-letter and late-result policy."""

import time
from dataclasses import dataclass, field
from typing import Any

from operation_runner import Attempt, OpState, Reconciled


@dataclass
class ComponentResult:
    component: frozenset[str]
    completed: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    quorum_met: bool = False


@dataclass
class RunResult:
    completed: dict[str, Attempt] = field(default_factory=dict)
    dead_letter: list[Attempt] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    late: list[Attempt] = field(default_factory=list)
    components: list[ComponentResult] = field(default_factory=list)
    timebox_exceeded: bool = False
    timestamp: float = field(default_factory=time.time)


def _build_components(operations: list[dict]) -> list[frozenset[str]]:
    """Return connected components of the operation DAG."""
    adj: dict[str, set[str]] = {op["operation_id"]: set() for op in operations}
    for op in operations:
        for dep in op.get("depends_on", []):
            if dep in adj:
                adj[op["operation_id"]].add(dep)
                adj[dep].add(op["operation_id"])

    visited: set[str] = set()
    components: list[frozenset[str]] = []

    def dfs(node: str, acc: set[str]) -> None:
        if node in visited:
            return
        visited.add(node)
        acc.add(node)
        for n in adj[node]:
            dfs(n, acc)

    for op_id in adj:
        if op_id not in visited:
            comp: set[str] = set()
            dfs(op_id, comp)
            components.append(frozenset(comp))
    return components


def reduce_run(
    job_package: dict,
    reconciled: dict[str, Reconciled],
    start_time: float,
    timebox_seconds: float,
    min_quorum_per_component: bool = True,
) -> RunResult:
    """Collect results and compute per-component quorum.

    - Operations with an accepted attempt are `completed`.
    - Operations with state DEAD_LETTER or TIMEOUT and no accepted result go to `dead_letter`.
    - Operations still missing at timebox end go to `pending`.
    - Late results are collected in `late`.
    - Quorum is evaluated per connected component of the DAG.
    """
    now = time.time()
    timebox_exceeded = now - start_time > timebox_seconds

    result = RunResult(timebox_exceeded=timebox_exceeded)
    operations = {op["operation_id"]: op for op in job_package.get("operations", [])}

    for op_id in operations:
        rec = reconciled.get(op_id, Reconciled())
        if rec.accepted:
            result.completed[op_id] = rec.accepted
        else:
            # No accepted result: terminal failures are dead letters; anything
            # else is still pending, whether or not the timebox has expired.
            terminal_candidates = [
                a for a in rec.rejected
                if a.state in {OpState.DEAD_LETTER, OpState.FAILED, OpState.TIMEOUT}
            ]
            if terminal_candidates:
                result.dead_letter.append(terminal_candidates[-1])
            else:
                result.pending.append(op_id)

        result.late.extend(rec.late)

    components = _build_components(job_package.get("operations", []))
    for comp in components:
        missing = [op_id for op_id in comp if op_id not in result.completed]
        completed = [op_id for op_id in comp if op_id in result.completed]
        quorum_met = len(missing) == 0 if min_quorum_per_component else True
        result.components.append(
            ComponentResult(
                component=comp,
                completed=completed,
                missing=missing,
                quorum_met=quorum_met,
            )
        )

    return result


if __name__ == "__main__":
    job = {
        "operations": [
            {"operation_id": "op-001", "depends_on": []},
            {"operation_id": "op-002", "depends_on": ["op-001"]},
            {"operation_id": "op-003", "depends_on": []},
        ]
    }
    a1 = Attempt("a1", "op-001", "remote", OpState.COMPLETED, result="r1", timestamp=1.0)
    a2 = Attempt("a2", "op-002", "remote", OpState.FAILED, error="fail", timestamp=2.0)
    a3 = Attempt("a3", "op-003", "remote", OpState.COMPLETED, result="r3", timestamp=3.0)

    reconciled = {
        "op-001": Reconciled(accepted=a1),
        "op-002": Reconciled(accepted=None, rejected=[a2]),
        "op-003": Reconciled(accepted=a3),
    }

    run = reduce_run(job, reconciled, time.time() - 10, timebox_seconds=60)
    print("completed:", run.completed)
    print("dead_letter:", run.dead_letter)
    print("pending:", run.pending)
    print("quorum per component:", [(c.component, c.quorum_met) for c in run.components])
