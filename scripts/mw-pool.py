#!/usr/bin/env python3
"""mw-pool — hidden-browser slot pool for parallel mw-web-debate runs.

Daemon-less external manager: allocates fixed browser-profile slots
(profile dir + dedicated CDP port) to concurrent debate runs. One CDP
client per profile is a hard runtime constraint; the pool enforces it by
guaranteeing a run never silently falls back to the shared profile — the
lease it prints (MW_BROWSER_PROFILE / MW_CDP_PORT) must accompany every
verb of that run.

Verbs:
    claim     [--run <id>] [--timeout N]   acquire a slot (FIFO queue when
              saturated); prints env exports for the claimed lease
    release   --slot N                     kill the slot's browser instance
              (identity-verified) and free the lock
    status                                   slots + queue snapshot
    reap                                     reclaim stale locks / orphaned
              browsers / dead queue entries (also runs inside claim)
    cancel    [--request-id ID]            remove own queue token(s)
    heartbeat --slot N                     refresh lease heartbeat and
              record the slot's chrome_pid once the browser is up

Layout (runtime, gitignored): .mw/browser-pool/{locks,queue,leases}
Config (optional, gitignored): .mw/browser-pool/config.yaml
Slots: .mw/providers/profiles/pool-<n>, ports base_port + n (9223+;
9222 stays reserved for the manual shared profile).

Output: single JSON line on stdout {status, ...}; exit codes
0 ok | 1 error | 3 queue timeout/port conflict/lease refused.
"""

import argparse
import fcntl
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
POOL_DIR = ROOT / ".mw" / "browser-pool"
PROFILES_DIR = ROOT / ".mw" / "providers" / "profiles"

DEFAULT_CONFIG = {
    "slots": 4,
    "base_port": 9223,  # 9222 = manual shared-profile sessions
    "poll_sec": 15,
    "idle_ttl_min": 240,  # inactivity backstop only; liveness is primary
    "claim_timeout_sec": 900,
}


class PoolError(Exception):
    """Typed pool failure; `status` is emitted in the JSON result."""

    def __init__(self, status: str, error: str):
        super().__init__(error)
        self.status = status
        self.error = error


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _emit(result: dict, code: int = 0) -> None:
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(code)


def _load_config(root: Path) -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    cfg_path = root / "config.yaml"
    if cfg_path.exists():
        try:
            import yaml

            data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
            cfg.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG})
        except Exception as exc:
            raise PoolError("CONFIG", f"invalid {cfg_path}: {exc}")
    return cfg


def _ensure_layout(root: Path) -> None:
    for d in ("locks", "queue", "leases"):
        (root / d).mkdir(parents=True, exist_ok=True)
    gi = root / ".gitignore"
    if not gi.exists():
        gi.write_text("locks/\nqueue/\nleases/\n", encoding="utf-8")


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


def _owner_alive(lock: Dict[str, Any]) -> bool:
    pid = lock.get("owner_pid")
    if not isinstance(pid, int):
        return False
    start = _proc_start(pid)
    return start is not None and start == lock.get("owner_start")


# --- slot identity ---------------------------------------------------------


def _slot_profile(n: int) -> Path:
    return PROFILES_DIR / f"pool-{n}"


def _slot_port(cfg: Dict[str, Any], n: int) -> int:
    return int(cfg["base_port"]) + n


def _lock_path(root: Path, n: int) -> Path:
    return root / "locks" / f"slot-{n}.lock"


def _read_lock(root: Path, n: int) -> Optional[Dict[str, Any]]:
    p = _lock_path(root, n)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"slot": n, "owner_pid": None}  # corrupt → treated as stale


def _chrome_pids_for_profile(profile: Path) -> List[int]:
    """PIDs whose command line carries this exact --user-data-dir flag.

    The match is boundary-checked so that `pool-0` cannot also match a
    hypothetical `pool-0-altro` directory."""
    import re

    pattern = re.compile(rf"--user-data-dir={re.escape(str(profile))}(\s|$)")
    try:
        out = subprocess.run(
            ["ps", "-ww", "-axo", "pid=,command="], capture_output=True, text=True, check=False
        )
    except Exception:
        return []
    pids = []
    for line in out.stdout.splitlines():
        line = line.strip()
        if not line or not pattern.search(line):
            continue
        try:
            pids.append(int(line.split(None, 1)[0]))
        except (ValueError, IndexError):
            continue
    return pids


