import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import providers  # noqa: E402
import quota_state as qs  # noqa: E402


@pytest.fixture(autouse=True)
def tmp_state(tmp_path, monkeypatch):
    """Redirect state and provider-window configuration to test-local values."""
    monkeypatch.setattr(qs, "STATE_PATH", tmp_path / "quota-state.json")
    monkeypatch.setenv("MW_WEEKLY_QUOTA_PROVIDERS", "weeklyapi")
    monkeypatch.setenv("MW_WINDOWED_QUOTA_PROVIDERS", "windowedapi")
    yield


# --- classify_error -------------------------------------------------------

@pytest.mark.parametrize("provider,error,expected", [
    ("groq", "rate_limit (429)", "rpm"),
    ("groq", "Rate limit exceeded: free-models-per-day", "rpd"),
    ("openrouter", "429 Too Many Requests: free-models-per-day", "rpd"),
    ("gemini", "429 quota exceeded: requests per day", "rpd"),
    ("openrouter", "insufficient_quota: add credits", "rpm"),
    ("weeklyapi", "quota exhausted for this week", "weekly"),
    ("weeklyapi", "usage limit reached", "weekly"),
    ("weeklyapi", "client binary not found on PATH", None),
    # Argument/help text can contain "usage" and "time limit" without being
    # a quota event; it must not park the provider for a week.
    ("weeklyapi", "client exit 2: usage: client [-h] ... --print-timeout  Optional time "
                  "limit for print mode", None),
    ("weeklyapi", "client exit 1: error: unrecognized arguments: --bad-flag", None),
    ("windowedapi", "usage limit reached, try again next week", "weekly"),
    ("windowedapi", "usage limit reached", "hourly"),
    ("gemini", "connection reset by peer", None),
    ("groq", "", None),
])
def test_classify_error(provider, error, expected):
    assert qs.classify_error(provider, error) == expected


# --- record_error / cooldown durations ------------------------------------

def test_rpm_cooldown_is_60s():
    assert qs.record_error("groq", "m", "rate_limit (429)") == "rpm"
    assert 0 < qs.cooldown_remaining("groq", "m") <= 60


def test_hourly_cooldown_is_1h():
    assert qs.record_error("windowedapi", "m", "usage limit reached") == "hourly"
    assert 3500 < qs.cooldown_remaining("windowedapi", "m") <= 3600


def test_rpd_cooldown_lands_on_utc_midnight():
    assert qs.record_error("gemini", "m", "requests per day exceeded") == "rpd"
    state = qs._load()["providers"]["gemini/m"]
    until = datetime.fromisoformat(state["cooldown_until"])
    assert until.tzinfo == timezone.utc
    assert (until.hour, until.minute, until.second) == (0, 0, 0)
    assert until.date() == (datetime.now(timezone.utc).date()
                            + timedelta(days=1))


def test_weekly_cooldown_is_7d():
    assert qs.record_error("weeklyapi", "m", "quota exhausted") == "weekly"
    remaining = qs.cooldown_remaining("weeklyapi", "m")
    assert 6.9 * 86400 < remaining <= 7 * 86400


def test_non_quota_error_writes_nothing():
    assert qs.record_error("groq", "m", "connection reset by peer") is None
    assert not qs.STATE_PATH.exists()


def test_cooled_entry_blocks_and_clear_releases():
    qs.record_error("groq", "m", "429")
    assert qs.is_cooled("groq", "m")
    qs.clear("groq", "m")
    assert not qs.is_cooled("groq", "m")


def test_corrupt_state_file_means_no_cooldown(tmp_path):
    qs.STATE_PATH.write_text("{not json", encoding="utf-8")
    assert not qs.is_cooled("groq", "m")
    assert qs.cooldown_remaining("groq", "m") == 0


def test_status_reports_remaining():
    qs.record_error("weeklyapi", "m", "quota exhausted")
    s = qs.status()
    assert s["weeklyapi/m"]["reason"] == "weekly"
    assert s["weeklyapi/m"]["remaining_s"] > 0


# --- call_model integration (dispatch mocked, no network) ------------------

def test_call_model_skips_cooled_provider(monkeypatch):
    called = []
    monkeypatch.setattr(
        providers, "_dispatch",
        lambda *a, **k: called.append(1) or {"success": True})
    qs.record_error("groq", "m", "429")
    r = providers.call_model("groq", "m", [{"role": "user", "content": "hi"}])
    assert r["success"] is False and r["cooldown"] is True
    assert called == []  # no probe call was made


def test_call_model_records_quota_failure(monkeypatch):
    monkeypatch.setattr(
        providers, "_dispatch",
        lambda *a, **k: {"success": False, "provider": "groq", "model": "m",
                         "error": "rate_limit (429)"})
    r = providers.call_model("groq", "m", [{"role": "user", "content": "hi"}])
    assert r["cooldown_kind"] == "rpm"
    assert qs.is_cooled("groq", "m")


def test_call_model_clears_stale_cooldown_on_success(monkeypatch):
    qs.record_error("groq", "m", "429")
    qs.clear("groq", "m")
    monkeypatch.setattr(
        providers, "_dispatch",
        lambda *a, **k: {"success": True, "provider": "groq", "model": "m"})
    r = providers.call_model("groq", "m", [{"role": "user", "content": "hi"}])
    assert r["success"] is True
    assert not qs.is_cooled("groq", "m")


def test_naive_timestamp_is_treated_as_invalid_not_crash():
    qs.STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    qs.STATE_PATH.write_text(
        '{"providers": {"groq/m": {"cooldown_until": "2999-01-01T00:00:00"}}}',
        encoding="utf-8",
    )
    assert qs.cooldown_remaining("groq", "m") == 0
