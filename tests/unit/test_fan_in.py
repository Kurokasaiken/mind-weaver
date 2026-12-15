import sys
import time
import unittest
from pathlib import Path

REPO = Path(__file__).parents[2]

sys.path.insert(0, str(REPO / "scripts"))
from fan_in import reduce_run  # noqa: E402
from operation_runner import Attempt, OpState, Reconciled  # noqa: E402


class TestFanIn(unittest.TestCase):
    def test_quorum_all_completed(self):
        job = {"operations": [{"operation_id": "op-001", "depends_on": []}]}
        reconciled = {
            "op-001": Reconciled(accepted=Attempt("a1", "op-001", "remote", OpState.COMPLETED, result="ok", timestamp=1.0)),
        }
        run = reduce_run(job, reconciled, time.time(), 60)
        self.assertIn("op-001", run.completed)
        self.assertTrue(all(c.quorum_met for c in run.components))

    def test_dead_letter_for_failed(self):
        job = {"operations": [{"operation_id": "op-001", "depends_on": []}]}
        failed = Attempt("a1", "op-001", "remote", OpState.FAILED, error="fail", timestamp=1.0)
        reconciled = {"op-001": Reconciled(accepted=None, rejected=[failed])}
        run = reduce_run(job, reconciled, time.time(), 60)
        self.assertEqual(len(run.dead_letter), 1)
        self.assertEqual(run.dead_letter[0].attempt_id, "a1")

    def test_pending_when_timebox_exceeded(self):
        job = {"operations": [{"operation_id": "op-001", "depends_on": []}]}
        reconciled = {"op-001": Reconciled(accepted=None, rejected=[])}
        run = reduce_run(job, reconciled, time.time() - 100, 10)
        self.assertEqual(run.pending, ["op-001"])
        self.assertTrue(run.timebox_exceeded)

    def test_operation_without_attempts_is_pending(self):
        job = {"operations": [{"operation_id": "op-missing", "depends_on": []}]}
        run = reduce_run(job, {}, time.time(), 60)
        self.assertEqual(run.pending, ["op-missing"])
        self.assertFalse(run.components[0].quorum_met)


if __name__ == "__main__":
    unittest.main()
