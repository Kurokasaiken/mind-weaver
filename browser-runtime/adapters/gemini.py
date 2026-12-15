"""Gemini web adapter for browser-runtime.

Navigates to gemini.google.com/app, sends a prompt, and extracts the latest
assistant response. Returns a standardized BrowserResult.
"""

import time
from typing import List, Optional

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout

import core.selector_chain as selector_chain
import adapters.base as base
from contracts.browser_result import BrowserResult, BrowserStatus

# The real Gemini composer is a Quill `.ql-editor` inside <rich-textarea>.
# Specific selectors first: a generic `div[contenteditable]` can match decoy
# editables elsewhere on the page and send the prompt into the void.
INPUT_SELECTORS: List[str] = [
    'rich-textarea .ql-editor[contenteditable="true"]',
    '.ql-editor[contenteditable="true"]',
    'div[contenteditable="true"][aria-label*="prompt" i]',
    'div[contenteditable="true"][aria-label*="Gemini" i]',
]

# Last-resort composer candidates — only tried if none of the specific
# selectors resolved (decoy risk, kept for resilience).
FALLBACK_INPUT_SELECTORS: List[str] = [
    'div[contenteditable="true"]',
    'textarea',
    '[role="textbox"]',
]

SEND_SELECTORS: List[str] = [
    'button[aria-label="Send message"]',
    'button.send-button',
    'button[aria-label*="Send" i]',
    'button[aria-label*="Invia" i]',
    'button[type="submit"]',
]

RESPONSE_SELECTOR = 'message-content .markdown'


def _composer_holds(element, prompt: str) -> bool:
    """True when `element`'s own text canonically contains the prompt."""
    canon = base.canonical_text(prompt)
    if not canon:
        return False
    for reader in ("inner_text", "input_value"):
        try:
            val = getattr(element, reader)() or ""
        except Exception:
            continue
        if canon in base.canonical_text(val):
            return True
    return False


def _notify_input(element) -> None:
    try:
        element.evaluate(
            """(el) => {
                el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText' }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
            }"""
        )
    except Exception:
        pass


def _insert_text(page: Page, element, prompt: str) -> None:
    # Quill ignores Playwright fill(). Preferred path is an atomic
    # execCommand insert — no key events at all. NEVER type a raw
    # multi-line prompt: press_sequentially maps '\n' to the Enter key,
    # and in this composer Enter = SEND. A raw multi-line insertion can
    # submit the first fragment as its own turn while the remainder is
    # still being typed.
    try:
        element.click(timeout=5000)
    except Exception:
        # Hidden/background tabs throttle rAF, so Playwright's stability
        # check can hang on a perfectly usable composer. Force-click skips
        # actionability checks; the evaluate below focuses anyway.
        element.click(force=True)
    try:
        element.evaluate(
            """(el, t) => {
                el.focus();
                document.execCommand('insertText', false, t);
            }""",
            prompt,
        )
    except Exception:
        pass
    if _composer_holds(element, prompt):
        _notify_input(element)
        return
    # Second path: CDP-level text insertion — still no key events, so
    # newlines can never submit mid-prompt.
    try:
        page.keyboard.insert_text(prompt)
    except Exception:
        pass
    if _composer_holds(element, prompt):
        _notify_input(element)
        return
    # Last resort: real key events, one line at a time, newlines only as
    # Shift+Enter — the only keypress that inserts a newline instead of
    # sending. Each line is a single type() call to stay well under the
    # locator timeout even for long prompts.
    for i, line in enumerate(prompt.split("\n")):
        if i:
            page.keyboard.press("Shift+Enter")
        if line:
            element.press_sequentially(
                line, delay=1, timeout=max(30000, len(line) * 6)
            )
    _notify_input(element)
    if not _composer_holds(element, prompt):
        raise PlaywrightTimeout(
            "prompt not present in Gemini composer after all insert paths"
        )


def navigate(page: Page, timeout: int = 120) -> None:
    # Always reload the base app URL to start a fresh conversation.
    # Returning early on a conversation URL would append to the existing chat.
    # Exception: the tab may already sit on bare /app (get_page just
    # navigated there) — a second goto reloads the SPA and can reset the
    # composer mid-mount, so skip it.
    if page.url.rstrip("/") != "https://gemini.google.com/app":
        page.goto(
            "https://gemini.google.com/app",
            wait_until="domcontentloaded",
            timeout=timeout * 1000,
        )


def _await_user_turn(page: Page, prompt: str, timeout: float = 10.0) -> None:
    base.verify_user_turn(page, prompt, "user-query", timeout)


