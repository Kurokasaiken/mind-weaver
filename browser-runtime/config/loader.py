"""Configuration loader for browser-runtime."""

import json
from pathlib import Path
from typing import Any, Dict


ROOT = Path(__file__).resolve().parent.parent


def load_provider_hosts() -> Dict[str, Any]:
    """Return the provider → {home_url, match_hosts} registry."""
    path = ROOT / "config" / "provider_hosts.json"
    return json.loads(path.read_text(encoding="utf-8"))
