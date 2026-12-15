import sys
from pathlib import Path

REPO = Path(__file__).parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import providers  # noqa: E402


def test_missing_web_session_error_uses_portable_relative_ref(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    result = providers._call_web_provider(
        "chatgpt", "web-default", [{"role": "user", "content": "hello"}], 100, 1
    )
    assert result["success"] is False
    assert result["error"] == "session file not found: .mw/providers/sessions/chatgpt.yaml"
    assert str(tmp_path) not in result["error"]
    assert str(REPO) not in result["error"]
