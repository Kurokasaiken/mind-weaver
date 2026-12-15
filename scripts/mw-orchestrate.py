#!/usr/bin/env python3
"""mw-orchestrate: run a resolved execution graph end-to-end with Prefect.

It compiles a `job_package.yaml` execution contract and executes each task
through the configured endpoint.

Usage:
    .venv/bin/python scripts/mw-orchestrate.py \
        examples/execution-graph/output/resolved_execution_graph.yaml \
        --execution-graph examples/execution-graph/output/execution_graph.yaml \
        --output-dir examples/execution-graph/output/orchestrated \
        [--live]
"""
import argparse
import hashlib
import json
import time
import uuid
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

try:
    from prefect import flow, task, get_run_logger
    from prefect.artifacts import create_markdown_artifact
except ImportError:
    print(
        "[FAIL] prefect is not installed. Run: .venv/bin/pip install 'prefect>=3.0,<4.0'",
        file=sys.stderr,
    )
    sys.exit(1)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import providers as providers_module


WEB_PROVIDERS = {"chatgpt", "gemini", "claude", "grok", "deepseek"}
LOCAL_PROVIDERS = {"manual"}  # Executed by the human operator, not by this process.
DEFAULT_ROUTING_DURATIONS = {
    "explore": 60,
    "reason": 180,
    "deep": 300,
    "commit": 120,
}


def load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def save_yaml(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True)


def idempotency_key(project, operation_id, intent):
    body = f"{project}:{operation_id}:{intent}".encode("utf-8")
    return hashlib.sha256(body).hexdigest()


def verify_output(output: str, acceptance: list, expected_output: str):
    """Smoke-test verification of the model output before declaring completion.

    A task is not marked completed unless it passes verification.
    """
    if not output or not output.strip():
        return {"status": "failed", "reason": "empty output"}
    if output.startswith("<DRY-RUN"):
        return {"status": "passed", "reason": "dry-run token accepted"}

    refusal_phrases = ["I cannot", "I can't", "can't do", "unable to", "I'm sorry, but I can't"]
    if any(p in output for p in refusal_phrases):
        return {"status": "failed", "reason": "model refusal detected"}

    if acceptance:
        missing = []
        for crit in acceptance:
            words = [w for w in crit.lower().split() if len(w) > 3]
            if words and not any(word in output.lower() for word in words):
                missing.append(crit)
        if missing:
            return {"status": "failed", "reason": f"acceptance keywords missing: {missing}"}

    return {"status": "passed"}


def build_messages(pkg):
    intent = pkg.get("intent", "")
    acceptance = "\n".join(pkg.get("acceptance", []))
    constraints = "\n".join(pkg.get("constraints", []))
    files = ", ".join(pkg.get("scope", {}).get("files", []))
    prompt = f"""You are helping implement a task. Do not ask clarifying questions. Output a short completion statement.

Task: {pkg['task_id']} - {intent}
Files: {files}
Acceptance criteria:
{acceptance}
Constraints:
{constraints}
"""
    return [
        {
            "role": "system",
            "content": "You are a concise software engineering assistant.",
        },
        {"role": "user", "content": prompt},
    ]


