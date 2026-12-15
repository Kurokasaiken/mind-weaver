"""DeepSeek web adapter for browser-runtime.

Navigates to chat.deepseek.com, sends a prompt, and extracts the latest
assistant response. Returns a standardized BrowserResult.
"""

import time
from typing import List

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout

import core.selector_chain as selector_chain
import adapters.base as base
from contracts.browser_result import BrowserResult, BrowserStatus

INPUT_SELECTORS: List[str] = [
    'textarea[placeholder*="Messaggio" i]',
    'textarea[placeholder*="Message" i]',
    'textarea[placeholder*="message" i]',
    'textarea',
    '[role="textbox"]',
]

RESPONSE_SELECTORS: List[str] = [
    # Assistant turns render as .ds-message >
    # .ds-markdown.ds-assistant-message-main-content. Generic selectors can
    # miss this structure and cause extraction timeouts.
    '.ds-assistant-message-main-content',
    '.ds-markdown',
    '.markdown-body',
    '[data-role="message"]',
    'main article',
]

SIGN_IN_SELECTORS: List[str] = [
    'input[type="password"]',
    '.ds-sign-in-form__main',
    'input[autocomplete="current-password"]',
    'button:has-text("Log in")',
    'button:has-text("Accedi")',
]


def _is_login_required(page: Page) -> bool:
    for sel in SIGN_IN_SELECTORS:
        try:
            el = page.locator(sel).first
            el.wait_for(state="visible", timeout=1500)
            return True
        except Exception:
            continue
    return False


def navigate(page: Page, timeout: int = 120) -> None:
    page.goto(
        "https://chat.deepseek.com/",
        wait_until="domcontentloaded",
        timeout=timeout * 1000,
    )


def send_prompt(page: Page, prompt: str) -> None:
    input_el = selector_chain.find_one(page, INPUT_SELECTORS, state="visible", timeout=10000)
    try:
        input_el.fill("", timeout=5000)
        input_el.fill(prompt, timeout=15000)
    except PlaywrightTimeout:
        # fill() stalls on background tabs with long prompts; set the value at
        # DOM level and dispatch input/change so the framework registers it.
        input_el.evaluate(
            """(el, text) => {
                el.value = text;
                el.dispatchEvent(new Event('input', {bubbles: true}));
                el.dispatchEvent(new Event('change', {bubbles: true}));
            }""",
            prompt,
        )
    input_el.focus()
    time.sleep(0.3)
    page.keyboard.press("Enter")
    base.verify_user_turn(page, prompt, TRANSCRIPT_SELECTORS[0])


# (user_selector, assistant_selector) for ordered-transcript reconciliation.
TRANSCRIPT_SELECTORS = (
    ".ds-message:not(:has(.ds-assistant-message-main-content))",
    ".ds-message:has(.ds-assistant-message-main-content)",
)


def _user_texts(page: Page):
    """User turns = .ds-message rows that do NOT contain assistant content."""
    try:
        return [
            (e.inner_text() or "").strip()
            for e in page.locator(
                ".ds-message:not(:has(.ds-assistant-message-main-content))"
            ).all()
        ]
    except Exception:
        return None


def _get_last_response_text(page: Page) -> str:
    try:
        loc = page.locator(".ds-assistant-message-main-content").last
        return (loc.inner_text() or "").strip()
    except Exception:
        return ""


def _count_responses(page: Page) -> int:
    for sel in RESPONSE_SELECTORS:
        try:
            count = page.locator(sel).count()
            if count > 0:
                return count
        except Exception:
            continue
    return 0


SPURIOUS_TEXTS = (
    "One more step",
    "proceed",
    "Sign in",
    "Log in",
    "Accedi",
    "cookie",
)


def _is_spurious(text: str) -> bool:
    lowered = text.lower()
    return any(spur.lower() in lowered for spur in SPURIOUS_TEXTS)


def _extract_last_response(page: Page, prompt: str) -> str:
    for sel in RESPONSE_SELECTORS:
        try:
            elements = page.locator(sel).all()
            if elements:
                for el in reversed(elements):
                    text = el.inner_text().strip()
                    if (
                        text
                        and text != prompt.strip()
                        and not _is_spurious(text)
                        and len(text) > 1
                    ):
                        return text
        except Exception:
            continue
    return ""


def extract_response(page: Page, before: int, prompt: str, timeout: int) -> str:
    deadline = time.time() + timeout
    last_text = ""
    stable_count = 0
    while time.time() < deadline:
        count = _count_responses(page)
        if count > before:
            text = _extract_last_response(page, prompt)
            if text and not base.is_thinking_placeholder(text):
                if text == last_text:
                    stable_count += 1
                    if stable_count >= base.STABLE_READS:
                        return text
                else:
                    stable_count = 0
                last_text = text
        time.sleep(base.POLL_SECONDS)

    if last_text:
        return last_text
    raise PlaywrightTimeout("DeepSeek response did not stabilize")


def run(page: Page, prompt: str, timeout: int = 120) -> BrowserResult:
    start = time.time()
    try:
        navigate(page, timeout)
        if _is_login_required(page):
            return BrowserResult(
                provider="deepseek",
                status=BrowserStatus.LOGIN_REQUIRED,
                error="DeepSeek login page detected; session cookies may be expired",
            )
        before = _count_responses(page)
        send_prompt(page, prompt)
        elapsed = time.time() - start
        remaining = max(5.0, timeout - elapsed)
        text = extract_response(page, before, prompt, remaining)
        duration_ms = int((time.time() - start) * 1000)
        return BrowserResult(
            provider="deepseek",
            status=BrowserStatus.SUCCESS,
            text=text,
            duration_ms=duration_ms,
        )
    except PlaywrightTimeout as exc:
        return BrowserResult(
            provider="deepseek",
            status=BrowserStatus.SELECTOR_FAILURE,
            error=str(exc),
        )
    except Exception as exc:
        return BrowserResult(
            provider="deepseek",
            status=BrowserStatus.UNKNOWN,
            error=str(exc),
        )