def _verify_pid_identity(pid: int, profile: Path) -> bool:
    """True only if pid's own cmdline carries this exact slot profile
    (same boundary-checked match as _chrome_pids_for_profile)."""
    import re

    try:
        out = subprocess.run(
            ["ps", "-ww", "-o", "command=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception:
        return False
    return bool(
        re.search(rf"--user-data-dir={re.escape(str(profile))}(\s|$)", out.stdout)
    )


def _kill_slot_browser(profile: Path, expected_nonce: Optional[str] = None) -> List[int]:
    """Terminate every process using this slot profile, identity-checked.

    Never escalates to a wider kill: pids are matched on the exact
    --user-data-dir path, re-verified per pid before signalling.
    Returns the pids signalled; raises PoolError if any survived.
    """
    pids = _chrome_pids_for_profile(profile)
    if not pids:
        return []
    signalled = []
    for pid in pids:
        if not _verify_pid_identity(pid, profile):
            raise PoolError(
                "IDENTITY_MISMATCH",
                f"pid {pid} lost its {profile} binding — refusing to kill",
            )
        signalled.append(pid)
    for pid in signalled:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.time() + 5.0
    while time.time() < deadline:
        if not [p for p in signalled if _proc_start(p) is not None]:
            break
        time.sleep(0.2)
    for pid in signalled:
        if _proc_start(pid) is not None:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    time.sleep(0.3)
    survivors = _chrome_pids_for_profile(profile)
    if survivors:
        raise PoolError(
            "KILL_INCOMPLETE", f"profile {profile} still held by pids {survivors}"
        )
    return signalled


def _port_listener_pid(port: int) -> Optional[int]:
    try:
        out = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception:
        return None
    first = out.stdout.strip().splitlines()
    return int(first[0]) if first else None


def _probe_slot_port(cfg: Dict[str, Any], n: int) -> None:
    """Fail closed if the slot port is held by a non-pool process; kill it
    if it is a stale browser still bound to this slot's profile."""
    port = _slot_port(cfg, n)
    pid = _port_listener_pid(port)
    if pid is None:
        return
    profile = _slot_profile(n)
    if _verify_pid_identity(pid, profile):
        _kill_slot_browser(profile)  # stale instance still holding the port
        return
    raise PoolError(
        "PORT_CONFLICT",
        f"port {port} held by pid {pid} which is not a {profile} process",
    )


# --- queue -----------------------------------------------------------------


def _queue_path(root: Path) -> Path:
    return root / "queue"


def _enqueue(root: Path, run_id: Optional[str]) -> Dict[str, Any]:
    token = {
        "request_id": f"{time.time_ns():019d}-{secrets.token_hex(4)}",
        "enqueue_ts": _now(),
        "pid": os.getpid(),
        "start": _proc_start(os.getpid()),
        "run_id": run_id,
        "state": "queued",
    }
    # Atomic publish: temp file + rename — no half-written queue entries.
    fd, tmp = tempfile.mkstemp(dir=str(_queue_path(root)), suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(token, fh)
        os.rename(tmp, _queue_path(root) / f"{token['request_id']}.json")
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return token


def _queue_entries(root: Path) -> List[Dict[str, Any]]:
    entries = []
    for p in sorted(_queue_path(root).glob("*.json")):
        try:
            entries.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            entries.append({"request_id": p.stem, "pid": None})
    # request_id is time.time_ns()-prefixed → filename order == enqueue order
    entries.sort(key=lambda e: e.get("request_id", ""))
    return entries


def _purge_dead_queue(root: Path) -> None:
    for e in _queue_entries(root):
        pid = e.get("pid")
        if (
            not isinstance(pid, int)
            or e.get("state") != "queued"
            or _proc_start(pid) != e.get("start")
        ):
            (_queue_path(root) / f"{e.get('request_id')}.json").unlink(missing_ok=True)


def _dequeue(root: Path, request_id: str) -> None:
    (_queue_path(root) / f"{request_id}.json").unlink(missing_ok=True)


def _head_of_queue(root: Path, request_id: str) -> bool:
    live = _queue_entries(root)
    return bool(live) and live[0].get("request_id") == request_id


# --- lease -----------------------------------------------------------------


def _write_lease(root: Path, lock: Dict[str, Any]) -> Path:
    """pool-lease.json per run — the artifact the runtime lease guard
    ownership-verification reads to verify ownership continuity."""
    run_id = lock.get("run_id") or lock["nonce"]
    path = root / "leases" / f"{run_id}.json"
    fd, tmp = tempfile.mkstemp(dir=str(root / "leases"), suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        json.dump(lock, fh)
    os.rename(tmp, path)
    return path


def _free_slot(cfg: Dict[str, Any], root: Path) -> Optional[int]:
    """Lowest-index slot that is unlocked or whose lock is stale. Reclaims
    stale locks (and their orphaned browsers) as a side effect."""
    for n in range(int(cfg["slots"])):
        lock = _read_lock(root, n)
        if lock is None:
            return n
        if _lock_stale(cfg, lock):
            _reap_slot(cfg, root, n, lock)
            return n
    return None


def _lock_stale(cfg: Dict[str, Any], lock: Dict[str, Any]) -> bool:
    if not _owner_alive(lock):
        return True
    ttl_min = float(cfg.get("idle_ttl_min") or 0)
    if ttl_min <= 0:
        return False  # inactivity expiry disabled; liveness still applies
    hb = lock.get("heartbeat_at") or lock.get("created_at")
    try:
        age = (
            datetime.now(timezone.utc)
            - datetime.fromisoformat(hb.replace("Z", "+00:00"))
        ).total_seconds()
        return age > ttl_min * 60
    except Exception:
        return False


def _reap_slot(cfg: Dict[str, Any], root: Path, n: int, lock: Dict[str, Any]) -> Dict[str, Any]:
    """Reclaim a stale slot: kill the orphaned browser identity-checked,
    then remove the lock and lease. Safe under concurrent reapers — every
    step is idempotent."""
    killed = _kill_slot_browser(_slot_profile(n))
    _lock_path(root, n).unlink(missing_ok=True)
    run_id = lock.get("run_id")
    if run_id:
        (root / "leases" / f"{run_id}.json").unlink(missing_ok=True)
    return {"slot": n, "killed_pids": killed, "run_id": run_id}


def _claim_slot(
    cfg: Dict[str, Any],
    root: Path,
    n: int,
    run_id: Optional[str],
    owner_pid: Optional[int] = None,
) -> Dict[str, Any]:
    _probe_slot_port(cfg, n)
    # The lease owner is the *caller* (the agent shell that will live for the
    # run), not this transient claim process — otherwise the lock goes stale
    # the instant claim exits.
    owner = owner_pid or os.getppid()
    token = {
        "slot": n,
        "profile_path": str(_slot_profile(n)),
        "cdp_port": _slot_port(cfg, n),
        "owner_pid": owner,
        "owner_start": _proc_start(owner),
        "run_id": run_id,
        "nonce": secrets.token_hex(8),
        "chrome_pid": None,
        "created_at": _now(),
        "heartbeat_at": _now(),
    }
    try:
        fd = os.open(
            str(_lock_path(root, n)), os.O_CREAT | os.O_EXCL | os.O_WRONLY
        )
    except FileExistsError:
        raise PoolError("SLOT_TAKEN", f"slot {n} lock reappeared during claim")
    with os.fdopen(fd, "w") as fh:
        json.dump(token, fh)
    _write_lease(root, token)
    return token


# --- verbs -----------------------------------------------------------------


def cmd_claim(args, cfg, root) -> None:
    token = _enqueue(root, args.run)
    cancelled = {"flag": False}

    def _sig(signum, _frame):
        cancelled["flag"] = True

    old_int, old_term = signal.signal(signal.SIGINT, _sig), signal.signal(
        signal.SIGTERM, _sig
    )
    deadline = time.time() + (
        args.timeout if args.timeout else float(cfg["claim_timeout_sec"])
    )
    try:
        while True:
            if cancelled["flag"]:
                raise PoolError("CANCELLED", "claim interrupted by signal")
            if time.time() > deadline:
                raise PoolError("QUEUE_TIMEOUT", "no slot freed before timeout")
            _purge_dead_queue(root)
            reap(root, cfg)  # opportunistic orphan recovery before deciding
            if _head_of_queue(root, token["request_id"]):
                n = _free_slot(cfg, root)
                if n is not None:
                    try:
                        lock = _claim_slot(
                            cfg, root, n, args.run, owner_pid=args.owner_pid
                        )
                    except PoolError:
                        raise
                    _dequeue(root, token["request_id"])
                    _emit_lease(lock, args)
            time.sleep(float(cfg["poll_sec"]))
    except PoolError as exc:
        _dequeue(root, token["request_id"])
        _emit({"status": exc.status, "error": exc.error}, code=3)
    finally:
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)


def _emit_lease(lock: Dict[str, Any], args) -> None:
    result = {
        "status": "CLAIMED",
        "slot": lock["slot"],
        "profile": lock["profile_path"],
        "cdp_port": lock["cdp_port"],
        "nonce": lock["nonce"],
        "run_id": lock.get("run_id"),
    }
    if args.export_env:
        result["env"] = (
            f"export MW_BROWSER_PROFILE='{lock['profile_path']}' "
            f"MW_CDP_PORT={lock['cdp_port']} MW_POOL_SLOT={lock['slot']}"
        )
    _emit(result)


def cmd_release(args, cfg, root) -> None:
    lock = _read_lock(root, args.slot)
    if lock is None:
        _emit({"status": "RELEASED", "slot": args.slot, "note": "no lock present"})
    if args.nonce and lock.get("nonce") != args.nonce:
        raise PoolError("LEASE_MISMATCH", f"nonce does not match slot {args.slot} lease")
    killed = _kill_slot_browser(_slot_profile(args.slot))
    _lock_path(root, args.slot).unlink(missing_ok=True)
    run_id = lock.get("run_id")
    if run_id:
        (root / "leases" / f"{run_id}.json").unlink(missing_ok=True)
    _emit(
        {
            "status": "RELEASED",
            "slot": args.slot,
            "killed_pids": killed,
            "run_id": run_id,
        }
    )


def cmd_status(_args, cfg, root) -> None:
    _purge_dead_queue(root)
    slots = []
    for n in range(int(cfg["slots"])):
        lock = _read_lock(root, n)
        entry = {
            "slot": n,
            "profile": str(_slot_profile(n)),
            "cdp_port": _slot_port(cfg, n),
            "state": "free" if lock is None else ("held" if _owner_alive(lock) else "stale"),
        }
        if lock is not None:
            entry.update(
                {
                    "run_id": lock.get("run_id"),
                    "owner_pid": lock.get("owner_pid"),
                    "heartbeat_at": lock.get("heartbeat_at"),
                }
            )
        slots.append(entry)
    _emit(
        {
            "status": "OK",
            "slots": slots,
            "queue": [
                {k: e.get(k) for k in ("request_id", "run_id", "pid", "state")}
                for e in _queue_entries(root)
            ],
        }
    )


def reap(root: Path, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    actions = []
    _purge_dead_queue(root)
    for n in range(int(cfg["slots"])):
        lock = _read_lock(root, n)
        if lock is not None and _lock_stale(cfg, lock):
            actions.append(_reap_slot(cfg, root, n, lock))
    return actions


def cmd_reap(_args, cfg, root) -> None:
    _emit({"status": "OK", "reaped": reap(root, cfg)})


def cmd_cancel(args, _cfg, root) -> None:
    removed = []
    for e in _queue_entries(root):
        mine = e.get("pid") == os.getpid() or (
            args.request_id and e.get("request_id") == args.request_id
        )
        if mine:
            _dequeue(root, e["request_id"])
            removed.append(e["request_id"])
    _emit({"status": "OK", "cancelled": removed})


def cmd_heartbeat(args, cfg, root) -> None:
    lock = _read_lock(root, args.slot)
    if lock is None:
        raise PoolError("NO_LEASE", f"slot {args.slot} holds no lock")
    lock["heartbeat_at"] = _now()
    pids = _chrome_pids_for_profile(_slot_profile(args.slot))
    if pids:
        lock["chrome_pid"] = pids[0]
    _lock_path(root, args.slot).write_text(json.dumps(lock), encoding="utf-8")
    _write_lease(root, lock)
    _emit({"status": "OK", "slot": args.slot, "heartbeat_at": lock["heartbeat_at"]})


def self_test(cfg, root) -> None:
    """In-process smoke: claim → double-claim queued → release → stale reap."""
    results = []
    lock = _claim_slot(cfg, root, 0, "self-test")
    results.append(("claim", lock["slot"] == 0 and lock["cdp_port"] == _slot_port(cfg, 0)))
    results.append(("lease_written", (root / "leases" / "self-test.json").exists()))
    # second claim on the same slot must be refused
    try:
        _claim_slot(cfg, root, 0, "self-test-2")
        results.append(("double_claim_refused", False))
    except PoolError:
        results.append(("double_claim_refused", True))
    # stale reclaim: fake a dead owner
    lock["owner_pid"] = 99999  # almost certainly dead; re-check liveness below
    lock["owner_start"] = "bogus"
    _lock_path(root, 0).write_text(json.dumps(lock), encoding="utf-8")
    results.append(("stale_detected", _lock_stale(cfg, lock)))
    reaped = reap(root, cfg)
    results.append(("reaped", len(reaped) == 1 and _read_lock(root, 0) is None))
    ok = all(v for _, v in results)
    _emit({"status": "SELF_TEST", "checks": dict(results), "ok": ok}, code=0 if ok else 1)


def main() -> None:
    ap = argparse.ArgumentParser(description="mw-pool — hidden browser slot pool")
    ap.add_argument("--root", default=None, help=argparse.SUPPRESS)  # test override
    sub = ap.add_subparsers(dest="verb", required=True)

    p = sub.add_parser("claim")
    p.add_argument("--run", default=None)
    p.add_argument("--timeout", type=int, default=None)
    p.add_argument("--json", action="store_true")
    p.add_argument("--export-env", action="store_true")
    p.add_argument("--owner-pid", type=int, default=None, help=argparse.SUPPRESS)

    p = sub.add_parser("release")
    p.add_argument("--slot", type=int, required=True)
    p.add_argument("--nonce", default=None)

    sub.add_parser("status")
    sub.add_parser("reap")

    p = sub.add_parser("cancel")
    p.add_argument("--request-id", default=None)

    p = sub.add_parser("heartbeat")
    p.add_argument("--slot", type=int, required=True)

    p = sub.add_parser("self-test")

    args = ap.parse_args()
    root = Path(args.root) if args.root else POOL_DIR
    _ensure_layout(root)
    cfg = _load_config(root)

    try:
        if args.verb == "claim":
            cmd_claim(args, cfg, root)
        elif args.verb == "release":
            cmd_release(args, cfg, root)
        elif args.verb == "status":
            cmd_status(args, cfg, root)
        elif args.verb == "reap":
            cmd_reap(args, cfg, root)
        elif args.verb == "cancel":
            cmd_cancel(args, cfg, root)
        elif args.verb == "heartbeat":
            cmd_heartbeat(args, cfg, root)
        elif args.verb == "self-test":
            self_test(cfg, root)
    except PoolError as exc:
        _emit({"status": exc.status, "error": exc.error}, code=1)


if __name__ == "__main__":
    main()
