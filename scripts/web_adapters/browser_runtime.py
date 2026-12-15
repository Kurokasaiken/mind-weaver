import json
import subprocess
import sys
import os
import time
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from . import BaseWebAdapter, WebTransportResult
from run_logger import log_provider_event

EVENTS_DIR = Path(__file__).resolve().parents[2] / ".mw" / "runs"


class BrowserRuntimeAdapter(BaseWebAdapter):
    transport = "web"

    def __init__(self, provider: str, session_path: Path):
        super().__init__(session_path)
        self.provider = provider

    def _log(self, result: WebTransportResult) -> None:
        log_provider_event(
            events_dir=EVENTS_DIR,
            provider=self.provider,
            model="web-default",
            status=result.status,
            duration_ms=result.metadata.get("duration_ms"),
            error=result.error,
            text=result.text,
        )

    def execute(self, prompt: str, timeout: int = 120, max_retries: int = 0) -> WebTransportResult:
        runtime_dir = Path(__file__).resolve().parents[2] / "browser-runtime"
        venv_python = runtime_dir / ".venv" / "bin" / "python"
        runner = runtime_dir / "runner.py"

        if not venv_python.exists():
            # Public-edition portability: the runtime can use the current
            # interpreter when a nested browser-runtime venv has not been
            # created. The dedicated venv remains preferred for browser work.
            venv_python = Path(sys.executable)
        if not runner.exists():
            result = WebTransportResult(
                status="failed",
                error=f"browser-runtime runner not found: {runner}",
            )
            self._log(result)
            return result

        start = time.time()
        headless = os.environ.get("MW_CDP_HEADLESS", "1").lower() in ("1", "true", "yes")
        cmd = [
            str(venv_python),
            str(runner),
            "--provider",
            self.provider,
            "--prompt",
            prompt,
            "--session",
            str(self.session_path),
            "--keep-alive",
            "--timeout",
            str(timeout),
        ]
        if headless:
            cmd.append("--headless")
        else:
            cmd.append("--headed")
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout + 30,
            )
        except subprocess.TimeoutExpired:
            result = WebTransportResult(status="timeout", error="browser runner timed out")
            self._log(result)
            return result

        if proc.returncode != 0:
            result = WebTransportResult(
                status="failed",
                error=proc.stderr.strip() or f"runner exit {proc.returncode}",
            )
            self._log(result)
            return result

        try:
            last_line = proc.stdout.strip().splitlines()[-1]
            data = json.loads(last_line)
        except (json.JSONDecodeError, IndexError):
            result = WebTransportResult(
                status="failed",
                error=f"runner output not JSON: {proc.stdout[:200]}",
            )
            self._log(result)
            return result

        duration_ms = int((time.time() - start) * 1000)

        # Handle new BrowserResult format from updated runner
        browser_status = data.get("status")
        if browser_status == "SUCCESS":
            status = "success"
        elif browser_status == "TIMEOUT":
            status = "timeout"
        else:
            status = "failed"

        result = WebTransportResult(
            status=status,
            text=data.get("text"),
            error=data.get("error"),
            metadata={
                "provider": self.provider,
                "transport": self.transport,
                "duration_ms": data.get("duration_ms", duration_ms),
                "debug_artifacts": data.get("debug_artifacts", {}),
            },
        )
        self._update_session(result, duration_ms)
        self._log(result)
        return result
