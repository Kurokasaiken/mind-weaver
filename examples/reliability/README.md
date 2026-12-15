# Demo 2 — Retry, Idempotency, Dead-Letter and Reconciliation

This credential-free demo exercises the real reliability modules in `scripts/`.
Only the executor is a deterministic local simulator; the state machine and
policies under test are production implementation code.

## What it proves

- A pure operation can retry after a transient failure.
- Retry attempts receive deterministic idempotency-oriented attempt keys.
- A side-effecting operation without an explicit retry strategy is not blindly
  retried and is classified as dead-letter.
- Duplicate completed results do not overwrite the first accepted result.
- Fan-in reduction separates completed operations, dead letters, late results
  and per-component quorum.
- Evidence is persisted in run manifests and JSONL journals.

## Run

```bash
.venv/bin/python examples/reliability/reliability_demo.py
```

Expected key output:

```json
"pure_retry": {"state": "completed", "attempts": 2}
"side_effect_policy": {"state": "dead_letter"}
"reconciliation": {"accepted_attempt": "att-local-001", "late_attempts": ["att-remote-002"]}
```

The full evidence is written to `examples/reliability/output/reliability-run/`.
