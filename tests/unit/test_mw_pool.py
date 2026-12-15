"""Tests for scripts/mw-pool.py.

Covers the hard concurrency paths: FIFO grant order under contention,
mid-queue cancel, SIGKILL'd owner → orphan browser reclaim, identity-
checked kill (only the slot's processes die), port-conflict refusal.
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "mw_pool", REPO / "scripts" / "mw-pool.py"
)
mw_pool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mw_pool)

PY = sys.executable
POOL = REPO / "scripts" / "mw-pool.py"


def run_cli(root: Path, *argv, timeout=30):
    return subprocess.run(
        [str(PY), str(POOL), "--root", str(root), *argv],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def fake_browser(profile: Path) -> subprocess.Popen:
    """Process whose argv carries the exact --user-data-dir marker.

    Python keeps the extra arg in argv (unlike `bash -c`, which execs the
    last command and drops trailing args)."""
    return subprocess.Popen(
        [
            sys.executable, "-c", "import time; time.sleep(60)",
            f"--user-data-dir={profile}",
        ]
    )


def owner() -> subprocess.Popen:
    """Long-lived stand-in for the agent shell that owns a lease."""
    return subprocess.Popen(["sleep", "60"])


class PoolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config.yaml").write_text(
            "slots: 1\nbase_port: 19300\npoll_sec: 0.2\n"
            "idle_ttl_min: 240\nclaim_timeout_sec: 10\n"
        )
        self.cfg = mw_pool._load_config(self.root)
        mw_pool._ensure_layout(self.root)
        self._procs = []

    def tearDown(self):
        for p in self._procs:
            try:
                p.kill()
            except Exception:
                pass
        self.tmp.cleanup()

    def spawn(self, proc):
        self._procs.append(proc)
        return proc

    # --- lease / lock ----------------------------------------------------

    def test_claim_release_cycle(self):
        o = self.spawn(owner())
        lock = mw_pool._claim_slot(self.cfg, self.root, 0, "r1", owner_pid=o.pid)
        self.assertEqual(lock["slot"], 0)
        self.assertEqual(lock["cdp_port"], 19300)
        self.assertTrue((self.root / "leases" / "r1.json").exists())
        self.assertTrue(mw_pool._owner_alive(lock))
        with self.assertRaises(mw_pool.PoolError):
            mw_pool._claim_slot(self.cfg, self.root, 0, "r2", owner_pid=o.pid)

    def test_owner_death_makes_lock_stale(self):
        o = self.spawn(owner())
        lock = mw_pool._claim_slot(self.cfg, self.root, 0, "r1", owner_pid=o.pid)
        self.assertFalse(mw_pool._lock_stale(self.cfg, lock))
        o.kill()
        o.wait()
        deadline = time.time() + 3
        while time.time() < deadline:
            if mw_pool._proc_start(o.pid) is None or not mw_pool._owner_alive(lock):
                break
            time.sleep(0.1)
        self.assertTrue(mw_pool._lock_stale(self.cfg, lock))

    def test_kill_only_slot_browser(self):
        """Orphan reclaim kills the slot's processes and nothing else."""
        mine = self.spawn(fake_browser(mw_pool._slot_profile(0)))
        other = self.spawn(fake_browser(mw_pool._slot_profile(1)))
        time.sleep(0.2)
        killed = mw_pool._kill_slot_browser(mw_pool._slot_profile(0))
        self.assertIn(mine.pid, killed)
        self.assertIsNotNone(mw_pool._proc_start(other.pid))  # survivor
        mine.wait()  # reap zombie — real Chrome is not our child, so this
        # wait() stands in for launchd's reaping in production
        self.assertIsNone(mw_pool._proc_start(mine.pid))

    def test_kill_unknown_process_never_touched(self):
        """A process whose cmdline lacks the exact marker is never killed."""
        innocent = self.spawn(subprocess.Popen(["sleep", "60"]))
        killed = mw_pool._kill_slot_browser(mw_pool._slot_profile(0))
        self.assertEqual(killed, [])
        self.assertIsNotNone(mw_pool._proc_start(innocent.pid))

    def test_reap_reclaims_dead_owner_and_kills_browser(self):
        o = self.spawn(owner())
        mw_pool._claim_slot(self.cfg, self.root, 0, "r1", owner_pid=o.pid)
        fb = self.spawn(fake_browser(mw_pool._slot_profile(0)))
        o.kill()
        o.wait()
        deadline = time.time() + 3
        while time.time() < deadline and mw_pool._proc_start(o.pid):
            time.sleep(0.1)
        actions = mw_pool.reap(self.root, self.cfg)
        self.assertEqual(len(actions), 1)
        self.assertIn(fb.pid, actions[0]["killed_pids"])
        self.assertIsNone(mw_pool._read_lock(self.root, 0))
        self.assertFalse((self.root / "leases" / "r1.json").exists())

    def test_heartbeat_records_chrome_pid(self):
        o = self.spawn(owner())
        mw_pool._claim_slot(self.cfg, self.root, 0, "r1", owner_pid=o.pid)
        fb = self.spawn(fake_browser(mw_pool._slot_profile(0)))
        time.sleep(0.2)
        r = run_cli(self.root, "heartbeat", "--slot", "0")
        self.assertEqual(r.returncode, 0, r.stderr)
        lock = mw_pool._read_lock(self.root, 0)
        self.assertEqual(lock["chrome_pid"], fb.pid)

    # --- queue ------------------------------------------------------------

    def test_fifo_grant_order_and_cancel(self):
        """3 claimants (staggered enqueue) on 1 slot: grant order follows
        enqueue order; a killed middle claimant is skipped without
        breaking the order of the survivors."""
        holders = [self.spawn(owner()) for _ in range(3)]
        procs = []
        for i in range(3):
            procs.append(
                self.spawn(
                    subprocess.Popen(
                        [
                            str(PY), str(POOL), "--root", str(self.root),
                            "claim", "--run", f"fifo-{i}", "--owner-pid",
                            str(holders[i].pid), "--timeout", "30",
                        ],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                )
            )
            time.sleep(0.25)  # stagger → enqueue order == spawn order

        def lock_owner():
            """run_id currently holding slot 0, or None."""
            lock = mw_pool._read_lock(self.root, 0)
            return lock.get("run_id") if lock else None

        def wait_grant(timeout=30):
            deadline = time.time() + timeout
            while time.time() < deadline:
                rid = lock_owner()
                if rid:
                    return rid
                time.sleep(0.1)
            return None

        # first grant: whoever enqueued first holds the slot
        first = wait_grant()
        self.assertEqual(first, "fifo-0", "head-of-queue must win first")

        # kill the middle claimant process → its token must be purged,
        # never granted (its lease owner stays alive but no claim printed)
        procs[1].kill()
        procs[1].wait()

        # release slot → next grant must go to fifo-2 (fifo-1 skipped)
        rel = run_cli(self.root, "release", "--slot", "0")
        self.assertEqual(rel.returncode, 0, rel.stderr)
        second = wait_grant()
        self.assertEqual(second, "fifo-2", "fifo-1 was killed mid-queue")

        # fifo-1 was killed mid-queue: it never printed a CLAIMED result
        self.assertIsNotNone(procs[1].returncode)
        dead_out = procs[1].stdout.read() if procs[1].stdout else ""
        self.assertNotIn('"CLAIMED"', dead_out)
        for p in (procs[0], procs[2]):
            try:
                p.kill()
            except Exception:
                pass

    def test_port_conflict_refused(self):
        """A foreign listener on the slot port fails the claim closed."""
        import socket

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 19300))
        srv.listen(1)
        try:
            with self.assertRaises(mw_pool.PoolError) as ctx:
                mw_pool._claim_slot(
                    self.cfg, self.root, 0, "r1", owner_pid=os.getpid()
                )
            self.assertEqual(ctx.exception.status, "PORT_CONFLICT")
        finally:
            srv.close()

    def test_pid_identity_check(self):
        """Identity verification matches only pids bound to the exact slot
        profile — the guard that prevents killing a foreign process."""
        fb = self.spawn(fake_browser(mw_pool._slot_profile(0)))
        self.assertTrue(mw_pool._verify_pid_identity(fb.pid, mw_pool._slot_profile(0)))
        self.assertFalse(
            mw_pool._verify_pid_identity(os.getpid(), mw_pool._slot_profile(0))
        )


if __name__ == "__main__":
    unittest.main()
