# Mind Weaver — Human-in-the-Loop AI Orchestration Platform

Mind Weaver is a script-centric platform for coordinating multiple AI providers
and agents through explicit execution contracts, dependency-aware workflows,
persistent deliberation journals and human decision authority.

It is not a chatbot, prompt collection or autonomous agent replacement. The
central design constraint is that the human Director keeps authority over
intent, priorities, scope and acceptance, while software handles coordination,
state, validation, retries, evidence and auditability.

> **Portfolio provenance.** Mind Weaver was developed through AI coding agents
> under the direction of the product owner/system designer. The owner defined
> requirements, architectural direction, constraints and acceptance decisions;
> AI agents proposed and implemented code under review. This repository does
> not claim that the owner manually wrote every implementation line.

**Demo:** see the credential-free [Reproducible demonstrations](#reproducible-demonstrations).

## Why this project exists

Modern AI-assisted engineering often fails operationally rather than
intellectually: provider calls time out, duplicate side effects appear after
retries, parallel work loses provenance, web sessions expire, browser tabs are
reused incorrectly, and a human reviewer cannot reconstruct what happened.
Mind Weaver addresses those problems as first-class engineering concerns.

Key capabilities demonstrated here:

- Compile implementation plans into validated execution graphs.
- Resolve model/provider endpoints through catalog facts and routing policy.
- Execute dependency waves through Prefect with execution contracts.
- Apply retry, idempotency, dead-letter and late-result reconciliation rules.
- Persist run evidence in append-only journals and machine-readable reports.
- Coordinate browser-session providers through CDP with run-scoped tab leases.
- Persist multi-provider deliberation state with semantic transition guards.
- Expose a typed MCP adapter with input validation and secret redaction.
- Preserve human questions, rulings, objections and acceptance in the workflow.

## Architecture in one minute

```mermaid
flowchart LR
    Director[Human Director\nintent, priority, acceptance] --> Planner[Implementation Plan]
    Planner --> Compiler[execution-strategist\nplan compiler]
    Compiler --> Graph[Execution Graph\nvalidated YAML]
    Graph --> Router[Endpoint Router\ncatalog facts + routing profiles]
    Router --> Job[Job Package\nexecution contract]
    Job --> Orchestrator[Prefect Orchestrator\ndependency waves]
    Orchestrator --> Reliability[Operation Runner\nretry, idempotency, dead-letter]
    Reliability --> API[API Providers]
    Reliability --> Web[Web-Session Providers]
    Web --> BrowserRuntime[Browser Runtime\nCDP, tab leases, provider adapters]
    BrowserRuntime --> Journals[Debate Journals\nevents + conversations]
    Orchestrator --> Evidence[Run Evidence\nmanifest, logs, usage, reports]
    Director -. questions, rulings, acceptance .-> Journals
    Evidence -. audit and review .-> Director
```

The same diagram is stored in [`diagrams/architecture.mmd`](diagrams/architecture.mmd).
Detailed architecture: [`docs/architecture.md`](docs/architecture.md).

## Main execution flow

```text
implementation plan
  -> execution graph
  -> schema validation
  -> endpoint resolution
  -> job package with execution contract
  -> dependency-wave orchestration
  -> provider events / logs / result evidence
  -> human review
```

A concrete five-task example is included in
[`examples/execution-graph/implementation-plan.yaml`](examples/execution-graph/implementation-plan.yaml).

## Provider integration categories

| Category | Examples | Status |
|---|---|---|
| OpenAI-compatible API providers | Groq, Gemini OpenAI-compatible endpoint, OpenRouter | Implemented; live use requires API keys |
| Anthropic API | Claude models | Implemented; live use requires API key |
| Web-session providers | ChatGPT, Claude, Gemini, Grok, DeepSeek | Implemented through Playwright/CDP; experimental and sensitive to provider UI changes |
| MCP host integration | typed web-debate tools | Implemented; requires a compatible MCP host |

The sample catalog and routing profiles in `.mw/catalog/` and `.mw/routing/`
are non-secret, illustrative sample metadata rather than authoritative
provider capability measurements. Provider sessions, cookies and auth state are not in
this repository.

## Reproducible demonstrations

All three demos can run without paid AI credentials. Run them after the
installation steps below; `.venv/bin/python` is shown explicitly so activation is
not required.

### 1. Execution graph compilation and dry-run orchestration

```bash
./examples/execution-graph/run_demo.sh
```

Uses the real compiler, schema validator, endpoint router and Prefect
orchestrator. Provider calls are dry-run only. Expected terminal evidence
includes:

```text
[INFO] generated 5 task packages, 3 waves
AUTH-000: completed
AUTH-010: completed
AUTH-001: completed
AUTH-002: completed
AUTH-003: completed
```

`parallelism_report.yaml` records the same dependency waves and a maximum of
2 operations in a single wave in the validated dry run. See
[`examples/execution-graph/README.md`](examples/execution-graph/README.md).

### 2. Reliability semantics

```bash
.venv/bin/python examples/reliability/reliability_demo.py
```

Exercises the real retry, dead-letter, reconciliation, fan-in and journal
modules with a deterministic local executor. See
[`examples/reliability/README.md`](examples/reliability/README.md).

### 3. Persistent debate journal recovery

```bash
.venv/bin/python examples/debate-journal/debate_journal_demo.py
```

Uses the real `RunState` implementation. It creates semantic debate records,
converges an artifact, deletes `state.json` and rebuilds the checkpoint from
authoritative journals. See
[`examples/debate-journal/README.md`](examples/debate-journal/README.md).

## Installation

Python 3.11+ is recommended.

```bash
git clone <repository-url>
cd mind-weaver
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev-lock.txt
```

Browser-provider development additionally requires a Chrome/Chromium binary
and, for real web sessions, manually created provider sessions. Those sessions
are deliberately not included. See [`docs/development.md`](docs/development.md).

No paid credentials are required for the three credential-free demos above.

## Tests

```bash
source .venv/bin/activate
pytest
```

The public repository test suite is a selected subset of the original project
suite plus additional persistence tests. Exact results for the final validated
snapshot are recorded in [`docs/verification.md`](docs/verification.md).

## Repository map

```text
execution/          schemas and execution YAML validation
scripts/            planner, router, orchestrator, reliability, provider logic
browser-runtime/    CDP browser runtime, provider adapters, debate RunState
examples/           reproducible credential-free demonstrations
tests/              unit/integration tests for included components
docs/               architecture, decisions, workflows, reliability, security
diagrams/           Mermaid source diagrams
.mw/catalog/        sample endpoint metadata (non-secret)
.mw/routing/        routing profiles and matcher schema
.agents/skills/     operational web-debate protocol used by the MCP adapter
context/            runtime notes and provider quirks evidence
```

## Implementation status

| Area | Status |
|---|---|
| Execution graph compiler/validator | Implemented and tested |
| Dry-run dependency-wave orchestration | Implemented and tested |
| Retry/idempotency/reconciliation primitives | Implemented and tested |
| Run evidence logging/redaction | Implemented and tested |
| Browser pool and tab-binding logic | Implemented and tested |
| Debate journal state machine | Implemented and tested |
| Live API providers | Implemented; credential-dependent |
| Web-session providers | Implemented; experimental and UI-dependent |
| MCP adapter | Implemented; host-dependent |
| Iterative deliberation workflows | Implemented; research-grade/operational |
| Production deployment | Not claimed |

## Limitations

- This is a portfolio extraction of a private working system, not a managed
  product release.
- Browser automation depends on third-party web interfaces and can break when
  those interfaces change.
- Live provider behavior depends on account credentials, quotas, rate limits
  and provider availability.
- The portable demos intentionally prove orchestration, reliability and
  persistence without claiming live model quality.

## License

Mind Weaver is released under the [Apache License 2.0](LICENSE).

## Documentation

- [`docs/architecture.md`](docs/architecture.md)
- [`docs/design-decisions.md`](docs/design-decisions.md)
- [`docs/workflows.md`](docs/workflows.md)
- [`docs/reliability.md`](docs/reliability.md)
- [`docs/development.md`](docs/development.md)
- [`docs/security.md`](docs/security.md)
- [`docs/audit-and-scope.md`](docs/audit-and-scope.md)
- [`docs/licensing.md`](docs/licensing.md)
- [`docs/verification.md`](docs/verification.md)