def compile_job_package(execution_graph, resolved_graph, run_id, project="mind-weaver"):
    """Build a minimal job_package with Execution Contract v1.0."""
    source_id = execution_graph["execution_graph"]["source_plan_id"]
    task_packages = execution_graph["execution_graph"]["task_packages"]
    resolved_by_id = {
        p["task_id"]: p for p in resolved_graph["resolved_execution_graph"]["task_packages"]
    }

    operations = []
    unresolved = []
    for tp in task_packages:
        tid = tp["id"]
        resolved = resolved_by_id.get(tid, {})
        if not resolved.get("endpoint_id") or not resolved.get("provider") or not resolved.get("model_id"):
            unresolved.append(tid)
        intent = tp.get("intent", "")
        operations.append({
            "operation_id": tid,
            "task_ref": f"prompts/{tid}.txt",
            "intent": intent,
            "execution": {
                "run_id": run_id,
            },
            "identity": {
                "idempotency_key": idempotency_key(project, tid, intent),
                "intent_source": "execution_graph",
            },
            "binding": {
                "endpoint_id": resolved.get("endpoint_id"),
                "provider": resolved.get("provider"),
                "model_id": resolved.get("model_id"),
                "transport": resolved.get("transport"),
                "catalog_version": resolved.get("catalog_version"),
                "routing_profile": resolved.get("routing_profile"),
                "dispatch_policy": {"mode": "auto"},
                "retry_policy": {
                    "max": 2,
                    "backoff": "exponential",
                    "initial_delay_seconds": 2,
                    "max_delay_seconds": 30,
                    "max_total_duration_seconds": 120,
                },
                "error_policy": {
                    "429": {"retry": True},
                    "timeout": {"retry": True},
                    "auth": {"retry": False},
                },
                "termination_contract": {
                    "timeout_seconds": 120,
                    "max_tokens": 1024,
                    "max_cost_usd": 0.25,
                },
            },
            "depends_on": tp.get("dependencies", []),
            "constraints": tp.get("constraints", []),
            "acceptance": tp.get("acceptance", []),
            "expected_output": tp.get("expected_output", "commit/patch"),
            "priority": resolved.get("priority", 0),
            "estimated_duration_seconds": resolved.get(
                "estimated_duration_seconds",
                DEFAULT_ROUTING_DURATIONS.get(resolved.get("routing_profile"), 120),
            ),
        })

    if unresolved:
        raise ValueError(
            "unresolved endpoint binding(s): " + ", ".join(sorted(unresolved))
        )

    return {
        "contract_version": "1.0",
        "run_id": run_id,
        "source_plan_id": source_id,
        "project_id": project,
        "operations": operations,
        "execution_profile": {
            "max_workers": 4,
            "run_timeout_seconds": 600,
            "global_cost_ceiling": {"tokens": 10000, "dollars": 1.0},
            "global_abort_on_budget_exceeded": True,
        },
    }


