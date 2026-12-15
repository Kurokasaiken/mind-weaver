#!/usr/bin/env python3
"""Credential-free persistent debate-journal demo.

This uses the real RunState implementation used by browser-backed web debates.
No browser or provider account is opened: the demo writes semantic records and
artifact revisions directly, then deletes the derived checkpoint and rebuilds it
from the authoritative journals.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "browser-runtime"))

from core.runstate import RunState  # noqa: E402


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "examples" / "debate-journal" / "output",
    )
    args = parser.parse_args()

    base = args.output_dir / "runs"
    run_id = "journal-demo"
    run_dir = base / run_id
    if run_dir.exists():
        print(f"Refusing to overwrite existing demo run: {run_dir}", file=sys.stderr)
        print("Remove examples/debate-journal/output or choose another --output-dir.", file=sys.stderr)
        return 2

    providers = ["chatgpt", "claude", "gemini"]
    run = RunState.create(run_id, providers, base=base)
    run.append_record("electorate_init", {"providers": providers})
    run.append_record("phase_transition", {"from": "clarification", "to": "debate"})

    objection = run.append_record(
        "objection",
        {"provider": "claude", "claim_ref": "artifact-scope", "text": "The artifact must state credential boundaries."},
    )
    run.append_record(
        "disposition",
        {"objection_ref": objection["seq"], "resolution": "accepted; boundary section added"},
    )

    artifact = """# Demo Artifact\n\n## Credential boundary\n\nThis artifact was produced without provider credentials. It demonstrates journal persistence and transition guards, not live model quality.\n"""
    (run_dir / "artifact-r001.md").write_text(artifact, encoding="utf-8")
    artifact_hash = sha256(artifact)

    run.append_record(
        "self_check",
        {
            "counterargument": "A checkpoint could hide journal corruption or missing acceptance.",
            "rebuttal": "The checkpoint is deleted and rebuilt from events.jsonl plus artifact hashes.",
        },
    )
    for provider in providers:
        run.append_record("acceptance", {"provider": provider, "artifact_rev_hash": artifact_hash})

    run.append_record("phase_transition", {"from": "debate", "to": "convergence"})
    run.append_record("converged", {"artifact_rev_hash": artifact_hash})

    # The important recovery property: delete the derived checkpoint and prove
    # that the same terminal state can be rebuilt from authoritative journals.
    checkpoint = run_dir / "state.json"
    checkpoint_before = json.loads(checkpoint.read_text(encoding="utf-8"))
    checkpoint.unlink()
    reopened = RunState.open(run_id, base=base)
    rebuilt = reopened.load()

    summary = {
        "credential_free": True,
        "run_id": run_id,
        "terminal_status_before_rebuild": checkpoint_before["run_status"],
        "terminal_status_after_rebuild": rebuilt["run_status"],
        "event_count": rebuilt["event_count"],
        "artifact": rebuilt["artifact"],
        "providers": rebuilt["providers"],
        "open_questions": rebuilt["open_questions"],
        "proof": "state.json was deleted and rebuilt from events.jsonl/artifact files",
    }
    (run_dir / "demo-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"\nDemo completed. Journal evidence written under: {run_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
