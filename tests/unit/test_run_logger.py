import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).parents[2]

sys.path.insert(0, str(REPO / "scripts"))
from run_logger import RunManifest, redact_secrets, write_manifest, log_event, record_usage  # noqa: E402


class TestRunLogger(unittest.TestCase):
    def test_redact_api_key(self):
        text = "key is sk-abcdefghijklmnopqrstuvwxyz123456 and MY_SECRET"
        out = redact_secrets(text, ["MY_SECRET"])
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz123456", out)
        self.assertNotIn("MY_SECRET", out)

    def test_write_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            manifest = RunManifest("run-1", "job.yaml", "2026-08-01T00:00:00Z", "operator")
            write_manifest(run_dir, manifest)
            self.assertTrue((run_dir / "manifest.json").exists())
            data = json.loads((run_dir / "manifest.json").read_text())
            self.assertEqual(data["run_id"], "run-1")

    def test_log_and_usage(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            log_event(run_dir, "INFO", "started")
            record_usage(run_dir, "op-1", "groq", "llama", {"prompt": 10, "completion": 5})
            log = (run_dir / "log.jsonl").read_text().strip().splitlines()
            usage = (run_dir / "usage.jsonl").read_text().strip().splitlines()
            self.assertEqual(len(log), 1)
            self.assertEqual(len(usage), 1)
            self.assertIn("started", log[0])


if __name__ == "__main__":
    unittest.main()


def test_redact_bearer_and_key_value_shapes():
    text = "authorization=abcdef1234567890 Bearer abcdefghijklmnop token: xyz123456789"
    out = redact_secrets(text, [])
    assert "abcdef1234567890" not in out
    assert "abcdefghijklmnop" not in out
    assert "xyz123456789" not in out
