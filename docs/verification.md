# Verification Evidence

This file records the final clean-environment validation snapshot for the
portfolio edition. It intentionally distinguishes what was executed from what
remains credential- or environment-dependent.

## Environment

- Python: `3.12.13`
- Dependency install: `pip install -r requirements-dev-lock.txt`
- `pip check`: `No broken requirements found.`
- Platform used for validation: macOS local development environment
- CI workflow target: Ubuntu with Python 3.12 (`.github/workflows/test.yml`)

## Commands executed

```bash
python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements-dev-lock.txt
.venv/bin/pip check
.venv/bin/python -m compileall -q scripts browser-runtime execution examples tests
.venv/bin/python -m pytest --tb=short
./examples/execution-graph/run_demo.sh
.venv/bin/python examples/reliability/reliability_demo.py
.venv/bin/python examples/debate-journal/debate_journal_demo.py
```

## Exact results

### Compilation

```text
compileall-ok
```

### Unit and integration tests

```text
104 passed, 1 warning in 16.72s
```

The warning is a third-party `pydantic_settings` forward-reference warning
(`IncompleteFieldDefinitionWarning` for `lifespan`). It does not indicate a
failing Mind Weaver test.

### Demo 1 — execution graph and dry-run orchestration

Observed key output:

```text
[INFO] generated 5 task packages, 3 waves
AUTH-000: completed
AUTH-010: completed
AUTH-001: completed
AUTH-002: completed
AUTH-003: completed
[OK] .../job_package.yaml is valid against .../execution/schemas/job_package.schema.yaml
```

Evidence properties verified in generated files:

- 5 operations completed in dry-run mode;
- dependency waves were `[AUTH-000, AUTH-010]`, `[AUTH-001]`,
  `[AUTH-002, AUTH-003]`;
- `max_operations_in_wave: 2`;
- `provider_events.jsonl` records dispatch before terminal events per wave;
- `job_package.yaml` validates against the checked-in job-package schema;
- Prefect metadata was isolated under the demo output directory.

This demo does not call paid AI APIs.

### Demo 2 — reliability semantics

Observed key output:

```json
{
  "pure_retry": {"state": "completed", "attempts": 2},
  "side_effect_policy": {"state": "dead_letter"},
  "reconciliation": {
    "accepted_attempt": "att-local-001",
    "late_attempts": ["att-remote-002"]
  }
}
```

The fan-in evidence shows the pure operation completed, the side-effecting
operation dead-lettered, the duplicate completion was classified as late, and
the connected component did not meet quorum because one operation was missing.

This demo uses a deterministic local executor; it does not claim external
provider reliability.

### Demo 3 — debate journal checkpoint recovery

Observed key output:

```json
{
  "terminal_status_before_rebuild": "converged",
  "terminal_status_after_rebuild": "converged",
  "event_count": 12,
  "artifact": {
    "file": "artifact-r001.md",
    "sha256": "ebc39230af7dedc053bc1c7e081825bfa3a6df9b140e38f22ad3ba91aac8dc0e"
  },
  "open_questions": []
}
```

The demo deletes the derived `state.json` checkpoint and rebuilds it from the
authoritative journals. It does not automate a browser or contact a provider.

## Not verified in the credential-free validation

- live API calls to Groq, Gemini, OpenRouter or Anthropic;
- live browser sessions for ChatGPT, Claude, Gemini, Grok or DeepSeek;
- MCP operation inside a specific third-party MCP host;
- provider selector correctness against current live provider DOMs;
- production deployment, service uptime, performance benchmarks or multi-user
  operation.

Those limitations are intentional and are reflected in the implementation-status
tables in `README.md` and `docs/audit-and-scope.md`.

## Publication-oriented static checks

- Markdown local-link check over README, docs, examples, `.agents`, `.mw` and
  `context`: 26 Markdown files, 0 missing local links.
- YAML/JSON parse check over candidate files: passed.
- Personal-path/account scan: no personal absolute paths, email addresses or
  private project identifiers found in candidate files. The only repository-name
  hit is the expected `cd mind-weaver-portfolio` installation example.
- URL scan: only expected provider/API/CDP URLs and test conversation examples.
- `detect-secrets` 1.5.0 over git-tracked candidate files: 5 findings, all
  manually reviewed as false positives — one published artifact SHA-256 in this
  file and intentional dummy redaction fixtures in tests. No real credential was
  identified.
- Runtime output, `.venv`, caches, `.env`, provider sessions, browser profiles,
  `.mw/runs/`, `.mw/tmp/`, `.mw/providers/`, manual-dispatch queues and local
  deliberation inputs are excluded by `.gitignore` and are not part of the
  staged candidate file set.
