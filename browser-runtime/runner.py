#!/usr/bin/env python3
"""Browser runtime entry point for Mind Weaver web provider adapters.

Connects to a shared Chromium via CDP, creates an isolated BrowserContext
per provider, and runs the selected adapter.
"""

import argparse
import logging
import os
import sys
import time
import traceback
from pathlib import Path

import yaml
from playwright.sync_api import TimeoutError as PlaywrightTimeout

sys.path.insert(0, str(Path(__file__).resolve().parent))
from adapters import get_adapter
from config.loader import load_provider_hosts
from contracts.browser_result import BrowserResult, BrowserStatus
from core.browser import AUTH_DIR, CdpBrowser, TabPool
from core.browser_session import load_session


def _load_env():
    env_path = Path(__file__).parent / ".env"
    if env_path.exists():
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ[key.strip()] = value.strip()


_PROVIDER_HOSTS = load_provider_hosts()
PROVIDER_URLS = {k: v["home_url"] for k, v in _PROVIDER_HOSTS.items()}


def _save_debug_artifacts(page, provider: str) -> dict:
    debug_dir = Path(".mw/runs/browser-debug")
    debug_dir.mkdir(parents=True, exist_ok=True)
    shot = debug_dir / f"{provider}-fail.png"
    html = debug_dir / f"{provider}-fail.html"
    try:
        page.screenshot(path=str(shot))
        html.write_text(page.content(), encoding="utf-8")
    except Exception:
        return {}
    return {
        "screenshot": str(shot),
        "html": str(html),
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    _load_env()
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", required=True)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--session", required=True, type=Path)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--keep-alive", action="store_true")
    parser.add_argument("--headless", dest="headless", action="store_true", default=True, help="Run browser in headless mode (default; no UI/focus)")
    parser.add_argument("--headed", dest="headless", action="store_false", help="Run browser headed only for deliberate manual inspection")
    args = parser.parse_args()

    session = load_session(args.session)
    url = PROVIDER_URLS.get(args.provider)
    if url is None:
        print(
            BrowserResult(
                provider=args.provider,
                status=BrowserStatus.UNKNOWN,
                error=f"Unknown provider: {args.provider}",
            ).to_json()
        )
        sys.exit(1)

    result = BrowserResult(provider=args.provider, status=BrowserStatus.UNKNOWN)
    page = None
    start = time.time()

    try:
        with CdpBrowser(keep_alive=args.keep_alive, headless=args.headless) as cdp:
            pool = TabPool(cdp, session, auth_dir=AUTH_DIR)
            try:
                page = pool.get_page(args.provider, url)

                adapter = get_adapter(args.provider)
                probe = adapter.probe(page)
                if probe.status != BrowserStatus.SUCCESS:
                    result = probe
                    result.debug_artifacts = _save_debug_artifacts(page, args.provider)
                else:
                    result = adapter.dispatch(page, args.prompt, timeout=args.timeout)
                    if result.status != BrowserStatus.SUCCESS or not result.text:
                        result.debug_artifacts = _save_debug_artifacts(page, args.provider)
            finally:
                pool.close()
    except PlaywrightTimeout as exc:
        artifacts = _save_debug_artifacts(page, args.provider) if page else {}
        result = BrowserResult(
            provider=args.provider,
            status=BrowserStatus.TIMEOUT,
            error=str(exc),
            debug_artifacts=artifacts,
        )
    except Exception as exc:
        artifacts = _save_debug_artifacts(page, args.provider) if page else {}
        result = BrowserResult(
            provider=args.provider,
            status=BrowserStatus.UNKNOWN,
            error=f"{exc}\n{traceback.format_exc()}",
            debug_artifacts=artifacts,
        )
    finally:
        result.duration_ms = int((time.time() - start) * 1000)
        if page is not None:
            # Single-shot dispatch: nothing ever re-binds this tab (there is
            # no runstate here) — leaving it open only accumulates ghost
            # tabs in the keep-alive browser.
            try:
                page.close()
            except Exception:
                pass

    print(result.to_json())


if __name__ == "__main__":
    main()
