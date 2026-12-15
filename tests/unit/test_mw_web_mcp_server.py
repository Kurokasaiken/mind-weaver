"""Non-browser tests for the Mind Weaver web-debate MCP adapter."""

import asyncio
import importlib.util
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("mw_web_mcp_server", ROOT / "scripts" / "mw-web-mcp-server.py")
mw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mw)


def run(coro):
    return asyncio.run(coro)


class ValidationTests(unittest.TestCase):
    def test_invalid_send_never_reaches_engine(self):
        result = run(mw.mw_web_send(
            run_id="../bad",
            provider="chatgpt",
            prompt="hello",
            meta={"turn_id": "T-001", "kind": "clarify"},
            post_only=True,
        ))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "INVALID_INPUT")
        self.assertFalse(result["engine_reached"])
        self.assertTrue(result["do_not_retry"])

    def test_invalid_record_kind_never_reaches_engine(self):
        result = run(mw.mw_web_record("valid-run", "not_a_kind", {}))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "INVALID_INPUT")
        self.assertFalse(result["engine_reached"])

    def test_context_allowlist_blocks_auth_and_env(self):
        self.assertFalse(mw._context_path_allowed(".env"))
        self.assertFalse(mw._context_path_allowed(".mw/providers/sessions/chatgpt.yaml"))
        self.assertFalse(mw._context_path_allowed("plans/../../PRIVATE.md"))
        self.assertTrue(mw._context_path_allowed("docs/workflows.md"))

    def test_run_file_write_allowlist_protects_journals(self):
        self.assertIsNotNone(mw._validate_run_file("run", "events.jsonl", write=True))
        self.assertIsNotNone(mw._validate_run_file("run", "conversations/chatgpt.jsonl", write=True))
        self.assertIsNone(mw._validate_run_file("run", "artifact-r001.md", write=True))
        self.assertIsNone(mw._validate_run_file("run", "briefs/critique.md", write=True))

    def test_redacts_common_secret_shapes(self):
        redacted = mw._redact_obj({
            "api_key": "sk-abcdefghijklmnopqrstuvwxyz",
            "nested": {"authorization": "Bearer abcdefghijklmnop"},
            "text": "token sk-abcdefghijklmnopqrstuvwxyz end",
        })
        self.assertEqual(redacted["api_key"], "<redacted>")
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", str(redacted))


class RunFileTests(unittest.TestCase):
    def test_write_and_read_artifact_in_isolated_runs_dir(self):
        old_runs = mw.RUNS_DIR
        old_runstate = mw.RunState
        tmp = tempfile.TemporaryDirectory()
        try:
            mw.RUNS_DIR = Path(tmp.name)
            mw.RunState = None
            run_dir = mw.RUNS_DIR / "unit-run"
            run_dir.mkdir()
            written = run(mw.mw_web_run_file_write("unit-run", "artifact-r001.md", "# artifact\n"))
            self.assertTrue(written["ok"])
            self.assertEqual((run_dir / "artifact-r001.md").read_text(), "# artifact\n")
            read = run(mw.mw_web_run_file_read("unit-run", "artifact-r001.md"))
            self.assertTrue(read["ok"])
            self.assertIn("# artifact", read["document"]["content"])
        finally:
            mw.RUNS_DIR = old_runs
            mw.RunState = old_runstate
            tmp.cleanup()


class McpIntegrationTests(unittest.TestCase):
    def test_stdio_handshake_tools_protocol_create_status_and_invalid_input(self):
        async def scenario():
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client

            params = StdioServerParameters(
                command=str(mw.PYTHON),
                args=[str(ROOT / "scripts" / "mw-web-mcp-server.py")],
                cwd=str(ROOT),
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    names = {tool.name for tool in tools.tools}
                    required = {
                        "mw_web_protocol", "mw_web_run_create", "mw_web_send",
                        "mw_web_collect", "mw_web_record", "mw_web_status",
                        "mw_web_inspect", "mw_web_reconcile",
                    }
                    self.assertTrue(required.issubset(names))

                    protocol = await session.call_tool("mw_web_protocol", {"include_runtime_notes": False})
                    self.assertFalse(protocol.isError)
                    self.assertTrue((protocol.structuredContent or {}).get("ok"))

                    run_id = f"mcp-it-{uuid.uuid4().hex[:10]}"
                    run_dir = ROOT / ".mw" / "runs" / run_id
                    try:
                        created = await session.call_tool(
                            "mw_web_run_create",
                            {"run_id": run_id, "providers": ["chatgpt", "claude", "gemini"]},
                        )
                        created_data = created.structuredContent or {}
                        self.assertTrue(created_data.get("ok"), created_data)
                        status = await session.call_tool("mw_web_status", {"run_id": run_id})
                        status_data = status.structuredContent or {}
                        self.assertTrue(status_data.get("ok"), status_data)
                        state = (status_data.get("result") or {}).get("state") or {}
                        self.assertEqual(state.get("run_id"), run_id)
                        self.assertEqual(state.get("providers"), ["chatgpt", "claude", "gemini"])
                    finally:
                        if run_dir.exists() and run_dir.name.startswith("mcp-it-"):
                            shutil.rmtree(run_dir)

                    invalid = await session.call_tool(
                        "mw_web_send",
                        {
                            "run_id": "../bad",
                            "provider": "chatgpt",
                            "prompt": "x",
                            "meta": {"turn_id": "T-001", "kind": "clarify"},
                            "post_only": True,
                        },
                    )
                    invalid_data = invalid.structuredContent or {}
                    self.assertFalse(invalid_data.get("ok"))
                    self.assertEqual((invalid_data.get("error") or {}).get("code"), "INVALID_INPUT")
                    self.assertFalse(invalid_data.get("engine_reached"))

        run(scenario())


if __name__ == "__main__":
    unittest.main()
