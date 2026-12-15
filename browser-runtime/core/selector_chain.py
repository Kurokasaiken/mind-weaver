"""Fallback selector chain helpers for Playwright adapters."""

from typing import List

from playwright.sync_api import Locator, Page, TimeoutError as PlaywrightTimeout


def find_one(
    page: Page,
    selectors: List[str],
    state: str = "visible",
    timeout: float = 5000,
) -> Locator:
    for selector in selectors:
        try:
            element = page.locator(selector).first
            element.wait_for(state=state, timeout=timeout)
            return element
        except Exception:
            continue
    raise PlaywrightTimeout(f"No selector matched among {selectors!r}")


def find_all(page: Page, selector: str, timeout: float = 2000) -> List[Locator]:
    try:
        page.locator(selector).first.wait_for(state="attached", timeout=timeout)
    except Exception:
        return []
    return page.locator(selector).all()
