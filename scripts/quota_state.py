#!/usr/bin/env python3
"""Quota cooldown state: skip exhausted providers without probing.

State lives in .mw/quota-state.json:

    {"providers": {"<provider>/<model>": {"cooldown_until": "<iso8601>",
                                          "reason": "<kind>",
                                          "set_at": "<iso8601>"}}}

Cooldown policy:
    rpm    -> +60 s             (per-minute rate limits, generic 429)
    hourly -> +1 hour           (provider-specific usage windows)
    rpd    -> next UTC midnight (per-day request limits)
    weekly -> +7 days           (weekly quota evidence)

Provider-specific implicit-window behavior is configurable through
comma-separated environment variables:
    MW_WEEKLY_QUOTA_PROVIDERS   quota-ish errors imply a weekly cooldown
    MW_WINDOWED_QUOTA_PROVIDERS quota-ish errors imply an hourly cooldown

Errors that do not classify as a quota event never write state — a network
blip must not park a provider. A successful call clears any stale entry for
that provider/model. All functions are fail-safe: a missing/corrupt state
file means "no cooldown", never a crash.
"""

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE_PATH = Path(__file__).resolve().parent.parent / ".mw" / "quota-state.json"

RPM_SECONDS = 60
HOURLY_SECONDS = 3600
WEEKLY_SECONDS = 7 * 24 * 3600

def _provider_set(env_name: str) -> set[str]:
    return {
        item.strip().lower()
        for item in os.environ.get(env_name, "").split(",")
        if item.strip()
    }


def _weekly_providers() -> set[str]:
    return _provider_set("MW_WEEKLY_QUOTA_PROVIDERS")


def _windowed_providers() -> set[str]:
    return _provider_set("MW_WINDOWED_QUOTA_PROVIDERS")

_WEEKLY_RE = re.compile(r"week|7\s*days?", re.I)
_RPD_RE = re.compile(
    r"per[- ]?day|daily|\brpd\b|free-models-per-day|requests? per day", re.I
)
_RPM_RE = re.compile(
    r"429|rate.?limit|too many requests|throttl|resource_exhausted|"
    r"insufficient_quota|quota|per[- ]?minute|\brpm\b",
    re.I,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _key(provider: str, model: str) -> str:
    return f"{provider}/{model}"


def _load() -> dict:
    try:
        with STATE_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("providers"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"providers": {}}


def _save(state: dict) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        tmp.replace(STATE_PATH)
    except OSError as e:
        print(f"[quota-state] save failed: {e}", file=sys.stderr)


def _parse_ts(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def cooldown_remaining(provider: str, model: str, now: datetime | None = None) -> float:
    """Seconds left in cooldown; 0 when absent or expired."""
    entry = _load()["providers"].get(_key(provider, model))
    if not entry:
        return 0.0
    until = _parse_ts(entry.get("cooldown_until", ""))
    if until is None:
        return 0.0
    return max(0.0, (until - (now or _now())).total_seconds())


def is_cooled(provider: str, model: str) -> bool:
    return cooldown_remaining(provider, model) > 0


def classify_error(provider: str, error: str) -> str | None:
    """Map a failure string to a cooldown kind, or None when it is not a
    quota event. Provider-specific configured rules run first; generic
    patterns then classify the API transports."""
    e = (error or "").lower()
    if not e:
        return None
    provider_key = provider.lower()
    if provider_key in _weekly_providers():
        # Tight patterns only. CLI argument/help text can contain words such
        # as "usage" or "time limit" without describing a quota event.
        if re.search(
            r"quota|rate.?limit|usage.?limit|exhaust|week|too many|"
            r"resource_exhausted|429",
            e,
        ):
            return "weekly"
        return None
    if _WEEKLY_RE.search(e):
        return "weekly"
    if _RPD_RE.search(e):
        return "rpd"
    if provider_key in _windowed_providers() and re.search(
        r"usage.?limit|quota|rate.?limit|429|too many", e
    ):
        return "hourly"
    if _RPM_RE.search(e):
        return "rpm"
    return None


def _until_for(kind: str, now: datetime) -> datetime:
    if kind == "rpm":
        return now + timedelta(seconds=RPM_SECONDS)
    if kind == "hourly":
        return now + timedelta(seconds=HOURLY_SECONDS)
    if kind == "rpd":
        tomorrow = now.date() + timedelta(days=1)
        return datetime(tomorrow.year, tomorrow.month, tomorrow.day,
                        tzinfo=timezone.utc)
    return now + timedelta(seconds=WEEKLY_SECONDS)  # weekly


def record_error(provider: str, model: str, error: str) -> str | None:
    """Classify the error; if it is a quota event, write cooldown_until and
    return the kind. Returns None for non-quota failures."""
    kind = classify_error(provider, error)
    if kind is None:
        return None
    now = _now()
    state = _load()
    state["providers"][_key(provider, model)] = {
        "cooldown_until": _until_for(kind, now).isoformat(timespec="seconds"),
        "reason": kind,
        "set_at": now.isoformat(timespec="seconds"),
    }
    _save(state)
    return kind


def clear(provider: str, model: str) -> None:
    """Drop a stale cooldown entry after a successful call."""
    state = _load()
    if state["providers"].pop(_key(provider, model), None) is not None:
        _save(state)


def status() -> dict:
    """Return current cooldown entries with seconds remaining."""
    now = _now()
    out = {}
    for k, entry in _load()["providers"].items():
        until = _parse_ts(entry.get("cooldown_until", ""))
        remaining = (until - now).total_seconds() if until else 0
        out[k] = {**entry, "remaining_s": max(0, int(remaining))}
    return out
