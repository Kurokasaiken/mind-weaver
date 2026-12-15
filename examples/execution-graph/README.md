# Demo 1 — Execution Graph Compilation and Dry-Run Orchestration

This demo uses the real planner, schema validator, endpoint router and Prefect
orchestrator. It does **not** call paid AI APIs because the orchestrator is run
without `--live`.

## What it proves

- An implementation plan compiles into a dependency-aware execution graph.
- The graph validates against the checked-in schema.
- Routing profiles resolve to concrete catalogued endpoints.
- The orchestrator builds a job package with execution-contract data and
  idempotency keys.
- Tasks execute in dependency waves, with independent tasks in the same wave
  executing concurrently, and write auditable evidence.

## Run

From the repository root:

```bash
./examples/execution-graph/run_demo.sh
```

Equivalent explicit commands are inside the script. Expected output includes:

```text
[OK] execution graph: examples/execution-graph/output/execution_graph.yaml
[INFO] generated 5 task packages, 3 waves
[OK] examples/execution-graph/output/execution_graph.yaml is valid ...
[OK] resolved execution graph written to ...
AUTH-000: completed
AUTH-010: completed
AUTH-001: completed
AUTH-002: completed
AUTH-003: completed
```

The exact selected endpoint can change when the sample catalog changes. In the
dry run, no request is sent to that endpoint. The script also isolates Prefect
metadata under `output/prefect-home` so it does not depend on a pre-existing
user-level Prefect database.

## Evidence files

Inspect `examples/execution-graph/output/orchestrated/<run-id>/` for:

- `job_package.yaml` — operation bindings, retry policy, termination contract,
  idempotency keys; validated against `execution/schemas/job_package.schema.yaml`.
- `provider_events.jsonl` — provider dispatch/audit events.
- `parallelism_report.yaml` — wave count, maximum operations per wave and provider distribution.
- `result.json` — per-operation terminal status.

## Credential-free boundary

The dry run verifies the orchestration and evidence pipeline. It does not prove
that a live provider account can execute the same tasks. Live execution is an
operational mode documented in `docs/development.md`.
