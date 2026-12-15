"""Persistence and transition-guard tests for the debate RunState layer."""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "browser-runtime"))

from core.runstate import RunError, RunState, record_tab_lease  # noqa: E402


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class RunStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.providers = ["chatgpt", "claude", "gemini"]
        self.run = RunState.create("unit-run", self.providers, base=self.base)

    def tearDown(self):
        self.tmp.cleanup()

    def _prepare_debate(self):
        self.run.append_record("electorate_init", {"providers": self.providers})
        self.run.append_record("phase_transition", {"from": "clarification", "to": "debate"})

    def test_invalid_phase_transition_fails_closed(self):
        self._prepare_debate()
        with self.assertRaises(RunError) as ctx:
            self.run.append_record("phase_transition", {"from": "clarification", "to": "convergence"})
        self.assertEqual(ctx.exception.status, "PRECONDITION_FAILED")

    def test_convergence_requires_acceptance_and_disposition(self):
        self._prepare_debate()
        objection = self.run.append_record(
            "objection",
            {"provider": "claude", "claim_ref": "claim-1"},
        )
        artifact = "# artifact\n"
        (self.run.path / "artifact-r001.md").write_text(artifact, encoding="utf-8")
        digest = sha256(artifact)
        self.run.append_record(
            "self_check",
            {"counterargument": "missing review", "rebuttal": "artifact hash is checked"},
        )
        for provider in self.providers:
            self.run.append_record("acceptance", {"provider": provider, "artifact_rev_hash": digest})
        self.run.append_record("phase_transition", {"from": "debate", "to": "convergence"})

        with self.assertRaises(RunError) as ctx:
            self.run.append_record("converged", {"artifact_rev_hash": digest})
        self.assertIn("undispositioned objections", ctx.exception.error)

        self.run.append_record("disposition", {"objection_ref": objection["seq"], "resolution": "accepted"})
        record = self.run.append_record("converged", {"artifact_rev_hash": digest})
        self.assertEqual(record["kind"], "converged")
        state = self.run.load()
        self.assertEqual(state["run_status"], "converged")

    def test_checkpoint_rebuilds_from_authoritative_journals(self):
        self._prepare_debate()
        artifact = "# artifact\n"
        (self.run.path / "artifact-r001.md").write_text(artifact, encoding="utf-8")
        digest = sha256(artifact)
        self.run.append_record(
            "self_check",
            {"counterargument": "stale checkpoint", "rebuttal": "journals are authoritative"},
        )
        for provider in self.providers:
            self.run.append_record("acceptance", {"provider": provider, "artifact_rev_hash": digest})
        self.run.append_record("phase_transition", {"from": "debate", "to": "convergence"})
        self.run.append_record("converged", {"artifact_rev_hash": digest})

        before = json.loads((self.run.path / "state.json").read_text(encoding="utf-8"))
        (self.run.path / "state.json").unlink()
        rebuilt = RunState.open("unit-run", base=self.base).load()

        self.assertEqual(before["run_status"], "converged")
        self.assertEqual(rebuilt["run_status"], "converged")
        self.assertEqual(rebuilt["artifact"]["sha256"], digest)
        self.assertEqual(rebuilt["providers"], self.providers)

    def test_registry_dir_env_override(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"MW_REGISTRY_DIR": td}):
            entry = record_tab_lease(
                "missing-run",
                "chatgpt",
                "target-123456789",
                "https://chatgpt.com/c/example",
                "https://chatgpt.com/c/example",
            )
            self.assertTrue(entry)
            self.assertTrue((Path(td) / "tab-target-1.json").exists())

    def test_director_answer_requires_existing_question(self):
        self._prepare_debate()
        with self.assertRaises(RunError) as ctx:
            self.run.append_record("director_answer", {"question_ref": 999})
        self.assertEqual(ctx.exception.status, "PRECONDITION_FAILED")


if __name__ == "__main__":
    unittest.main()
