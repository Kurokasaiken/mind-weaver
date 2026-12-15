# Architecture

Mind Weaver is a coordination and governance layer around AI providers and host
agents. It intentionally does not replace the host agent or hide the human
decision-maker. Its architecture is organized around portable files, explicit
contracts and append-only evidence.

## Component overview

### 1. Planning and execution compilation

Primary files:

- `scripts/execution-strategist.py`
- `execution/validate.py`
- `execution/schemas/*.schema.yaml`

An implementation plan is a human/agent-authored YAML document. The compiler
turns it into an execution graph containing task packages, dependencies and
dependency waves. The validator checks the resulting YAML against the checked-in
schema and verifies routing profile references.

This separation matters: plan authoring, graph compilation and execution are
distinct operations with inspectable intermediate artifacts.

### 2. Endpoint catalog and routing

Primary files:

- `scripts/model-match.py`
- `scripts/resolve-execution-routing.py`
- `.mw/catalog/endpoints/*.yaml`
- `.mw/routing/profiles/*.yaml`

Endpoint metadata is separated from routing policy. Catalog entries record
facts such as context size, source, transport, session requirement and optional
cost/latency observations. Routing profiles express requirements and preference
ordering. The matcher resolves a profile to a concrete endpoint without embedding
provider choices throughout the workflow code.

### 3. Orchestration

Primary files:

- `scripts/mw-orchestrate.py`

The orchestrator builds a job package containing operation identity, endpoint
binding, retry policy, error policy, termination constraints and dependencies.
It uses Prefect to execute operations in dependency waves. Dry-run mode exercises
the same control flow without making provider calls; live mode dispatches to the
selected provider.

### 4. Reliability layer

Primary files:

- `scripts/operation_runner.py`
- `scripts/fan_in.py`
- `scripts/data_boundary.py`
- `scripts/quota_state.py`
- `scripts/run_logger.py`

This layer implements the operational semantics that make provider execution
inspectable and safer:

- retry policies;
- fail-closed treatment of side-effecting operations;
- stable attempt keys;
- terminal states including timeout and dead-letter;
- single accepted result per logical operation;
- late duplicate classification;
- per-component fan-in quorum;
- quota cooldown classification;
- persistent manifests, event logs and usage journals with secret redaction.

### 5. Provider abstraction

Primary file:

- `scripts/providers.py`

The provider layer supports several transport categories:

- OpenAI-compatible HTTP APIs;
- Anthropic Messages API;
- browser-backed web transport.

API calls include bounded retries for rate limiting and transient request
failures. Quota-classified failures can place a provider/model pair into a
cooldown so later calls are skipped without probing a known-exhausted provider.

### 6. Browser runtime and web providers

Primary files:

- `browser-runtime/core/browser.py`
- `browser-runtime/core/browser_session.py`
- `browser-runtime/core/runstate.py`
- `browser-runtime/adapters/*.py`
- `browser-runtime/runner.py`
- `scripts/mw-web-turn.py`
- `scripts/mw-pool.py`

Web providers are controlled through Chrome DevTools Protocol using Playwright.
Important mechanisms include:

- provider-specific adapter probes and dispatch logic;
- run-scoped tab binding rather than unsafe host-only reuse;
- provider browser pool slots, leases, heartbeats and orphan reclamation;
- persistent browser/debate state;
- typed failure and ambiguity handling.

This is the least portable layer because real provider UIs change. It is included
because it is a substantial part of the actual system and demonstrates browser
automation, concurrency control and operational safety engineering.

### 7. Persistent deliberation state

Primary files:

- `browser-runtime/core/runstate.py`
- `scripts/mw-web-turn.py`
- `scripts/mw-web-mcp-server.py`

A debate run stores authoritative data in append-only journals:

- `events.jsonl` for semantic run events;
- `conversations/<provider>.jsonl` for provider turns and attempts;
- artifact revisions such as `artifact-r001.md`.

`state.json` is a checkpoint derived from those journals. If it is missing or
stale it is rebuilt. Transition guards enforce mechanical preconditions such as:

- valid phase ordering;
- objections must reference real objection events;
- director answers must reference real questions;
- convergence requires a self-check, artifact hash, electorate acceptance and
  no open objections.

The state machine does not judge whether an objection is intelligent. It ensures
that the debate cannot skip required evidence or silently rewrite state.

### 8. MCP integration

Primary file:

- `scripts/mw-web-mcp-server.py`

The MCP adapter exposes typed tools for run creation, send, collect, record,
status, inspection and reconciliation. It validates run ids, provider names,
metadata shapes and file paths before invoking the underlying engine. Mutating
verbs are serialized and ambiguous engine outcomes are not blindly retried.
Secret-shaped values are redacted from structured output.

## Data flow

See [`../diagrams/execution-flow.mmd`](../diagrams/execution-flow.mmd).

```mermaid
sequenceDiagram
    participant D as Human Director
    participant P as Plan Compiler
    participant R as Endpoint Router
    participant O as Orchestrator
    participant X as Provider
    participant J as Evidence Journal

    D->>P: implementation plan
    P->>R: execution graph + routing profiles
    R-->>O: resolved endpoint bindings
    O->>O: job package + idempotency keys
    loop dependency waves
        O->>X: execute eligible operations
        X-->>O: success/failure/timeout
        O->>J: provider event and status evidence
    end
    J-->>D: auditable result for review
```

## Persistence model

The project prefers files and atomic replacement over hidden database state:
YAML for input/compiled artifacts, JSONL for append-only events, JSON for derived
checkpoints and reports. This matches the design constraint that a human or host
agent must be able to inspect, diff, version and recover state with ordinary
development tools.

## Human intervention points

The human Director remains part of the architecture:

- defines the implementation plan and acceptance criteria;
- answers debate questions;
- rules on objections that cannot be resolved mechanically;
- can override duplicate reconciliation explicitly;
- reviews terminal artifacts, provider events and execution evidence.

The software does not treat human input as an occasional prompt annotation. It
is part of the state model.
