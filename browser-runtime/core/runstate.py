"""Run state layer for mw-web-debate.

Journals are authoritative; `state.json` is a derived checkpoint rebuilt from
them. Lock ownership is verified by pid + process start-time + nonce so PID
reuse cannot produce a false owner. No debate semantics live here.
"""

import hashlib
import json
import os
import re
import secrets
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit


def _same_conv(a: str, b: str) -> bool:
    """host + path equality; volatile query params (grok ?rid=) ignored."""
    pa, pb = urlsplit(a or ""), urlsplit(b or "")
    return (
        pa.netloc == pb.netloc
        and pa.path.rstrip("/") == pb.path.rstrip("/")
        and pa.path.rstrip("/") != ""
    )

SCHEMA_VERSION = 1
MAX_ATTEMPTS_PER_TURN = 5
MAX_ROUNDS = 10

ROOT = Path(__file__).resolve().parents[2]
RUNS_DIR = ROOT / ".mw" / "runs"

# ---------------------------------------------------------------------------
# Semantic record kinds (events.jsonl) — spec-v3 evidence-shape validation.
# The tool validates fields/correlation/transition preconditions, never
# content quality (objection validity, rebuttal intelligence, artifact
# correctness stay orchestrator conventions).
# ---------------------------------------------------------------------------

RECORD_SCHEMAS: Dict[str, List[str]] = {
    "electorate_init": ["providers"],
    "electorate_change": ["provider", "action", "reason"],
    "objection": ["provider", "claim_ref"],
    "disposition": ["objection_ref", "resolution"],
    "acceptance": ["provider", "artifact_rev_hash"],
    "self_check": ["counterargument", "rebuttal"],
    "phase_transition": ["from", "to"],
    "director_question": ["question"],
    "director_answer": ["question_ref"],
    "turn_resolution": ["turn_id", "ruling"],
    "reseed": ["provider", "old_url", "carryover"],
    "converged": ["artifact_rev_hash"],
    "decision_memo": ["reason"],
    "limit_exceeded": ["detail"],
    "aborted": ["reason"],
}

REMOVAL_REASONS = ("provider_dead", "director_directive")
PHASE_ORDER = ["clarification", "debate", "convergence"]
TERMINAL_STATUS = ("converged", "decision_memo", "aborted")


class RunError(Exception):
    """Typed run-layer failure; `status` is emitted in the JSON result."""

    def __init__(self, status: str, error: str):
        super().__init__(error)
        self.status = status
        self.error = error


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prompt_hash(prompt: str) -> str:
    return _sha256(prompt.strip())


