# Mind Weaver — Human-in-the-Loop AI Orchestration

**AI work fails when the original objective gets lost between prompts, tools
and sessions — and the human ends up holding everything together.**

Mind Weaver keeps the main objective in focus, reduces the cognitive load on
the user, clarifies goals that are not yet clear even in the user's mind, and
challenges assumptions with constructive alternative viewpoints. Clarification,
multi-AI deliberation and planning come first; only after **explicit human
approval** does execution start, with persistent memory, journals and evidence
to avoid classic AI failure modes.

```
Objective → Clarification → Exploration & multi-AI deliberation → Planning
→ Explicit human approval → Controlled execution → Verification & evidence
```

The pipeline is conditional: simple informational requests do not need full
deliberation. Questions, objections and rulings are first-class workflow
objects, not chat noise — a gate that only understands yes/no just moves the
real review back into chat.

It is not a chatbot or an ordinary multi-agent wrapper. The human Director
keeps authority over intent, priorities, scope and acceptance; software handles
coordination, state, validation, retries, evidence and auditability.

This describes the project's governance intent, not a claim that every public
CLI path enforces a binding approval gate. The execution-graph demo below is a
dry-run and does not apply or test code.

**Applied to a real project.** Mind Weaver's private, evolving workflow is used to direct [Wanderlust: Triumph](https://github.com/Kurokasaiken/wanderlust-triumph-portfolio), an independent game developed over time. Wanderlust is not a controlled benchmark, and the public repository does not expose or independently verify the complete private process. Selected recorded cases describe what was demonstrated and what remains open.

> Portfolio provenance: developed through AI coding agents under the direction
> of Fausto Boni (requirements, architecture, constraints, acceptance). Not
> claimed: every line manually written, production deployment, live model quality.

Start with the [visual showcase](docs/showcase/README.md) for a runnable
walkthrough, diagrams and captured evidence.

Demo: three credential-free reproducible demonstrations below.

![Execution-graph demo evidence board (dry-run: `completed` labels are simulated, no provider calls, no patches)](docs/showcase/assets/execution-demo-board.png)

> The execution-graph demo is a dry-run. Its `completed` labels are simulated
> orchestration statuses: it sends no provider request, applies no code patch
> and does not run the sample task acceptance tests.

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
git clone https://github.com/Kurokasaiken/mind-weaver.git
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
