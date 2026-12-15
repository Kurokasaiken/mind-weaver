"""Standard contract for browser-runtime provider outcomes."""

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional


class BrowserStatus(str, Enum):
    SUCCESS = "SUCCESS"
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    TIMEOUT = "TIMEOUT"
    SELECTOR_FAILURE = "SELECTOR_FAILURE"
    NETWORK_ERROR = "NETWORK_ERROR"
    UNKNOWN = "UNKNOWN"


@dataclass
class BrowserResult:
    provider: str
    status: BrowserStatus
    text: Optional[str] = None
    duration_ms: Optional[int] = None
    debug_artifacts: Dict[str, Optional[str]] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "status": self.status.value,
            "text": self.text,
            "duration_ms": self.duration_ms,
            "debug_artifacts": self.debug_artifacts,
            "error": self.error,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)
