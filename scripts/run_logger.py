#!/usr/bin/env python3
"""Persistent run logger: manifest, evidence, log and usage with secret redaction."""

import json
import re
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass
class RunManifest:
    run_id: str
    job_package: str
    started_at: str
    director: str
    retention_days: int = 30
    cost_ceiling_tokens: int | None = None
    cost_ceiling_dollars: float | None = None


def redact_secrets(text: str, secret_names: list[str]) -> str:
    """Replace known secret values/names and plausible credential patterns with `***`.

    `secret_names` is retained for backward compatibility: entries are exact
    strings to redact, whether they are secret values or sensitive identifiers.
    Pattern-based redaction is defense in depth and does not make secret logging
    acceptable.
    """
    redacted = text
    for name in secret_names:
        if name:
            redacted = redacted.replace(name, "***")

    key_value = re.compile(
        r"(?i)\b(api[_-]?key|authorization|cookie|password|secret|token)\b"
        r"(\s*[=:]\s*)([^\s,;]+)"
    )
    redacted = key_value.sub(r"\1\2***", redacted)

    token_patterns = [
        r"\bsk-proj-[a-zA-Z0-9\-_]{20,}\b",
        r"\bsk-[a-zA-Z0-9]{24,}\b",
        r"\bghp_[a-zA-Z0-9]{20,}\b",
        r"\bgithub_pat_[a-zA-Z0-9_]{20,}\b",
        r"\bxox[baprs]-[a-zA-Z0-9-]{10,}\b",
        r"\bya29\.[a-zA-Z0-9\-_]{20,}\b",
        r"(?i)\bBearer\s+[a-zA-Z0-9.\-_]{12,}\b",
    ]
    for pattern in token_patterns:
        redacted = re.sub(pattern, "***", redacted)
    return redacted


def write_manifest(run_dir: Path, manifest: RunManifest) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "manifest.json").write_text(
        json.dumps(asdict(manifest), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def append_record(run_dir: Path, name: str, record: dict) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / f"{name}.jsonl"
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def log_event(run_dir: Path, level: str, message: str, secret_names: list[str] | None = None) -> None:
    safe = redact_secrets(message, secret_names or [])
    append_record(
        run_dir,
        "log",
        {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": level,
            "message": safe,
        },
    )


def record_usage(
    run_dir: Path,
    operation_id: str,
    provider: str,
    model: str,
    tokens: dict,
    duration_ms: float | None = None,
    error: str | None = None,
    clarifications: int = 0,
    files: list[str] | None = None,
) -> None:
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "operation_id": operation_id,
        "provider": provider,
        "model": model,
        "tokens": tokens,
        "duration_ms": duration_ms,
    }
    if error:
        record["error"] = error
    if clarifications:
        record["clarifications"] = clarifications
    if files:
        record["files"] = files
    append_record(run_dir, "usage", record)


def log_provider_event(
    events_dir: Path,
    provider: str,
    model: str,
    status: str,
    duration_ms: int | None = None,
    error: str | None = None,
    text: str | None = None,
) -> None:
    """Append a web provider dispatch event to provider_events.jsonl."""
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "provider": provider,
        "model": model,
        "status": status,
        "duration_ms": duration_ms,
    }
    if error:
        record["error"] = error
    if text:
        record["text_preview"] = text[:200]
    append_record(events_dir, "provider_events", record)


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        run_dir = Path(td) / "run-001"
        manifest = RunManifest(
            run_id="run-001",
            job_package="job/test.yaml",
            started_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            director="operator",
            cost_ceiling_dollars=1.0,
        )
        write_manifest(run_dir, manifest)
        log_event(run_dir, "INFO", "Run started with sk-abc123", secret_names=["MY_SECRET"])
        record_usage(run_dir, "op-001", "groq", "openai/gpt-oss-120b", {"prompt": 100, "completion": 50}, duration_ms=123.0)
        append_record(run_dir, "evidence", {"operation_id": "op-001", "state": "completed"})

        print((run_dir / "manifest.json").read_text(encoding="utf-8"))
        for name in ["log", "usage", "evidence"]:
            path = run_dir / f"{name}.jsonl"
            print(f"--- {name}.jsonl ---")
            print(path.read_text(encoding="utf-8"))
