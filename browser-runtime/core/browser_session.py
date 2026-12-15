"""Session loading and Playwright context helpers."""

from pathlib import Path
from typing import Any, Dict

import yaml


def load_session(session_path: Path) -> Dict[str, Any]:
    return yaml.safe_load(session_path.read_text(encoding="utf-8"))


def build_storage_state(session: Dict[str, Any]) -> Dict[str, Any]:
    cookies = session.get("cookies") or []
    return {"cookies": cookies, "origins": []}


def get_user_agent(session: Dict[str, Any]) -> str:
    return session.get(
        "headers",
        {},
    ).get(
        "User-Agent",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    )
