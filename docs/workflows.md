# Workflows

## 1. Implementation-plan to dependency-wave execution

### Inputs

- `implementation-plan.yaml` — task goals, file scope, acceptance criteria and
  optional dependencies.
- `.mw/routing/profiles/*.yaml` — routing requirements/preferences.
- `.mw/catalog/endpoints/*.yaml` — endpoint facts.

### Steps

1. Compile the plan:

   ```bash
   .venv/bin/python scripts/execution-strategist.py \
     examples/execution-graph/implementation-plan.yaml \
     --output-dir examples/execution-graph/output
   ```

2. Validate the compiled graph:

   ```bash
   .venv/bin/python execution/validate.py \
     examples/execution-graph/output/execution_graph.yaml \
     --type execution_graph
   ```

3. Resolve endpoint bindings:

   ```bash
   .venv/bin/python scripts/resolve-execution-routing.py \
     examples/execution-graph/output/execution_graph.yaml \
     --output examples/execution-graph/output/resolved_execution_graph.yaml
   ```

4. Orchestrate dependency waves in dry-run mode. Isolate Prefect metadata
   when running outside the demo script:

   ```bash
   export PREFECT_HOME="$PWD/examples/execution-graph/output/prefect-home"
   .venv/bin/python scripts/mw-orchestrate.py \
     examples/execution-graph/output/resolved_execution_graph.yaml \
     --execution-graph examples/execution-graph/output/execution_graph.yaml \
     --output-dir examples/execution-graph/output/orchestrated
   ```

### Outputs

- `execution_graph.yaml` — normalized tasks and dependency waves.
- `resolved_execution_graph.yaml` — selected endpoint per task.
- `job_package.yaml` — execution contract with operation identity and policy,
  validated against `execution/schemas/job_package.schema.yaml`.
- `provider_events.jsonl` — provider dispatch/audit events.
- `parallelism_report.yaml` — wave scheduling and provider-distribution evidence.
- `result.json` — terminal operation states.

### Human decision points

- Approve the implementation plan.
- Interpret dry-run/live evidence.
- Decide whether failures are retryable, acceptable or require redesign.

## 2. Reliability-controlled operation execution

The reliability layer is normally used by orchestration code, but it can also be
embedded directly. The public demo uses:

- `Operation` and `enforce` from `data_boundary.py`;
- `run_with_retry` and `reconcile_attempts` from `operation_runner.py`;
- `reduce_run` from `fan_in.py`;
- `RunManifest`, `log_event` and JSONL evidence from `run_logger.py`.

Flow:

1. Validate that an operation may be dispatched to a destination.
2. Execute with a retry policy.
3. Refuse retry for side-effecting operations without an explicit strategy.
4. Reconcile local/remote/duplicate completions.
5. Reduce the run into completed, dead-letter, pending and late-result sets.
6. Persist evidence for review.

## 3. Persistent multi-provider web deliberation

Real web deliberation is operational and requires provider sessions. The state
model is nevertheless testable without browser access.

Conceptual flow:

1. Create a run with a provider electorate.
2. Enter clarification, then debate, then convergence.
3. Provider turns are journaled with turn ids, attempt ids, prompt hashes and
   conversation URLs.
4. Objections are semantic records. They must be dispositioned before terminal
   convergence.
5. Director questions and answers are correlated by event sequence number.
6. Artifact revisions are content-hashed.
7. Convergence requires:
   - a self-check record;
   - current artifact hash;
   - acceptance by every eligible provider;
   - no undispositioned objections.
8. Terminal states include `converged`, `decision_memo` and `aborted`.

The browser transport adds additional safety rules:

- exact conversation identity for tab binding;
- reconcile-before-send after an uncertain physical attempt;
- no intentional duplicate send when the prompt is already visible;
- typed failure/ambiguity instead of blind retry.

## 4. MCP-mediated debate tools

`mw-web-mcp-server.py` exposes typed tools over MCP. It validates inputs before
invoking the engine and returns structured errors such as `INVALID_INPUT`,
`SERVER_CONFIG`, `ENGINE_TIMEOUT` and `ENGINE_OUTPUT_INVALID`.

Mutating verbs are serialized inside the server process. This reduces the risk of
two host agents concurrently mutating the same run through the same MCP server.

## 5. Live provider execution

Live provider execution is intentionally not a default demo. To use it:

1. Create `.env` from `.env.example` and add only the credentials needed.
2. Confirm that provider/model availability in `.mw/catalog/` is current.
3. Run the execution demo with `--live` only after reviewing the job package and
   cost ceilings.
4. Inspect `provider_events.jsonl`, `usage.jsonl` where present and `result.json`.

The public edition does not include browser cookies, account sessions or private
provider state.
