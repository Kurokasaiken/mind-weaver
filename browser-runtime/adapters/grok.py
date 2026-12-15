"""Grok web adapter for browser-runtime.

Navigates to grok.com, sends a prompt, and extracts the latest assistant
response. Returns a standardized BrowserResult.

Grok uses TipTap/ProseMirror for input and renders responses inside
message containers. The cookie consent banner must be dismissed first.
"""

import time
from typing import List

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout

import core.selector_chain as selector_chain
import adapters.base as base
from contracts.browser_result import BrowserResult, BrowserStatus

INPUT_SELECTORS: List[str] = [
    '[data-testid="chat-input"] [contenteditable="true"]',
    'div.tiptap.ProseMirror[contenteditable="true"]',
    '.ProseMirror[contenteditable="true"]',
    '[aria-label*="Ask Grok" i]',
    '[role="textbox"]',
    'div[contenteditable="true"]',
    'textarea',
]

# Grok moved to data-testid hooks: user turns are
# [data-testid="user-message"], assistant turns
# [data-testid="assistant-message"]. The older signals (.message-bubble,
# .response-content-markdown, rounded-3xl, bg-surface-user-*) were all
# dropped by UI updates (2026-11).
ASSISTANT_SELECTOR = '[data-testid="assistant-message"]'
USER_SELECTOR = '[data-testid="user-message"]'

# Grok response containers — ordered from most to least specific.
RESPONSE_SELECTORS: List[str] = [
    ASSISTANT_SELECTOR,
    '.response-content-markdown',
    '[class*="response" i]',
    '[class*="message" i][class*="content" i]',
    '.markdown',
    'article',
]


# (user_selector, assistant_selector) for ordered-transcript reconciliation.
TRANSCRIPT_SELECTORS = (
    USER_SELECTOR,
    ASSISTANT_SELECTOR,
)


def _count_responses(page: Page) -> int:
    try:
        return page.locator(ASSISTANT_SELECTOR).count()
    except Exception:
        return 0


def _user_texts(page: Page):
    """User bubbles are .message-bubble without .response-content-markdown."""
    try:
        return [
            (e.inner_text() or "").strip()
            for e in page.locator(USER_SELECTOR).all()
        ]
    except Exception:
        return None


def _get_last_response_text(page: Page) -> str:
    try:
        loc = page.locator(ASSISTANT_SELECTOR).last
        return (loc.inner_text() or "").strip()
    except Exception:
        return ""

SIGN_IN_SELECTORS: List[str] = [
    'input[type="password"]',
    'input[name="password"]',
    'button:has-text("Sign in")',
    'button:has-text("Log in")',
    'a[href*="login"]',
]

COOKIE_SELECTORS: List[str] = [
    'button:has-text("Consenti tutti")',
    'button:has-text("Accept")',
    'button:has-text("Accept all")',
    'button:has-text("Accetta")',
    'button:has-text("Accetta tutto")',
    'button:has-text("Allow all")',
    'button:has-text("Got it")',
    'button:has-text("Consenti")',
    '[aria-label*="cookie" i] button',
    '[class*="cookie" i] button:has-text("Accept")',
    '#onetrust-accept-btn-handler',
    'button#onetrust-accept-btn-handler',
    '[class*="consent" i] button:has-text("Consenti")',
]


def _dismiss_cookie_banner(page: Page) -> None:
    for sel in COOKIE_SELECTORS:
        try:
            btn = page.locator(sel).first
            if btn.is_visible(timeout=800):
                btn.click(timeout=2000)
                time.sleep(0.5)
                return
        except Exception:
            continue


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
    """Navigate to grok.com. The homepage IS a fresh chat input.
    Do NOT click 'new chat' — the sidebar items are old conversations,
    not the current input."""
    # If we landed on a specific conversation, return to the home page so
    # the next prompt starts a new chat instead of appending to the old one.
    if page.url.rstrip("/") != "https://grok.com":
        page.goto(
            "https://grok.com/",
            wait_until="domcontentloaded",
            timeout=timeout * 1000,
        )
    _dismiss_cookie_banner(page)
    # Wait for the input to be ready — the TipTap editor takes a moment.
    try:
        page.locator('div.tiptap.ProseMirror[contenteditable="true"]').first.wait_for(
            state="visible", timeout=8000
        )
    except Exception:
        pass


def _fill_input(page: Page, element, prompt: str) -> None:
    try:
        element.click()
        element.evaluate(
            """(el, text) => {
                el.focus();
                const tag = (el.tagName || '').toLowerCase();
                if (tag === 'textarea' || tag === 'input') {
                    const setter = Object.getOwnPropertyDescriptor(
                        window.HTMLTextAreaElement.prototype, 'value'
                    )?.set;
                    if (setter) setter.call(el, text); else el.value = text;
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    return;
                }
                // contenteditable / TipTap / ProseMirror
                const range = document.createRange();
                const sel = window.getSelection();
                range.selectNodeContents(el);
                sel.removeAllRanges();
                sel.addRange(range);
                document.execCommand('delete', false, null);
                document.execCommand('insertText', false, text);
                el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: text }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
            }""",
            prompt,
        )
    except Exception:
        element.fill(prompt)


def send_prompt(page: Page, prompt: str) -> None:
    _dismiss_cookie_banner(page)
    input_el = selector_chain.find_one(page, INPUT_SELECTORS, state="visible", timeout=10000)
    _fill_input(page, input_el, prompt)
    time.sleep(0.3)
    try:
        send_btn = selector_chain.find_one(
            page,
            [
                'button[aria-label*="Send" i]',
                'button[type="submit"]',
                'button:has-text("Send")',
            ],
            state="visible",
            timeout=2000,
        )
        send_btn.click()
    except PlaywrightTimeout:
        try:
            input_el.press("Enter", timeout=5000)
        except PlaywrightTimeout:
            # elementHandle.press() stalls on actionability in background tabs;
            # the composer is already focused, so a keyboard-level Enter lands.
            page.keyboard.press("Enter")
    base.verify_user_turn(page, prompt, TRANSCRIPT_SELECTORS[0])