def send_prompt(page: Page, prompt: str) -> None:
    try:
        input_el = selector_chain.find_one(
            page, INPUT_SELECTORS, state="visible", timeout=8000
        )
    except PlaywrightTimeout:
        input_el = selector_chain.find_one(
            page, FALLBACK_INPUT_SELECTORS, state="visible", timeout=4000
        )
    _insert_text(page, input_el, prompt)
    try:
        send_btn = selector_chain.find_one(page, SEND_SELECTORS, state="visible", timeout=3000)
        try:
            send_btn.click(timeout=5000)
        except Exception:
            send_btn.click(force=True)
    except PlaywrightTimeout:
        send_btn = None
    try:
        _await_user_turn(page, prompt, timeout=6.0)
        return
    except PlaywrightTimeout:
        pass
    # Click found nothing or did not land: press Enter at keyboard level.
    # input_el.press() hangs on Playwright actionability checks in
    # rAF-throttled background tabs; page.keyboard goes straight to the
    # focused composer, where Enter = send.
    try:
        input_el.evaluate("(el) => el.focus()")
    except Exception:
        pass
    try:
        page.keyboard.press("Enter")
    except Exception:
        pass
    _await_user_turn(page, prompt)


def _count_responses(page: Page) -> int:
    return selector_chain.find_all(page, RESPONSE_SELECTOR, timeout=2000).__len__()


# (user_selector, assistant_selector) for ordered-transcript reconciliation.
TRANSCRIPT_SELECTORS = ("user-query", "message-content")


def _user_texts(page: Page):
    """User turns render as <user-query> elements (text may carry a
    'Hai detto'/'You said' UI prefix — normalize before comparing)."""
    try:
        els = page.locator("user-query").all()
        return [(e.inner_text() or "").strip() for e in els]
    except Exception:
        return None


def _get_last_response_text(page: Page) -> str:
    try:
        return (page.locator(RESPONSE_SELECTOR).last.inner_text() or "").strip()
    except Exception:
        return ""


def extract_response(page: Page, before: int, timeout: int) -> str:
    deadline = time.time() + timeout
    last_text = ""
    stable_count = 0
    while time.time() < deadline:
        try:
            busy = page.locator('[aria-busy="true"]').count() > 0
        except Exception:
            busy = False
        responses = selector_chain.find_all(page, RESPONSE_SELECTOR)
        if len(responses) > before and not busy:
            # Last response node is the newest one; a paused render can keep
            # partial text stable for several polls, so aria-busy must gate
            # stability too (observed: truncated captures on long answers).
            text = responses[-1].inner_text().strip()
            if base.is_thinking_placeholder(text):
                time.sleep(base.POLL_SECONDS)
                continue
            if text == last_text:
                stable_count += 1
                if stable_count >= base.STABLE_READS:
                    return text
            else:
                stable_count = 0
            last_text = text

        # No more loading indicator means the model stopped generating.
        elif not busy and last_text:
            stable_count += 1
            if stable_count >= base.STABLE_READS:
                return last_text

        time.sleep(base.POLL_SECONDS)

    if last_text:
        return last_text
    raise PlaywrightTimeout("Gemini response did not stabilize")


def run(page: Page, prompt: str, timeout: int = 120) -> BrowserResult:
    start = time.time()
    try:
        navigate(page, timeout)
        before = _count_responses(page)
        send_prompt(page, prompt)
        elapsed = time.time() - start
        remaining = max(5.0, timeout - elapsed)
        text = extract_response(page, before, remaining)
        duration_ms = int((time.time() - start) * 1000)
        return BrowserResult(
            provider="gemini",
            status=BrowserStatus.SUCCESS,
            text=text,
            duration_ms=duration_ms,
        )
    except PlaywrightTimeout as exc:
        return BrowserResult(
            provider="gemini",
            status=BrowserStatus.SELECTOR_FAILURE,
            error=str(exc),
        )
    except Exception as exc:
        return BrowserResult(
            provider="gemini",
            status=BrowserStatus.UNKNOWN,
            error=str(exc),
        )


class GeminiAdapter:
    provider = "gemini"

    def _login_or_challenge(self, page: Page) -> Optional[BrowserResult]:
        for sel in [
            'h1:has-text("Sign in")',
            'h1:has-text("Log in")',
            'button:has-text("Sign in")',
            'button:has-text("Log in")',
            'input[type="password"]',
        ]:
            try:
                page.locator(sel).first.wait_for(state="visible", timeout=1200)
                return BrowserResult(
                    provider="gemini",
                    status=BrowserStatus.LOGIN_REQUIRED,
                    error="Gemini login or challenge page detected",
                )
            except Exception:
                continue
        if "gemini.google.com/app" not in page.url:
            return BrowserResult(
                provider="gemini",
                status=BrowserStatus.LOGIN_REQUIRED,
                error=f"Unexpected Gemini URL: {page.url}",
            )
        return None

    def probe(self, page: Page) -> BrowserResult:
        found = self._login_or_challenge(page)
        if found:
            return found
        return BrowserResult(provider="gemini", status=BrowserStatus.SUCCESS, text="ok")

    def dispatch(self, page: Page, prompt: str, timeout: int = 120) -> BrowserResult:
        return run(page, prompt, timeout)

    def detect_challenge(self, page: Page) -> Optional[str]:
        found = self._login_or_challenge(page)
        if found:
            return found.status.value
        return None
