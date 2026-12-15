"""Claude web adapter for browser-runtime.

Navigates to claude.ai/chat, sends a prompt, and extracts the latest assistant
response. Returns a standardized BrowserResult.
"""

import time
from typing import List, Optional

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout

import core.selector_chain as selector_chain
import adapters.base as base
from contracts.browser_result import BrowserResult, BrowserStatus

# UI artifacts observed leaking into captured provider responses.
UI_NOISE_LINES = (
    "Aggiornamento della memoria",
    "Memory updated",
)

INPUT_SELECTORS: List[str] = [
    '#static-composer-input',
    'div[contenteditable="true"][aria-label*="Message" i]',
    'div[contenteditable="true"]',
    '[role="textbox"]',
    "textarea",
]

SEND_SELECTORS: List[str] = [
    'button[data-testid="chat-input-send"]',
    'button[aria-label*="Invia" i]',
    'button[aria-label*="Send" i]',
    'button[type="submit"]',
]

RESPONSE_SELECTOR = '[data-testid="assistant-message"], .font-claude-response'

USER_SELECTORS: List[str] = [
    '[data-testid="user-message"]',
    ".font-user-message",
]

# (user_selector, assistant_selector) for ordered-transcript reconciliation.
TRANSCRIPT_SELECTORS = (
    '[data-testid="user-message"], .font-user-message',
    '[data-testid="assistant-message"], .font-claude-response',
)

_CHALLENGE_SELECTORS: List[str] = [
    'input[type="password"]',
    'input[autocomplete="current-password"]',
    'input[type="email"]',
    'input[name="email"]',
    'h1:has-text("Welcome")',
    'h1:has-text("Sign in")',
    'h1:has-text("Log in")',
    'button:has-text("Sign in")',
    'button:has-text("Log in")',
    'button:has-text("Accedi")',
    '[data-testid="login-button"]',
]


def _insert_text(element, prompt: str) -> None:
    element.evaluate(
        """(el, text) => {
            el.focus();
            el.click();
            const tag = (el.tagName || '').toLowerCase();
            if (tag === 'textarea' || tag === 'input') {
                const setter = Object.getOwnPropertyDescriptor(
                    window.HTMLTextAreaElement.prototype, 'value'
                )?.set || Object.getOwnPropertyDescriptor(
                    window.HTMLInputElement.prototype, 'value'
                )?.set;
                if (setter) setter.call(el, text); else el.value = text;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                return el.value;
            }
            document.execCommand('selectAll', false, null);
            document.execCommand('delete', false, null);
            document.execCommand('insertText', false, text);
            el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: text }));
            return el.textContent;
        }""",
        prompt,
    )


def _dismiss_overlays(page: Page) -> None:
    """Try to dismiss any blocking overlays, modals, or onboarding."""
    overlay_selectors = [
        '[role="dialog"]',
        '[role="alertdialog"]',
        '[data-testid*="modal"]',
        '[data-testid*="banner"]',
    ]
    for sel in overlay_selectors:
        try:
            overlays = page.locator(sel).all()
            for overlay in overlays:
                if not overlay.is_visible():
                    continue
                for btn_text in (
                    "Close",
                    "Dismiss",
                    "Got it",
                    "Continue",
                    "Next",
                    "I agree",
                    "Accept",
                    "Agree",
                    "Skip",
                    "Maybe later",
                    "Not now",
                ):
                    try:
                        btn = overlay.locator(f'button:has-text("{btn_text}")').first
                        if btn.is_visible():
                            btn.click(timeout=3000)
                            time.sleep(0.5)
                            return
                    except Exception:
                        continue
                for close_sel in (
                    '[data-testid="close"]',
                    '[aria-label*="Close" i]',
                    'button[aria-label*="close" i]',
                ):
                    try:
                        btn = overlay.locator(close_sel).first
                        if btn.is_visible():
                            btn.click(timeout=3000)
                            time.sleep(0.5)
                            return
                    except Exception:
                        continue
        except Exception:
            continue
    try:
        page.keyboard.press("Escape")
        time.sleep(0.5)
    except Exception:
        pass


def _login_or_challenge(page: Page) -> Optional[BrowserResult]:
    for sel in _CHALLENGE_SELECTORS:
        try:
            page.locator(sel).first.wait_for(state="visible", timeout=1200)
            return BrowserResult(
                provider="claude",
                status=BrowserStatus.LOGIN_REQUIRED,
                error=f"Claude login or challenge screen detected: {sel}",
            )
        except Exception:
            continue
    return None


def navigate(page: Page, timeout: int = 120) -> None:
    # Always start from a fresh conversation. "claude.ai/new" is the
    # explicit new-chat landing page; "claude.ai/chat" may resume the
    # current conversation if it already has an id.
    if "claude.ai/new" in page.url:
        _dismiss_overlays(page)
        return
    page.goto(
        "https://claude.ai/new",
        wait_until="domcontentloaded",
        timeout=timeout * 1000,
    )
    _dismiss_overlays(page)


def send_prompt(page: Page, prompt: str) -> None:
    _dismiss_overlays(page)
    input_el = selector_chain.find_one(page, INPUT_SELECTORS, state="visible", timeout=5000)
    _insert_text(input_el, prompt)
    try:
        send_btn = selector_chain.find_one(page, SEND_SELECTORS, state="visible", timeout=3000)
        send_btn.click()
    except PlaywrightTimeout:
        input_el.press("Enter")
    base.verify_user_turn(page, prompt, TRANSCRIPT_SELECTORS[0])


def _count_responses(page: Page) -> int:
    return selector_chain.find_all(page, RESPONSE_SELECTOR, timeout=2000).__len__()


def _user_texts(page: Page):
    for sel in USER_SELECTORS:
        try:
            els = page.locator(sel).all()
            if els:
                return [(e.inner_text() or "").strip() for e in els]
        except Exception:
            continue
    return None  # cannot enumerate user turns -> reconcile stays conservative


def _get_last_response_text(page: Page) -> str:
    try:
        return (page.locator(RESPONSE_SELECTOR).last.inner_text() or "").strip()
    except Exception:
        return ""


def _strip_ui_noise(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip() not in UI_NOISE_LINES]
    return "\n".join(lines).strip()


def extract_response(page: Page, before: int, timeout: int) -> str:
    deadline = time.time() + timeout
    last_text = ""
    stable_count = 0
    while time.time() < deadline:
        responses = selector_chain.find_all(page, RESPONSE_SELECTOR)
        if len(responses) > before:
            text = _strip_ui_noise(responses[-1].inner_text().strip())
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
        time.sleep(base.POLL_SECONDS)
    if last_text:
        return last_text
    raise PlaywrightTimeout("Claude response did not stabilize")


def run(page: Page, prompt: str, timeout: int = 120) -> BrowserResult:
    start = time.time()
    try:
        navigate(page, timeout)
        challenge = _login_or_challenge(page)
        if challenge:
            return challenge
        before = _count_responses(page)
        send_prompt(page, prompt)
        elapsed = time.time() - start
        remaining = max(5.0, timeout - elapsed)
        text = extract_response(page, before, remaining)
        duration_ms = int((time.time() - start) * 1000)
        return BrowserResult(
            provider="claude",
            status=BrowserStatus.SUCCESS,
            text=text,
            duration_ms=duration_ms,
        )
    except PlaywrightTimeout as exc:
        return BrowserResult(
            provider="claude",
            status=BrowserStatus.SELECTOR_FAILURE,
            error=str(exc),
        )
    except Exception as exc:
        return BrowserResult(
            provider="claude",
            status=BrowserStatus.UNKNOWN,
            error=str(exc),
        )