def _extract_response(page: Page, prompt: str) -> str:
    """Extract the assistant response from the page.

    Strategy: after the prompt is submitted, Grok navigates to a
    conversation URL (e.g. /chat/...). We wait for the response to
    appear, then extract the text of the last assistant message
    in the conversation area.
    """
    try:
        # Wait for the page to navigate to a conversation URL
        # or for a response element to appear
        try:
            page.wait_for_url("**/chat/**", timeout=5000)
        except Exception:
            pass

        # Get the full page content and find the response
        # Grok renders responses inside specific containers
        text = page.evaluate(
            """() => {
                // Walk the response selectors from most to least specific and
                // take the LAST element of the first selector that has a
                // substantial block — a broad query returns nested children
                // (or trailing UI), not the response container.
                // index 0 is assistant-scoped: any non-empty text counts
                // (short replies like "READY" are legitimate). Broad
                // fallbacks keep a length floor to skip UI fragments.
                const sels = [
                    ['[data-testid="assistant-message"]', 0],
                    ['.response-content-markdown', 0],
                    ['.message-bubble:has(.response-content-markdown)', 0],
                    ['[class*="response" i]', 20],
                    ['[class*="message" i][class*="content" i]', 20],
                    ['.markdown', 20],
                    ['article', 20],
                ];
                for (const [sel, minLen] of sels) {
                    const els = document.querySelectorAll(sel);
                    for (let i = els.length - 1; i >= 0; i--) {
                        const t = (els[i].innerText || '').trim();
                        if (t.length > minLen) return t;
                    }
                }
                // Fallback: body text after the prompt
                return document.body.innerText || '';
            }"""
        )
        if not text:
            return ""

        # Remove the prompt text if present
        prompt_short = prompt[:60].strip()
        idx = text.find(prompt_short)
        if idx >= 0:
            text = text[idx + len(prompt_short):].strip()

        # Clean: remove UI lines and suggestion chips.
        # Suggestion chips are short action phrases at the end.
        # Take the first substantial block of text as the response.
        lines = []
        for line in text.split("\n"):
            line = line.strip()
            if not line or _is_spurious(line) or len(line) < 3:
                continue
            lines.append(line)

        if not lines:
            return ""

        # Keep the whole response; only trim trailing suggestion chips —
        # short action phrases appended AFTER the real response.
        # A single-line response is never a chip: "FINISH", "DONE", "4"
        # are legitimate answers and must survive.
        while len(lines) > 1:
            last = lines[-1]
            if (
                len(last) < 60
                and not last.endswith(('.', ':', '!', '?', ')'))
                and last[0].isupper()
                and len(last.split()) <= 6
            ):
                lines.pop()
            else:
                break

        return "\n".join(lines)
    except Exception:
        return ""


SPURIOUS_TEXTS = (
    "Ask Grok",
    "Sign in",
    "Log in",
    "cookie",
    "Accept",
    "Continue with",
    "Collega gli account",
    "Sblocca funzionalit",
    "Cosa dovremmo",
    "Attiva/Disattiva",
    "Sto lavorando",
    "Veloce",
    "Pensiero",
    "Ricerca",
    "Automazioni",
    "Aggiungi progetto",
)

RATE_LIMIT_PHRASES = (
    "SuperGrok",
    "limite venga resettato",
    "limiti molto più elevati",
    "prima che il limite",
    "rate limit",
)


def _is_spurious(text: str) -> bool:
    # Chip/UI labels are short; a long line merely *containing* a chip word
    # (e.g. "ricerca", "pensiero") is legitimate response content.
    if len(text) > 60:
        return False
    lowered = text.lower()
    return any(spur.lower() in lowered for spur in SPURIOUS_TEXTS)


def _is_rate_limited(text: str) -> bool:
    lowered = text.lower()
    return any(phrase.lower() in lowered for phrase in RATE_LIMIT_PHRASES)


def extract_response(page: Page, prompt: str, timeout: int) -> str:
    deadline = time.time() + timeout
    last_text = ""
    stable_count = 0
    while time.time() < deadline:
        text = _extract_response(page, prompt)
        if text and text != prompt.strip():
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
    raise PlaywrightTimeout("Grok response did not stabilize")


def run(page: Page, prompt: str, timeout: int = 120) -> BrowserResult:
    start = time.time()
    try:
        navigate(page, timeout)
        if _is_login_required(page):
            return BrowserResult(
                provider="grok",
                status=BrowserStatus.LOGIN_REQUIRED,
                error="Grok login page detected; session cookies may be expired or wrong domain",
            )
        send_prompt(page, prompt)
        elapsed = time.time() - start
        remaining = max(5.0, timeout - elapsed)
        text = extract_response(page, prompt, remaining)
        if _is_rate_limited(text):
            return BrowserResult(
                provider="grok",
                status=BrowserStatus.UNKNOWN,
                error="Grok rate limit / SuperGrok upsell detected",
            )
        duration_ms = int((time.time() - start) * 1000)
        return BrowserResult(
            provider="grok",
            status=BrowserStatus.SUCCESS,
            text=text,
            duration_ms=duration_ms,
        )
    except PlaywrightTimeout as exc:
        return BrowserResult(
            provider="grok",
            status=BrowserStatus.SELECTOR_FAILURE,
            error=str(exc),
        )
    except Exception as exc:
        return BrowserResult(
            provider="grok",
            status=BrowserStatus.UNKNOWN,
            error=str(exc),
        )
