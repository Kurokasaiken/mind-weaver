# Mind Weaver

## A human-directed way to coordinate AI work

Mind Weaver explores a structured way for multiple AI systems to collaborate
without taking decisions or ownership away from the human. It is not a chatbot
with several model buttons, and it is not a claim of fully autonomous agent
orchestration.

The working idea is simple: preserve the original intent, make plans and
dependencies inspectable, invite useful critique, and leave direction and
acceptance with the human. The repository is an open, progressive engineering
project; some of its more ambitious collaboration workflows remain
research-grade or dependent on external provider interfaces.

## Why this exists

Multi-step AI work can lose its objective between prompts, tools, agents and
sessions. People then carry the hidden state themselves: what was asked, what
changed, which tasks depend on others, and whether an apparent success was
actually verified.

Mind Weaver makes parts of that coordination explicit in files and run
evidence. Its public execution demo is a concrete, deliberately bounded example
of that approach.

## What the demo does today

The checked-in plan supplies the objective, task goals, dependencies, scopes,
acceptance criteria and routing profiles. The compiler packages those declared
tasks and derives dependency waves; it does **not** autonomously invent a task
breakdown or subtask list.

The executable demo then:

1. compiles the input plan into five task packages and three dependency waves;
2. validates the execution graph against the checked-in schema;
3. resolves routing profiles against the repository's illustrative endpoint
   catalog;
4. builds a job package and runs the dependency flow in Prefect dry-run mode;
5. writes inspectable run artifacts, including a result, provider-event log and
   parallelism report.

![Current execution-graph path (dry-run evidence composite, not product UI)](assets/current-flow.png)

### Evidence board

This board combines the checked-in synthetic input with outputs from an actual
local execution of the demo. It is an evidence composite, not a screenshot of a
Mind Weaver product UI.

![Input, compiled waves, validation, routing and dry-run evidence](assets/execution-demo-board.png)

The captured terminal output is available in
[`assets/demo-transcript.txt`](assets/demo-transcript.txt). It explicitly
declares the dry-run boundary: `"completed" states are simulated dry-run
outcomes; no provider request, no patch, no acceptance tests`.

The generated artifacts are written under `examples/execution-graph/output/`
when the demo is run.

## Important: dry-run is not completed work

The word `completed` printed for each task is the orchestrator's simulated
dry-run status. The `result.json` file records `live: false` and placeholder
outputs such as `<DRY-RUN response for AUTH-000>`.

This demo:

- sends no request to a model or provider;
- does not apply patches or modify the target code named in the plan;
- does not run the acceptance tests named in the plan;
- does not prove that a live endpoint, account or model can complete the work.

The OAuth plan and its `src/auth` / `src/ui` paths are synthetic sample input,
not an implementation included in this repository. Acceptance strings such as
`mvn test passes` are carried as plan metadata; the demo does not evaluate them.

Routing selects a binding from sample catalog metadata; it does not mean that
the selected model was contacted. A successful dry-run validates this
orchestration path only.

## Reproduce it

### Prerequisites

- Git.
- Python 3.11 or newer; Python 3.12 is the version recorded in the repository's
  clean-environment verification snapshot.
- Network access to install the repository's pinned Python dependencies.
- An available loopback port; Prefect starts and stops a temporary local server
  as part of orchestration.
- No provider credentials, browser session, Chrome/Chromium binary or paid API
  account is needed for this demo.

### Install and run

```bash
git clone https://github.com/Kurokasaiken/mind-weaver.git
cd mind-weaver
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev-lock.txt
./examples/execution-graph/run_demo.sh
```

Use the Python 3.11+ executable available on the machine (`python3`,
`python3.11` or `python3.12`) for `venv` creation. The runner uses
`.venv/bin/python` automatically when it exists. Dependency installation is
required: the demo uses the repository's locked dependencies, including Prefect.
It does not install a new project dependency or call an AI provider.
The Prefect server is local to the run; the demo runner sets `PREFECT_HOME`
under its output directory and disables Prefect analytics.

### Expected result

The exact timestamp, Prefect run name and selected catalog endpoint can vary.
The stable output includes:

```text
[INFO] generated 5 task packages, 3 waves
[OK] .../execution_graph.yaml is valid ...
[OK] resolved execution graph written to ...
AUTH-000: completed
AUTH-010: completed
AUTH-001: completed
AUTH-002: completed
AUTH-003: completed
[OK] .../job_package.yaml is valid ...
```

Read the task statuses as simulated because this command does not pass
`--live`. The actual membership is:

| Wave | Tasks |
|---|---|
| 1 | `AUTH-000`, `AUTH-010` |
| 2 | `AUTH-001` |
| 3 | `AUTH-002`, `AUTH-003` |

`examples/execution-graph/output/` contains the compiled graph, resolved graph,
Prefect run folder and evidence files. That output directory is generated by
the demo and is not a source-code patch.

## What works today

| Status | Current evidence / boundary |
|---|---|
| **IMPLEMENTED** | Plan-to-task-package compilation, dependency waves, execution-graph validation, sample-catalog endpoint resolution, dry-run orchestration and run evidence. The repository also contains tested retry, idempotency, reconciliation and persistent-journal components. |
| **EXPERIMENTAL** | Browser-backed provider sessions depend on third-party UI behavior. Multi-provider deliberation and intent-preservation workflows are research-grade/operational paths, not a single credential-free end-to-end demo. |
| **IN DEVELOPMENT** | The public status documentation does not label a capability with this status in the checked snapshot; this page does not infer one. |
| **PLANNED** | A more complete human-directed loop that connects review, a real approval boundary, host-agent code changes, target tests and evidence review is a possible direction—not a shipped feature or delivery commitment. |

Production deployment, provider quality, live browser reliability, multi-user
operation and autonomous coding are not claimed.

## Future direction (not implemented by this demo)

The dotted path below is a roadmap concept, not a promise that these controls
already exist as an enforced end-to-end workflow. In particular, the example
does not demonstrate a binding approval gate, patch application or target-test
execution.

![Illustrative future direction, clearly separate from the current demo](assets/roadmap-concept.png)

Editable Mermaid sources: [`current-flow.mmd`](current-flow.mmd) and
[`roadmap-concept.mmd`](roadmap-concept.mmd).

## Keep exploring

- [Repository README](../../README.md)
- [Architecture](../architecture.md)
- [Workflow guide](../workflows.md)
- [Reliability semantics](../reliability.md)
- [Security notes](../security.md)
- [Public-edition scope audit](../audit-and-scope.md)
- [Verification evidence](../verification.md)
- [Execution-graph example](../../examples/execution-graph/README.md)
- [Functional test suite](../../tests/)

Mind Weaver is open source under the [Apache License 2.0](../../LICENSE).
Feedback is most useful when it is specific: which artifact is unclear, what
would make the demo easier to reproduce, and which human decision boundary
should be made more explicit?