def fingerprint(provider: str, turn_id: str, attempt_id: str, meta: Dict[str, Any], phash: str) -> str:
    canonical = json.dumps(
        {
            "turn_id": turn_id,
            "attempt_id": attempt_id,
            "provider": provider,
            "phase": meta.get("phase"),
            "round": meta.get("round"),
            "kind": meta.get("kind"),
            "prompt_hash": phash,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return _sha256(canonical)


def _proc_start(pid: int) -> Optional[str]:
    """Process start time string, or None if the pid is not alive."""
    try:
        out = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
        return out.stdout.strip() or None
    except Exception:
        return None


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def _append_jsonl(path: Path, record: Dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


class RunState:
    """One debate run under .mw/runs/<run-id>/."""

    def __init__(self, path: Path):
        self.path = path
        self.events_path = path / "events.jsonl"
        self.state_path = path / "state.json"
        self.lock_path = path / "lock"
        self.conv_dir = path / "conversations"
        self._lock_nonce: Optional[str] = None

    # --- lifecycle -------------------------------------------------------

    @classmethod
    def create(cls, run_id: str, providers: List[str], base: Path = RUNS_DIR) -> "RunState":
        path = base / run_id
        if path.exists():
            raise RunError("RUN_EXISTS", f"run dir already exists: {path}")
        (path / "conversations").mkdir(parents=True)
        run = cls(path)
        run.append_event(
            "run_created",
            {"providers": providers, "schema_version": SCHEMA_VERSION},
        )
        run.sync()
        return run

    @classmethod
    def open(cls, run_id: str, base: Path = RUNS_DIR) -> "RunState":
        path = base / run_id
        if not (path / "state.json").exists() and not (path / "events.jsonl").exists():
            raise RunError("RUN_NOT_FOUND", f"no run at {path}")
        (path / "conversations").mkdir(exist_ok=True)
        return cls(path)

    # --- lock ------------------------------------------------------------

    def _owner_alive(self, lock: Dict[str, Any]) -> bool:
        pid = lock.get("pid")
        if not isinstance(pid, int):
            return False
        start = _proc_start(pid)
        return start is not None and start == lock.get("start")

    def acquire_lock(self) -> None:
        nonce = secrets.token_hex(8)
        token = {
            "pid": os.getpid(),
            "start": _proc_start(os.getpid()),
            "run_id": self.path.name,
            "nonce": nonce,
        }
        for _ in range(2):
            try:
                fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w") as fh:
                    json.dump(token, fh)
                self._lock_nonce = nonce
                return
            except FileExistsError:
                try:
                    existing = json.loads(self.lock_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    existing = {}
                if self._owner_alive(existing):
                    raise RunError(
                        "LOCKED",
                        f"run locked by pid {existing.get('pid')} "
                        f"(nonce {existing.get('nonce')})",
                    )
                # Stale lock: owner process is gone (or pid reused under a
                # different start time). Reclaim once.
                self.lock_path.unlink(missing_ok=True)
        raise RunError("LOCKED", "could not reclaim stale lock")

    def release_lock(self) -> None:
        if self._lock_nonce is None:
            return
        try:
            existing = json.loads(self.lock_path.read_text(encoding="utf-8"))
            if existing.get("nonce") == self._lock_nonce:
                self.lock_path.unlink(missing_ok=True)
        except OSError:
            pass
        self._lock_nonce = None

    # --- journals ----------------------------------------------------------

    def append_event(self, kind: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        record = {
            "v": SCHEMA_VERSION,
            "ts": _now(),
            "seq": len(self.events()) + 1,
            "kind": kind,
        }
        record.update(payload)
        _append_jsonl(self.events_path, record)
        return record

    def append_turn(self, provider: str, record: Dict[str, Any]) -> Dict[str, Any]:
        record = {"v": SCHEMA_VERSION, "ts": _now(), **record}
        _append_jsonl(self.conv_dir / f"{provider}.jsonl", record)
        return record

    def events(self) -> List[Dict[str, Any]]:
        return _read_jsonl(self.events_path)

    # --- semantic records (spec-v3 evidence-shape validation) ---------------

    def _eligible_set(self, events: List[Dict[str, Any]]) -> set:
        eligible = set()
        for ev in events:
            if ev["kind"] == "electorate_init":
                eligible = set(ev.get("providers", []))
            elif ev["kind"] == "electorate_change":
                if ev.get("action") == "remove":
                    eligible.discard(ev.get("provider"))
                elif ev.get("action") == "add":
                    eligible.add(ev.get("provider"))
        return eligible

    def _open_objections(self, events: List[Dict[str, Any]]) -> List[int]:
        objections = {ev["seq"] for ev in events if ev["kind"] == "objection"}
        dispositioned = {
            ev.get("objection_ref") for ev in events if ev["kind"] == "disposition"
        }
        return sorted(objections - dispositioned)

    def _phase(self, events: List[Dict[str, Any]]) -> str:
        phase = "clarification"
        for ev in events:
            if ev["kind"] == "phase_transition":
                phase = ev.get("to", phase)
        return phase

    def current_artifact(self):
        """Latest artifact-rNNN.md revision + sha256, or (None, None)."""
        files = sorted(
            self.path.glob("artifact-r*.md"),
            key=lambda f: int(
                "".join(c for c in f.stem if c.isdigit()) or 0
            ),
        )
        if not files:
            return None, None
        latest = files[-1]
        return latest.name, _sha256(latest.read_text(encoding="utf-8"))

    def _find_event(self, kind: str, seq: int) -> Optional[Dict[str, Any]]:
        for ev in self.events():
            if ev["kind"] == kind and ev.get("seq") == seq:
                return ev
        return None

    def _turn_exists(self, turn_id: str) -> bool:
        for f in self.conv_dir.glob("*.jsonl"):
            if any(t.get("turn_id") == turn_id for t in _read_jsonl(f)):
                return True
        return False

    def _guard_record(self, kind: str, payload: Dict[str, Any]) -> None:
        """Transition precondition catalogue (spec-v3). Mechanical shape
        checks only — no judgment on content quality."""
        events = self.events()

        if kind == "electorate_change":
            if payload.get("action") not in ("add", "remove"):
                raise RunError("RECORD_SHAPE", "electorate_change.action must be add|remove")
            if payload.get("reason") not in REMOVAL_REASONS:
                raise RunError(
                    "RECORD_SHAPE",
                    f"electorate_change.reason must be one of {REMOVAL_REASONS}",
                )
            if payload["action"] == "add" and payload["reason"] != "director_directive":
                raise RunError(
                    "PRECONDITION_FAILED",
                    "electorate additions require reason=director_directive",
                )
            if payload["action"] == "remove":
                # A provider cannot be dropped while its objections are
                # outstanding: every one must be dispositioned first.
                open_obj = {
                    ev["seq"]
                    for ev in events
                    if ev["kind"] == "objection"
                    and ev.get("provider") == payload["provider"]
                }
                dispositioned = {
                    ev.get("objection_ref")
                    for ev in events
                    if ev["kind"] == "disposition"
                }
                outstanding = open_obj - dispositioned
                declared = set(payload.get("dispositions") or [])
                if not outstanding.issubset(declared):
                    raise RunError(
                        "PRECONDITION_FAILED",
                        f"provider {payload['provider']} has undispositioned "
                        f"objections {sorted(outstanding - declared)}; "
                        "disposition them first or escalate to decision_memo",
                    )

        elif kind == "phase_transition":
            current = self._phase(events)
            if payload.get("from") != current:
                raise RunError(
                    "PRECONDITION_FAILED",
                    f"phase is '{current}', record claims 'from={payload.get('from')}'",
                )
            allowed = {
                "clarification": {"debate"},
                "debate": {"convergence"},
                "convergence": set(),
            }
            if payload.get("to") not in allowed.get(current, set()):
                raise RunError(
                    "PRECONDITION_FAILED",
                    f"invalid phase transition {current} -> {payload.get('to')}",
                )

        elif kind == "disposition":
            ref = payload.get("objection_ref")
            if not isinstance(ref, int) or not self._find_event("objection", ref):
                raise RunError(
                    "PRECONDITION_FAILED",
                    f"objection_ref {ref} does not reference an objection record",
                )

        elif kind == "director_answer":
            ref = payload.get("question_ref")
            if not isinstance(ref, int) or not self._find_event("director_question", ref):
                raise RunError(
                    "PRECONDITION_FAILED",
                    f"question_ref {ref} does not reference a director_question",
                )

        elif kind == "turn_resolution":
            if not self._turn_exists(payload["turn_id"]):
                raise RunError(
                    "PRECONDITION_FAILED",
                    f"turn_resolution for unknown turn {payload['turn_id']}",
                )

        elif kind == "reseed":
            recorded = self.load().get("conversation_urls", {}).get(payload["provider"])
            if recorded and recorded != payload["old_url"]:
                raise RunError(
                    "PRECONDITION_FAILED",
                    f"reseed old_url {payload['old_url']} != recorded {recorded}",
                )

        elif kind == "converged":
            if not any(ev["kind"] == "self_check" for ev in events):
                raise RunError(
                    "PRECONDITION_FAILED", "converged requires a self_check record"
                )
            eligible = self._eligible_set(events)
            if not eligible:
                raise RunError(
                    "PRECONDITION_FAILED",
                    "converged requires an electorate_init record",
                )
            rev, rev_hash = self.current_artifact()
            if rev_hash is None:
                raise RunError(
                    "PRECONDITION_FAILED", "no artifact-rNNN.md in the run dir"
                )
            if payload["artifact_rev_hash"] != rev_hash:
                raise RunError(
                    "PRECONDITION_FAILED",
                    f"converged hash {payload['artifact_rev_hash'][:12]}… != "
                    f"current artifact {rev} sha256 {rev_hash[:12]}…",
                )
            accepted = {
                ev["provider"]
                for ev in events
                if ev["kind"] == "acceptance"
                and ev.get("artifact_rev_hash") == rev_hash
            }
            missing = eligible - accepted
            if missing:
                raise RunError(
                    "PRECONDITION_FAILED",
                    f"missing acceptance of {rev_hash[:12]}… from {sorted(missing)}",
                )
            open_obj = self._open_objections(events)
            if open_obj:
                raise RunError(
                    "PRECONDITION_FAILED",
                    f"{len(open_obj)} undispositioned objections: {open_obj}",
                )

    def append_record(self, kind: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Validate shape + transition guards, then append to events.jsonl."""
        if kind not in RECORD_SCHEMAS:
            raise RunError(
                "UNKNOWN_RECORD", f"unknown record kind '{kind}' (known: {sorted(RECORD_SCHEMAS)})"
            )
        missing = [
            f for f in RECORD_SCHEMAS[kind] if payload.get(f) in (None, "")
        ]
        if missing:
            raise RunError(
                "RECORD_SHAPE", f"{kind} missing required fields: {missing}"
            )
        self._guard_record(kind, payload)
        record = self.append_event(kind, payload)
        if kind in TERMINAL_STATUS:
            self.append_event("run_status", {"status": kind})
            self.sync()
            self.write_report()
        else:
            self.sync()
        return record

    # --- audit surface --------------------------------------------------------

    SYNTHESIS_HEADINGS = ("Converge", "Diverge", "Only one model surfaced")
    SYNTHESIS_PLACEHOLDER = "(not written)"

    def _preserved_synthesis(self, report: Path) -> dict:
        """Merge rule: bodies ≠ placeholder survive regenerate; placeholder/missing get it."""
        bodies = {}
        if report.exists():
            text = report.read_text(encoding="utf-8")
            parts = re.split(r"(?m)^## ", text)
            for part in parts[1:]:
                head, _, body = part.partition("\n")
                bodies[head.strip()] = body.strip()
        return {
            h: bodies.get(h) if bodies.get(h) and bodies[h] != self.SYNTHESIS_PLACEHOLDER else self.SYNTHESIS_PLACEHOLDER
            for h in self.SYNTHESIS_HEADINGS
        }

    def write_report(self) -> Path:
        """report.md — post-hoc audit surface on terminal states."""
        events = self.events()
        state = self.sync()
        lines = [
            f"# Run report — {self.path.name}",
            "",
            f"- run_status: `{state['run_status']}`",
            f"- phase: `{state.get('phase')}`",
            f"- generated: {_now()}",
            "",
        ]
        rev, rev_hash = self.current_artifact()
        if rev:
            lines += [
                f"- artifact: `{rev}` sha256 `{rev_hash}`",
                "",
            ]

        report = self.path / "report.md"
        for head, body in self._preserved_synthesis(report).items():
            lines += [f"## {head}", "", body, ""]

        def section(title, items):
            lines.append(f"## {title}")
            lines.append("")
            if items:
                lines.extend(items)
            else:
                lines.append("_(none)_")
            lines.append("")

        section(
            "Electorate",
            [
                f"- `{ev['kind']}` seq={ev.get('seq')} "
                + json.dumps(
                    {k: v for k, v in ev.items() if k not in ("v", "ts", "seq", "kind")},
                    ensure_ascii=False,
                )
                for ev in events
                if ev["kind"] in ("electorate_init", "electorate_change")
            ],
        )
        section(
            "Objections & dispositions",
            [
                f"- seq={ev.get('seq')} `{ev['kind']}` "
                + json.dumps(
                    {k: v for k, v in ev.items() if k not in ("v", "ts", "seq", "kind")},
                    ensure_ascii=False,
                )
                for ev in events
                if ev["kind"] in ("objection", "disposition")
            ],
        )
        section(
            "Acceptances / self-checks",
            [
                f"- seq={ev.get('seq')} `{ev['kind']}` "
                + json.dumps(
                    {k: v for k, v in ev.items() if k not in ("v", "ts", "seq", "kind")},
                    ensure_ascii=False,
                )
                for ev in events
                if ev["kind"] in ("acceptance", "self_check", "converged")
            ],
        )
        section(
            "Reseeds / director round-trips / resolutions",
            [
                f"- seq={ev.get('seq')} `{ev['kind']}` "
                + json.dumps(
                    {k: v for k, v in ev.items() if k not in ("v", "ts", "seq", "kind")},
                    ensure_ascii=False,
                )
                for ev in events
                if ev["kind"]
                in (
                    "reseed",
                    "director_question",
                    "director_answer",
                    "turn_resolution",
                )
            ],
        )
        turns = []
        for f in sorted(self.conv_dir.glob("*.jsonl")):
            for t in _read_jsonl(f):
                turns.append(
                    f"- {f.stem} {t.get('turn_id')}/{t.get('attempt_id') or 'reconcile'}"
                    f" → {t.get('status')} ({t.get('duration_ms', '?')}ms)"
                    + (f" via={t.get('via')}" if t.get("via") else "")
                )
        section("Provider turns", turns)
        failures_dir = self.path / "failures"
        if failures_dir.exists():
            section(
                "Failure bundles",
                [f"- `failures/{d.name}/`" for d in sorted(failures_dir.iterdir())],
            )
        report = self.path / "report.md"
        report.write_text("\n".join(lines), encoding="utf-8")
        return report

    def turns(self, provider: str) -> List[Dict[str, Any]]:
        return _read_jsonl(self.conv_dir / f"{provider}.jsonl")

    # --- identity / ceilings ----------------------------------------------

    def next_attempt(self, provider: str, turn_id: str) -> str:
        # Only physical send executions consume the attempt ceiling;
        # reconcile-only records carry no attempt_id and `collect`
        # resolutions reuse the POSTED turn's attempt_id (fan-out mode).
        prior = [
            t
            for t in self.turns(provider)
            if t.get("turn_id") == turn_id
            and t.get("attempt_id")
            and t.get("via") != "collect"
        ]
        if len(prior) >= MAX_ATTEMPTS_PER_TURN:
            raise RunError(
                "LIMIT_EXCEEDED",
                f"turn {turn_id} already has {len(prior)} attempts",
            )
        return f"A-{len(prior) + 1:03d}"

    def check_meta(self, provider: str, meta: Dict[str, Any], phash: str) -> None:
        turn_id = meta.get("turn_id")
        if not turn_id:
            raise RunError("META_MISMATCH", "meta.turn_id is required")
        if not meta.get("kind"):
            raise RunError("META_MISMATCH", "meta.kind is required")
        rnd = meta.get("round")
        if isinstance(rnd, int) and rnd > MAX_ROUNDS:
            raise RunError("LIMIT_EXCEEDED", f"round {rnd} > MAX_ROUNDS {MAX_ROUNDS}")
        for t in self.turns(provider):
            if t.get("turn_id") == turn_id and t.get("prompt_hash") != phash:
                raise RunError(
                    "META_MISMATCH",
                    f"turn {turn_id} already recorded with different prompt",
                )

    # --- checkpoint ---------------------------------------------------------

    def sync(self) -> Dict[str, Any]:
        """Rebuild state.json from the authoritative journals (atomic write)."""
        events = self.events()
        conversation_urls: Dict[str, str] = {}
        providers = set()
        run_status = "active"
        answered = {
            ev.get("question_ref") for ev in events if ev["kind"] == "director_answer"
        }
        open_questions = [
            ev["seq"]
            for ev in events
            if ev["kind"] == "director_question" and ev["seq"] not in answered
        ]
        reseeds = [ev for ev in events if ev["kind"] == "reseed"]
        for ev in events:
            if ev["kind"] == "run_created":
                providers.update(ev.get("providers", []))
            elif ev["kind"] == "run_status":
                run_status = ev.get("status", run_status)
        # Conversation binding: the first turn URL establishes it; a later
        # URL replaces it ONLY if it still resolves to the same conversation
        # (volatile query params differ) or a `reseed` event authorized a
        # one-shot rebind from that exact old URL. Any other mismatching URL
        # is forensic data (e.g. a foreign response captured during a
        # shared-profile race) and must never rebind the provider.
        reseeded_from: Dict[str, set] = {}
        for ev in reseeds:
            reseeded_from.setdefault(ev.get("provider"), set()).add(
                ev.get("old_url")
            )
        for f in sorted(self.conv_dir.glob("*.jsonl")):
            provider = f.stem
            providers.add(provider)
            for t in _read_jsonl(f):
                url = t.get("conversation_url")
                if not url:
                    continue
                bound = conversation_urls.get(provider)
                if bound is None or _same_conv(bound, url):
                    conversation_urls[provider] = url
                elif bound in reseeded_from.get(provider, set()):
                    reseeded_from[provider].discard(bound)
                    conversation_urls[provider] = url
                # else: foreign URL — journal keeps it, binding ignores it.
        # waiting_for_director is DERIVED: ≥1 director_question without a
        # correlated director_answer. Never blocks a terminal status.
        if run_status == "active" and open_questions:
            run_status = "waiting_for_director"
        eligible = self._eligible_set(events)
        open_obj = self._open_objections(events)
        obj_providers = sorted(
            {
                ev.get("provider")
                for ev in events
                if ev["kind"] == "objection" and ev["seq"] in open_obj
            }
        )
        pending_reseed = sorted(
            {
                ev["provider"]
                for ev in reseeds
                if _same_conv(
                    conversation_urls.get(ev["provider"]), ev.get("old_url")
                )
            }
        )
        rev, rev_hash = self.current_artifact()
        state = {
            "v": SCHEMA_VERSION,
            "run_id": self.path.name,
            "run_status": run_status,
            "phase": self._phase(events),
            "providers": sorted(providers),
            "electorate": {
                "eligible": sorted(eligible),
                "objection_outstanding": obj_providers,
            },
            "open_questions": open_questions,
            "pending_reseed": pending_reseed,
            "artifact": {"file": rev, "sha256": rev_hash},
            "conversation_urls": conversation_urls,
            "event_count": len(events),
            "updated": _now(),
        }
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.state_path)
        return state


    def load(self) -> Dict[str, Any]:
        """Checkpoint if fresh, else rebuild from journals."""
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return self.sync()
        if state.get("event_count") != len(self.events()):
            return self.sync()
        return state


def _registry_dir() -> Path:
    configured = os.environ.get("MW_REGISTRY_DIR")
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".mw" / "registry"


def record_tab_lease(
    run_id: str,
    provider: str,
    target_id: str,
    target_url: str,
    conversation_url: str,
    purpose: str = "",
    retention_class: str = "normal",
    port: int = 9222,
    profile: str = "",
) -> Dict[str, Any]:
    """Register or update a browser_tab lease in the registry."""
    if not target_id:
        return {}
    reg_dir = _registry_dir()
    reg_dir.mkdir(parents=True, exist_ok=True)
    rid = f"tab-{target_id[:8]}"
    path = reg_dir / f"{rid}.json"

    entry: Dict[str, Any] = {}
    if path.exists():
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass

    now = _now()
    if not entry:
        entry = {
            "id": rid,
            "kind": "browser_tab",
            "mode": "leased",
            "parent_resource": f"provider-browser:{Path(profile).name or 'shared'}:{port}",
            "target_id": target_id,
            "target_url": target_url,
            "provider": provider,
            "run_id": run_id,
            "conversation_url": conversation_url,
            "purpose": purpose,
            "retention_class": retention_class,
            "created_at": now,
            "first_seen_at": now,
            "last_seen_at": now,
            "heartbeat_at": now,
            "terminal_at": None,
            "artifact_persisted": False,
            "close_policy": "terminal-after-sync" if retention_class != "visual-artifact" else "artifact-persisted",
        }
    else:
        entry["last_seen_at"] = now
        entry["heartbeat_at"] = now
        if target_url:
            entry["target_url"] = target_url
        if conversation_url:
            entry["conversation_url"] = conversation_url
        if purpose:
            entry["purpose"] = purpose
        if retention_class and retention_class != "normal":
            entry["retention_class"] = retention_class
            entry["close_policy"] = "artifact-persisted" if retention_class == "visual-artifact" else "terminal-after-sync"

    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(entry, indent=2), encoding="utf-8")
    tmp.replace(path)
    if entry.get("created_at") == now:
        try:
            RunState.open(run_id).append_event(
                "tab_lease",
                {
                    "provider": provider,
                    "target_id": target_id,
                    "conversation_url": conversation_url,
                    "purpose": purpose,
                    "retention_class": retention_class,
                },
            )
        except Exception:
            pass
    return entry


def heartbeat_tab_lease(
    target_id: str,
    terminal: bool = False,
    artifact_persisted: bool = False,
    target_url: Optional[str] = None,
    conversation_url: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Update heartbeat, URLs, terminal or artifact_persisted flags on tab lease."""
    if not target_id:
        return None
    reg_dir = _registry_dir()
    rid = f"tab-{target_id[:8]}"
    path = reg_dir / f"{rid}.json"
    if not path.exists():
        return None
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))
        now = _now()
        entry["last_seen_at"] = now
        entry["heartbeat_at"] = now
        if target_url:
            entry["target_url"] = target_url
        if conversation_url:
            entry["conversation_url"] = conversation_url
        if terminal and not entry.get("terminal_at"):
            entry["terminal_at"] = now
        if artifact_persisted:
            entry["artifact_persisted"] = True
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(entry, indent=2), encoding="utf-8")
        tmp.replace(path)
        return entry
    except Exception:
        return None


def mark_run_tabs_terminal(run_id: str, artifact_persisted: bool = False) -> int:
    """Mark every active browser_tab lease owned by a run as terminal.

    Registry corruption is fail-closed: malformed entries are skipped and no
    destructive action is implied by this bookkeeping helper.
    """
    reg_dir = _registry_dir()
    if not reg_dir.exists():
        return 0
    marked = 0
    now = _now()
    for path in reg_dir.glob("tab-*.json"):
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if entry.get("kind") != "browser_tab" or entry.get("run_id") != run_id:
            continue
        if entry.get("terminal_at"):
            continue
        entry["terminal_at"] = now
        entry["last_seen_at"] = now
        entry["heartbeat_at"] = now
        if artifact_persisted:
            entry["artifact_persisted"] = True
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(entry, indent=2), encoding="utf-8")
        tmp.replace(path)
        marked += 1
    return marked


def register_browser_root(
    port: int = 9222, profile: str = "", pid: Optional[int] = None
) -> Dict[str, Any]:
    """Register provider browser root as a persistent kept service."""
    reg_dir = _registry_dir()
    reg_dir.mkdir(parents=True, exist_ok=True)
    pname = Path(profile).name or "shared"
    rid = f"provider-browser-{port}"
    path = reg_dir / f"{rid}.json"
    now = _now()
    entry = {
        "id": rid,
        "kind": "service",
        "mode": "kept",
        "name": f"provider-browser:{pname}:{port}",
        "port": port,
        "pid": pid,
        "profile": profile,
        "purpose": "shared provider browser for debate/testing",
        "owner": "system",
        "expires": None,
        "autokill": False,
        "created_at": now,
        "last_seen_at": now,
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(entry, indent=2), encoding="utf-8")
    tmp.replace(path)
    return entry
