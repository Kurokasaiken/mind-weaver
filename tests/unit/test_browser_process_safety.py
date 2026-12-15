import sys
from pathlib import Path

REPO = Path(__file__).parents[2]
sys.path.insert(0, str(REPO / "browser-runtime"))

from core.browser import _is_managed_browser_command  # noqa: E402


def test_managed_browser_command_requires_mw_profile_and_port():
    cmd = (
        "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary "
        "--remote-debugging-port=9222 --user-data-dir=/tmp/mw-cdp-123"
    )
    assert _is_managed_browser_command(cmd, 9222)


def test_foreign_process_on_same_port_is_not_managed():
    cmd = "python3 -m http.server 9222"
    assert not _is_managed_browser_command(cmd, 9222)


def test_browser_without_managed_profile_is_not_managed():
    cmd = (
        "/usr/bin/google-chrome --remote-debugging-port=9222 "
        "--user-data-dir=personal-chrome"
    )
    assert not _is_managed_browser_command(cmd, 9222)
