import datetime
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

import yaml


@dataclass
class WebTransportResult:
    status: str  # success, failed, timeout, rate_limited
    text: Optional[str] = None
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


class BaseWebAdapter:
    transport: str = "web"

    def __init__(self, session_path: Path):
        self.session_path = Path(session_path)
        self.session = yaml.safe_load(self.session_path.read_text(encoding="utf-8"))
        # Reset stale flags: the only reliable health check is the next attempt.
        self.session["refresh_needed"] = False
        self.session["status"] = "active"
        self.session_path.write_text(
            yaml.safe_dump(self.session, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )

    def _update_session(self, result: WebTransportResult, duration_ms: int) -> None:
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.session["last_used"] = now
        self.session["status"] = "active" if result.status == "success" else "refresh_needed"
        self.session["refresh_needed"] = result.status != "success"
        if result.error:
            self.session["last_error"] = result.error
        self.session_path.write_text(
            yaml.safe_dump(self.session, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )

    def execute(self, prompt: str, timeout: int = 120, max_retries: int = 0) -> WebTransportResult:
        raise NotImplementedError


def get_adapter(provider: str):
    from .browser_runtime import BrowserRuntimeAdapter

    return lambda session_path: BrowserRuntimeAdapter(provider, session_path)