def write_prompts(operations, packages_by_id, prompts_dir):
    prompts_dir.mkdir(parents=True, exist_ok=True)
    for op in operations:
        tid = op["operation_id"]
        pkg = packages_by_id[tid]
        messages = build_messages(pkg)
        (prompts_dir / f"{tid}.txt").write_text(
            json.dumps(messages, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def log_event(events_path, event):
    with open(events_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def write_manual_task(op, pkg, manual_dir):
    """Write a manual task file for the human operator to execute."""
    manual_dir.mkdir(parents=True, exist_ok=True)
    task_path = manual_dir / f"{op['operation_id']}.md"
    title = op.get("intent") or op["operation_id"]
    prompt_ref = op.get("task_ref", "N/A")
    files = ", ".join(pkg.get("scope", {}).get("files", [])) or "N/A"
    deps = ", ".join(op.get("depends_on", [])) or "None"
    content = f"""# Manual Task: {op['operation_id']}

## Title
{title}

## Description
{op.get('intent', '')}

## Prompt
`{prompt_ref}`

## Files to Modify
{files}

## Expected Output
{op.get('expected_output', 'N/A')}

## Dependencies
{deps}

## Timestamp
{datetime.now(timezone.utc).isoformat()}

## Executor
manual
"""
    task_path.write_text(content, encoding="utf-8")
    return str(task_path)


@task(name="execute_operation", log_prints=True)
def execute_operation(op, packages_by_id, live=False, project=None, manual_dir=None):
    logger = get_run_logger()
    tid = op["operation_id"]
    provider = op["binding"]["provider"]
    model_id = op["binding"]["model_id"]
    routing_profile = op["binding"].get("routing_profile", "explore")
    started_at = time.time()

    logger.info(
        "Starting operation %s (provider=%s, model=%s, profile=%s)",
        tid,
        provider,
        model_id,
        routing_profile,
    )

    # Web agents must not be used to solve/execute tasks. Provider
    # names alone are ambiguous (for example, Gemini has both API and web
    # transports), so an explicit API transport is executable.  Missing
    # transport metadata keeps the original conservative provider-name rule.
    transport = op["binding"].get("transport")
    is_web_transport = transport == "web" or (transport is None and provider in WEB_PROVIDERS)
    if is_web_transport:
        logger.warning(
            "Operation %s skipped: web transport is not executable for tasks", tid
        )
        return {
            "task_id": tid,
            "status": "skipped",
            "reason": "web_transport_not_executable",
            "provider": provider,
            "model_id": model_id,
            "routing_profile": routing_profile,
            "output": None,
            "elapsed_seconds": time.time() - started_at,
        }

    pkg = packages_by_id[tid]

    # Manual tasks are executed by the human operator, not by this process.
    if provider == "manual":
        if not live:
            return {
                "task_id": tid,
                "status": "manual",
                "reason": "dry-run",
                "provider": provider,
                "model_id": model_id,
                "routing_profile": routing_profile,
                "output": f"<DRY-RUN manual task for {tid}>",
                "elapsed_seconds": time.time() - started_at,
            }
        file_path = write_manual_task(op, pkg, manual_dir)
        logger.info("Manual task %s queued at %s", tid, file_path)
        return {
            "task_id": tid,
            "status": "manual",
            "provider": provider,
            "model_id": model_id,
            "routing_profile": routing_profile,
            "output": file_path,
            "elapsed_seconds": time.time() - started_at,
        }

    messages = build_messages(pkg)

    if not live:
        output = f"<DRY-RUN response for {tid}>"
        verify = verify_output(output, op.get("acceptance", []), op.get("expected_output", "commit/patch"))
        logger.info("Operation %s completed in dry-run mode", tid)
        return {
            "task_id": tid,
            "status": "completed",
            "provider": provider,
            "model_id": model_id,
            "routing_profile": routing_profile,
            "output": output,
            "verification": verify,
            "elapsed_seconds": time.time() - started_at,
        }

    response = providers_module.call_model(
        provider, model_id, messages, max_tokens=512, timeout=120
    )
    if response.get("success"):
        output = response.get("content", "")
        verify = verify_output(
            output, op.get("acceptance", []), op.get("expected_output", "commit/patch")
        )
        if verify["status"] == "passed":
            logger.info("Operation %s completed and verified", tid)
            status = "completed"
        else:
            logger.warning("Operation %s rejected by verification: %s", tid, verify["reason"])
            status = "rejected"
        return {
            "task_id": tid,
            "status": status,
            "provider": provider,
            "model_id": model_id,
            "routing_profile": routing_profile,
            "output": output,
            "verification": verify,
            "elapsed_seconds": time.time() - started_at,
        }
    logger.error("Operation %s failed: %s", tid, response.get("error"))
    return {
        "task_id": tid,
        "status": "failed",
        "provider": provider,
        "model_id": model_id,
        "routing_profile": routing_profile,
        "error": response.get("error"),
        "output": None,
        "verification": {"status": "failed", "reason": response.get("error")},
        "elapsed_seconds": time.time() - started_at,
    }


@flow(name="mind_weaver_orchestrate", log_prints=True)
def orchestrate_resolved_graph(
    resolved_path: Path,
    execution_graph_path: Path,
    output_dir: Path,
    live: bool = False,
    project: str = "mind-weaver",
    local_providers: set = None,
):
    logger = get_run_logger()
    resolved = load_yaml(resolved_path)
    execution = load_yaml(execution_graph_path)

    run_started_at = time.time()
    run_id = f"mworchestrate-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    run_dir = output_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    manual_dir = Path.cwd() / ".mw" / "manual-dispatch" / "pending"
    manual_dir.mkdir(parents=True, exist_ok=True)

    job_package = compile_job_package(execution, resolved, run_id, project)
    job_path = run_dir / "job_package.yaml"
    save_yaml(job_path, job_package)

    resolved_by_id = {
        p["task_id"]: p for p in resolved["resolved_execution_graph"]["task_packages"]
    }
    task_packages = execution["execution_graph"]["task_packages"]
    packages_by_id = {}
    for tp in task_packages:
        tid = tp["id"]
        merged = dict(tp)
        merged.update(resolved_by_id.get(tid, {}))
        packages_by_id[tid] = merged

    # Write prompts for audit.
    write_prompts(job_package["operations"], packages_by_id, run_dir / "prompts")

    events_path = run_dir / "provider_events.jsonl"

    def write_dispatch_event(op):
        log_event(
            events_path,
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "event": "dispatch",
                "operation_id": op["operation_id"],
                "provider": op["binding"].get("provider"),
                "model_id": op["binding"].get("model_id"),
            },
        )

    def write_terminal_event(tid, res):
        log_event(
            events_path,
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "event": "terminal",
                "operation_id": tid,
                "status": res.get("status"),
                "elapsed_seconds": res.get("elapsed_seconds"),
            },
        )

    results = {}
    local_set = set(local_providers if local_providers is not None else LOCAL_PROVIDERS)
    waves = execution["execution_graph"]["waves"]
    for wave in waves:
        wave_ops = [
            next(o for o in job_package["operations"] if o["operation_id"] == tid)
            for tid in wave["tasks"]
        ]
        remote_ops = [op for op in wave_ops if op["binding"].get("provider") not in local_set]
        local_ops = [op for op in wave_ops if op["binding"].get("provider") in local_set]
        local_ops.sort(key=lambda op: (op.get("priority", 0), op.get("estimated_duration_seconds", 120)))

        # Remote operations in the same dependency wave run concurrently.
        wave_futures = {}
        for op in remote_ops:
            write_dispatch_event(op)
            wave_futures[op["operation_id"]] = execute_operation.submit(
                op, packages_by_id, live=live, project=project, manual_dir=manual_dir
            )

        # Local operations run one at a time, ordered by priority then duration.
        for op in local_ops:
            write_dispatch_event(op)
            try:
                results[op["operation_id"]] = execute_operation.submit(
                    op, packages_by_id, live=live, project=project, manual_dir=manual_dir
                ).result()
            except Exception as exc:
                results[op["operation_id"]] = {
                    "task_id": op["operation_id"],
                    "status": "failed",
                    "error": str(exc),
                    "output": None,
                }
            write_terminal_event(op["operation_id"], results[op["operation_id"]])

        for tid, fut in wave_futures.items():
            try:
                results[tid] = fut.result()
            except Exception as exc:
                results[tid] = {
                    "task_id": tid,
                    "status": "failed",
                    "error": str(exc),
                    "output": None,
                }
            write_terminal_event(tid, results[tid])

    result = {
        "run_id": run_id,
        "resolved_graph": str(resolved_path),
        "execution_graph": str(execution_graph_path),
        "job_package": str(job_path),
        "live": live,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "results": results,
    }
    result_path = run_dir / "result.json"
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)

    total_elapsed = time.time() - run_started_at
    status_summary = {}
    for res in results.values():
        status_summary[res["status"]] = status_summary.get(res["status"], 0) + 1
    provider_distribution = {}
    for res in results.values():
        provider = res.get("provider", "n/a")
        if res.get("status") != "skipped":
            provider_distribution[provider] = provider_distribution.get(provider, 0) + 1
    web_skipped = sum(1 for res in results.values() if res.get("status") == "skipped")
    local_scheduled = sum(
        1 for op in job_package["operations"] if op["binding"].get("provider") in local_set
    )
    wave_report = {w["id"]: w["tasks"] for w in waves}
    max_operations_in_wave = max(len(w["tasks"]) for w in waves) if waves else 0

    parallelism_report = {
        "run_id": run_id,
        "live": live,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "total_elapsed_seconds": round(total_elapsed, 3),
        "total_operations": len(job_package["operations"]),
        "waves_count": len(waves),
        "max_operations_in_wave": max_operations_in_wave,
        "operations_per_wave": wave_report,
        "provider_distribution": provider_distribution,
        "web_skipped": web_skipped,
        "local_scheduled": local_scheduled,
        "local_max_concurrent": 1,
        "status_summary": status_summary,
    }
    save_yaml(run_dir / "parallelism_report.yaml", parallelism_report)

    summary = "\n".join(
        f"- {tid}: {res.get('status')} ({res.get('provider', 'n/a')}/{res.get('model_id', 'n/a')})"
        for tid, res in results.items()
    )
    create_markdown_artifact(
        key="mw-orchestrate-summary",
        markdown=f"## Mind Weaver Orchestrate — {run_id}\n\n{summary}\n\nResult file: `{result_path}`",
        description="Execution summary from the mw-orchestrate flow",
    )

    logger.info("Result saved to %s", result_path)
    return results


