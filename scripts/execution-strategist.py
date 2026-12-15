#!/usr/bin/env python3
"""Execution Strategist v0 — compile an Implementation Plan into an Execution Graph."""

import argparse
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml


def load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def save_yaml(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True)


def file_module(path):
    """Return a coarse module identifier for a file path."""
    path = Path(path)
    parts = path.parts
    if not parts:
        return ""
    return parts[0] if len(parts) > 1 else path.stem


def overlap_kinds(tp_a, tp_b):
    """Return the overlap kinds between two task packages.

    `file` means at least one exact file is shared. `module` means different
    files share the same coarse top-level module/directory. Empty scopes do
    not overlap with each other.
    """
    files_a = set(tp_a.get("scope", {}).get("files", []))
    files_b = set(tp_b.get("scope", {}).get("files", []))
    kinds = set()
    if files_a & files_b:
        kinds.add("file")
    modules_a = {m for m in (file_module(p) for p in files_a) if m}
    modules_b = {m for m in (file_module(p) for p in files_b) if m}
    if modules_a & modules_b:
        kinds.add("module")
    return kinds


def overlaps(tp_a, tp_b):
    """Return True if two task packages touch the same files or the same module."""
    return bool(overlap_kinds(tp_a, tp_b))


def build_task_package(task):
    files = task.get("files", [])
    routing_profile = task.get("routing_profile")
    warning = None
    if not routing_profile:
        routing_profile = "explore"
        warning = f"task {task['id']}: routing_profile missing, defaulted to 'explore'"
    return {
        "id": task["id"],
        "intent": task.get("goal", ""),
        "scope": {"files": files},
        "context": task.get("context", ""),
        "dependencies": list(task.get("depends_on", [])),
        "acceptance": list(task.get("acceptance", [])),
        "invariants": list(task.get("invariants", [])),
        "constraints": list(task.get("constraints", [])),
        "approach_notes": list(task.get("approach_notes", [])),
        "expected_output": task.get("expected_output", "commit/patch"),
        "routing_profile": routing_profile,
    }, warning


def compute_parallelism(task, all_packages, deps_set):
    """Estimate whether a task can run in parallel with others in the same wave."""
    own = next((p for p in all_packages if p["id"] == task["id"]), None)
    if not own:
        return {"candidate": False, "confidence": 0.0, "reason": ["task not found"]}

    blocking_reasons = []
    module_overlap = False
    for other in all_packages:
        if other["id"] == own["id"]:
            continue
        if own["id"] in other.get("dependencies", []) or other["id"] in own.get("dependencies", []):
            blocking_reasons.append(f"dependency with {other['id']}")
            continue
        kinds = overlap_kinds(own, other)
        if "file" in kinds:
            blocking_reasons.append(f"file overlap with {other['id']}")
        elif "module" in kinds:
            module_overlap = True

    if blocking_reasons:
        return {"candidate": False, "confidence": 0.0, "reason": blocking_reasons}
    if module_overlap:
        return {"candidate": True, "confidence": 0.72, "reason": ["same module", "no direct file overlap"]}
    return {"candidate": True, "confidence": 0.95, "reason": ["no file overlap", "no known dependencies"]}


def topological_waves(packages):
    """Return waves of task ids using Kahn's algorithm."""
    ids = {p["id"] for p in packages}
    remaining = set(ids)
    waves = []
    deps = {p["id"]: set(d for d in p.get("dependencies", []) if d in ids) for p in packages}

    while remaining:
        wave = [tid for tid in remaining if not (deps[tid] & remaining)]
        if not wave:
            raise ValueError("circular or missing dependency detected")
        waves.append(sorted(wave))
        remaining -= set(wave)

    return waves


def compile_plan(plan_data, execution_id=None):
    source_id = plan_data.get("id", "unknown")
    objective = plan_data.get("objective", "")
    phases = plan_data.get("phases", [])
    all_tasks = []
    for phase in phases:
        all_tasks.extend(phase.get("tasks", []))

    packages = []
    default_warnings = []
    for t in all_tasks:
        package, warning = build_task_package(t)
        packages.append(package)
        if warning:
            default_warnings.append(warning)
    ids = [p["id"] for p in packages]
    duplicates = sorted({tid for tid in ids if ids.count(tid) > 1})
    if duplicates:
        raise ValueError(f"duplicate task id(s): {', '.join(duplicates)}")
    package_by_id = {p["id"]: p for p in packages}
    known_ids = set(package_by_id)
    missing = {
        p["id"]: sorted(set(p.get("dependencies", [])) - known_ids)
        for p in packages
        if set(p.get("dependencies", [])) - known_ids
    }
    if missing:
        details = "; ".join(f"{tid} depends on unknown {deps}" for tid, deps in missing.items())
        raise ValueError(f"unknown task dependencies: {details}")

    waves = topological_waves(packages)

    # Build waves with task package refs and attach parallelism estimates.
    output_waves = []
    for wave_tasks in waves:
        wave_packages = [package_by_id[tid] for tid in wave_tasks]
        for tid in wave_tasks:
            package_by_id[tid]["parallelism"] = compute_parallelism(
                package_by_id[tid], wave_packages, {}
            )
        output_waves.append({
            "id": f"wave-{len(output_waves) + 1}",
            "tasks": wave_tasks,
        })

    execution_graph = {
        "execution_graph": {
            "id": execution_id or f"exec-{source_id}",
            "source_plan_id": source_id,
            "objective": objective,
            "waves": output_waves,
            "task_packages": packages,
        }
    }

    strategy_record = {
        "strategy_record": {
            "execution_id": execution_id or f"exec-{source_id}",
            "input_plan": source_id,
            "generated_tasks": len(packages),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "version": "0.1.0",
            "warnings": default_warnings,
        }
    }

    return execution_graph, strategy_record


def main():
    parser = argparse.ArgumentParser(description="Compile an Implementation Plan into an Execution Graph")
    parser.add_argument("input", help="YAML implementation plan file")
    parser.add_argument("--output-dir", default="execution/output", help="output directory")
    parser.add_argument("--execution-id", help="optional execution id")
    args = parser.parse_args()

    plan = load_yaml(args.input)
    if not isinstance(plan, dict) or "implementation_plan" not in plan:
        print("[FAIL] input must contain a root 'implementation_plan' key", file=sys.stderr)
        return 1

    execution_graph, strategy_record = compile_plan(plan["implementation_plan"], args.execution_id)

    out_dir = Path(args.output_dir)
    graph_path = out_dir / "execution_graph.yaml"
    record_path = out_dir / "strategy_record.yaml"

    save_yaml(graph_path, execution_graph)
    save_yaml(record_path, strategy_record)

    print(f"[OK] execution graph: {graph_path}")
    print(f"[OK] strategy record: {record_path}")
    print(f"[INFO] generated {len(execution_graph['execution_graph']['task_packages'])} task packages, {len(execution_graph['execution_graph']['waves'])} waves")
    return 0


if __name__ == "__main__":
    sys.exit(main())
