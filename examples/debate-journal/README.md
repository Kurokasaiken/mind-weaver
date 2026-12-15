# Demo 3 — Persistent Debate Journal and Recovery

This demo uses the real `RunState` implementation used by browser-backed
multi-provider debates. It does not open a browser or call a provider; it writes
semantic records directly and then verifies the persistence contract.

## What it proves

- Debate runs have append-only semantic journals.
- Objections must be dispositioned before convergence.
- Convergence requires an artifact hash, a self-check and acceptance from the
  eligible electorate.
- `state.json` is only a checkpoint: it can be deleted and rebuilt from
  `events.jsonl` and artifact files.

## Run

```bash
.venv/bin/python examples/debate-journal/debate_journal_demo.py
```

Expected key output:

```json
"terminal_status_before_rebuild": "converged",
"terminal_status_after_rebuild": "converged",
"proof": "state.json was deleted and rebuilt from events.jsonl/artifact files"
```

Evidence is written under `examples/debate-journal/output/runs/journal-demo/`.

The demo refuses to overwrite an existing `journal-demo` directory. For a repeat
run, remove the ignored output directory or pass a fresh `--output-dir`; this is
deliberate evidence-preserving behavior rather than silent overwrite.
