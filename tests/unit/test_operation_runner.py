import sys
import unittest
from pathlib import Path

REPO = Path(__file__).parents[2]

sys.path.insert(0, str(REPO / "scripts"))
from operation_runner import Attempt, OpState, RetryPolicy, Reconciled, attempt_key, can_retry, reconcile_attempts, run_with_retry  # noqa: E402
from data_boundary import Operation  # noqa: E402


class TestOperationRunner(unittest.TestCase):
    def test_attempt_key_stable(self):
        k1 = attempt_key("op", {"x": 1})
        k2 = attempt_key("op", {"x": 1})
        self.assertEqual(k1, k2)

    def test_pure_retry_succeeds(self):
        def executor(op, dest):
            executor.calls += 1
            if executor.calls == 1:
                return Attempt("", op.operation_id, dest, OpState.FAILED, error="network")
            return Attempt("", op.operation_id, dest, OpState.COMPLETED, result="done")
        executor.calls = 0

        op = Operation("op-001", "pure", True, ["groq"], side_effecting=False)
        final = run_with_retry(op, "groq", executor, RetryPolicy(max=3, base_seconds=0.01), timeout_seconds=1.0)
        self.assertEqual(final.state, OpState.COMPLETED)
        self.assertEqual(executor.calls, 2)

    def test_side_effect_no_strategy_dead_letter(self):
        def executor(op, dest):
            return Attempt("", op.operation_id, dest, OpState.FAILED, error="side-effect fail")

        op = Operation("op-002", "side", True, ["local-agent"], side_effecting=True, agent_mode="auto-apply")
        final = run_with_retry(op, "local-agent", executor, RetryPolicy(max=3, base_seconds=0.01), timeout_seconds=1.0)
        self.assertEqual(final.state, OpState.DEAD_LETTER)

    def test_reconcile_first_completed(self):
        a1 = Attempt("a1", "op", "local", OpState.COMPLETED, result="local", timestamp=1.0)
        a2 = Attempt("a2", "op", "remote", OpState.COMPLETED, result="remote", timestamp=2.0)
        op = Operation("op", "x", True, ["local"])
        rec = reconcile_attempts(op, [a1, a2])
        self.assertEqual(rec.accepted.attempt_id, "a1")
        self.assertEqual(len(rec.late), 1)

    def test_reconcile_director_override(self):
        a1 = Attempt("a1", "op", "local", OpState.COMPLETED, result="local", timestamp=1.0)
        a2 = Attempt("a2", "op", "remote", OpState.COMPLETED, result="remote", timestamp=2.0)
        op = Operation("op", "x", True, ["local"])
        rec = reconcile_attempts(op, [a1, a2], director_override="a2")
        self.assertEqual(rec.accepted.attempt_id, "a2")


if __name__ == "__main__":
    unittest.main()