def main():
    parser = argparse.ArgumentParser(
        description="Run a resolved execution graph end-to-end with Prefect"
    )
    parser.add_argument("resolved", type=Path, help="resolved_execution_graph.yaml")
    parser.add_argument(
        "--execution-graph",
        type=Path,
        required=True,
        help="execution_graph.yaml with dependencies",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default="execution/output-orchestrate",
        help="output directory",
    )
    parser.add_argument(
        "--live", action="store_true", help="make real provider calls (default dry-run)"
    )
    parser.add_argument(
        "--project", default="mind-weaver", help="project id for idempotency"
    )
    parser.add_argument(
        "--local-providers",
        default=",".join(LOCAL_PROVIDERS),
        help="comma-separated providers treated as local (queued, max 1 concurrent)",
    )
    args = parser.parse_args()

    if not args.resolved.exists():
        print(f"[FAIL] resolved graph not found: {args.resolved}", file=sys.stderr)
        return 1
    if not args.execution_graph.exists():
        print(f"[FAIL] execution graph not found: {args.execution_graph}", file=sys.stderr)
        return 1

    results = orchestrate_resolved_graph(
        args.resolved,
        args.execution_graph,
        args.output_dir,
        live=args.live,
        project=args.project,
        local_providers=set(args.local_providers.split(",")) if args.local_providers else set(),
    )
    for tid, res in results.items():
        print(f"{tid}: {res['status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
