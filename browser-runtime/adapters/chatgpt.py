"""ChatGPT web adapter for browser-runtime.

Navigates to chatgpt.com, sends a prompt, and extracts the latest assistant
response. Returns a standardized BrowserResult.
"""

import re
import time
from typing import Optional

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout

import core.selector_chain as selector_chain
import adapters.base as base
from contracts.browser_result import BrowserResult, BrowserStatus

INPUT_SELECTORS = [
    '#prompt-textarea',
    '[role="textbox"][contenteditable="true"]',
    'div[contenteditable="true"][data-id]',
    'main div[contenteditable="true"]',
    'form div[contenteditable="true"]',
    'div[placeholder*="Message"][contenteditable="true"]',
    'textarea[placeholder*="Message ChatGPT"]',
    'textarea',
]

# ChatGPT dropped data-message-author-role (2026-10): assistant turns are
# now marked by an <h4 class="sr-only"> label ("ChatGPT ha detto:"/"said:")
# and the response body lives in a [class*="entity-prose"]/[class*="prose"]
# block. User bubbles are [class*="bg-user-message"].
ASSISTANT_LABEL_JS = """
    [...document.querySelectorAll('h4.sr-only')]
        .filter(h => /^chatgpt/i.test((h.textContent || '').trim()))
"""

RESPONSE_SELECTOR = '[class*="entity-prose"], [class*="prose"]'


def _fill_input(page: Page, element, prompt: str) -> None:
    try:
        if len(prompt) <= 1000:
            element.fill(prompt, timeout=5000)
            return
    except Exception:
        pass
    # execCommand is the most reliable way to inject large text into
    # ProseMirror/Quill contenteditable editors in one shot.
    try:
        element.click(timeout=5000)
    except Exception:
        # Hidden/background tabs throttle rAF, so Playwright's stability
        # check can hang on a perfectly usable composer. Force-click skips
        # actionability checks; the evaluate below focuses anyway.
        element.click(force=True)
    element.evaluate(
        """(el, text) => {
            el.focus();
            document.execCommand('selectAll', false, null);
            document.execCommand('delete', false, null);
            document.execCommand('insertText', false, text);
            el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: text }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
        }""",
        prompt,
    )


def navigate(page: Page, timeout: int = 120) -> None:
    # Always start from a fresh ChatGPT conversation. Reusing an existing
    # /c/... or /uc/... conversation causes stale DOM and mixed context, which
    # breaks extraction. Only the bare home page https://chatgpt.com/ is a new
    # chat, so reload anything else.
    if page.url.rstrip("/") == "https://chatgpt.com":
        _dismiss_overlays(page)
        time.sleep(1)  # Let React settle before the next interaction
        return
    page.goto(
        "https://chatgpt.com/",
        wait_until="domcontentloaded",
        timeout=timeout * 1000,
    )
    time.sleep(2)  # Wait for React to render


def _dismiss_overlays(page: Page) -> None:
    """Try to dismiss any blocking overlays/modals."""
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
                if overlay.is_visible():
                    # Try to close with Escape key
                    try:
                        page.keyboard.press("Escape")
                        time.sleep(0.5)
                    except Exception:
                        pass
        except Exception:
            pass


def send_prompt(page: Page, prompt: str) -> None:
    # Try to dismiss any blocking overlays
    _dismiss_overlays(page)

    # Try multiple selector strategies
    ta = None
    for selector in INPUT_SELECTORS:
        try:
            el = page.locator(selector).first
            el.wait_for(state="visible", timeout=3000)
            ta = el
            break
        except PlaywrightTimeout:
            continue

    if ta is None:
        raise PlaywrightTimeout("Could not find ChatGPT input field with any selector")

    _fill_input(page, ta, prompt)

    # Prefer the send button when available; fallback to Enter.
    try:
        send_btn = page.locator(
            'button[data-testid="send-button"], button[aria-label*="Send" i], '
            'button[aria-label*="Invia" i], button[type="submit"]'
        ).first
        send_btn.wait_for(state="visible", timeout=2000)
        try:
            send_btn.click(timeout=5000)
        except Exception:
            send_btn.click(force=True)
    except Exception:
        ta.press("Enter")
    base.verify_user_turn(page, prompt, TRANSCRIPT_SELECTORS[0])


# (user_selector, assistant_selector) for ordered-transcript reconciliation.
TRANSCRIPT_SELECTORS = (
    '[class*="bg-user-message"]',
    '[class*="entity-prose"], [class*="prose"]',
)


def _user_texts(page: Page):
    """User-turn texts in transcript order, for reconcile evidence."""
    try:
        texts = [
            (e.inner_text() or "").strip()
            for e in page.locator('[class*="bg-user-message"]').all()
        ]
        if texts:
            return texts
    except Exception:
        pass
    try:
        # Fallback: sr-only "You said:"/"Hai detto:" labels precede each user turn.
        return [
            (e.inner_text() or "").strip()
            for e in page.locator('[class*="user-message"]').all()
            if (e.inner_text() or "").strip()
        ]
    except Exception:
        return None


def _count_responses(page: Page) -> int:
    try:
        return page.evaluate(
            f"() => ({ASSISTANT_LABEL_JS}).length"
        )
    except Exception:
        return page.locator(RESPONSE_SELECTOR).count()


def _get_last_response_text(page: Page) -> str:
    """Get the text of the last assistant response."""
    try:
        text = page.evaluate(
            f"""() => {{
                const labels = {ASSISTANT_LABEL_JS};
                if (!labels.length) return '';
                const last = labels[labels.length - 1];
                // The response body is the first prose block after the label
                // in document order (label precedes content in the turn).
                const prose = [...document.querySelectorAll(
                    '[class*="entity-prose"], [class*="prose"]'
                )];
                const after = prose.filter(
                    e => last.compareDocumentPosition(e)
                        & Node.DOCUMENT_POSITION_FOLLOWING
                );
                if (after.length && (after[0].innerText || '').trim())
                    return after[0].innerText.trim();
                // Fallback: nearest ancestor holding the label's own text.
                let el = last.parentElement;
                for (let i = 0; i < 6 && el; i++) {{
                    const t = (el.innerText || '').trim();
                    if (t.length > 60) return t;
                    el = el.parentElement;
                }}
                return '';
            }}"""
        )
        if text:
            return text
    except Exception:
        pass
    try:
        # Legacy desktop view (pre-2026 DOM, kept for older sessions).
        responses = page.locator(RESPONSE_SELECTOR).all()
        if responses:
            last = responses[-1]
            for sel in (".markdown", ".text-message", ".message-content", "[class*='content']"):
                try:
                    el = last.locator(sel).first
                    text = el.inner_text(timeout=1000).strip()
                    if text:
                        return text
                except Exception:
                    continue
            for method in ("inner_text", "text_content"):
                try:
                    text = getattr(last, method)().strip()
                    if text:
                        return text
                except Exception:
                    continue

        # Mobile / lightweight-web view uses conversation turn elements
        # (e.g. <li class="...messageTurn..."> containing a label + text).
        for turn_sel in ('li[class*="messageTurn"]', '[class*="messageTurn"]'):
            try:
                turns = page.locator(turn_sel).all()
                if turns:
                    # Pick the last assistant turn. Assistant turns start with a
                    # "ChatGPT ..." label; user turns start with "You said"/
                    # "Hai detto" etc.
                    for turn in reversed(turns):
                        text = turn.inner_text(timeout=1000).strip()
                        if not text:
                            continue
                        lines = [l.strip() for l in text.splitlines() if l.strip()]
                        if not lines:
                            continue
                        if lines[0].startswith("ChatGPT"):
                            result = "\n".join(lines[1:]).strip()
                            if result:
                                return result
            except Exception:
                continue

        return ""
    except Exception:
        return ""


def _get_conversation_text_from_main(page: Page, prompt: str) -> str:
    """Fallback: read the visible conversation from the main area.

    ChatGPT uses a shadow/hydrated DOM that does not always expose the
    assistant turn via data-message-author-role at runtime. The visible
    conversation in <main> is the next best source.
    """
    for selector in ("main", "body"):
        try:
            text = page.locator(selector).first.text_content(timeout=5000)
            if not text:
                continue
            # Find the last whole-word occurrence of the user prompt.
            pattern = re.compile(rf"\b{re.escape(prompt)}\b", re.IGNORECASE)
            last_match = None
            for m in pattern.finditer(text):
                last_match = m
            if not last_match:
                continue
            tail = text[last_match.end():].strip()
            if not tail:
                continue
            # Drop the assistant label line (e.g. "ChatGPT ha detto:") and
            # known UI labels that sit at the bottom of the chat area.
            for prefix in (
                "ChatGPT",
                "Fai una domanda",
                "Message ChatGPT",
                "Ask anything",
                "Scrivi un messaggio",
                "Write a message",
            ):
                if tail.startswith(prefix):
                    # Remove label text up to and including the colon/newline.
                    tail = re.sub(rf"^{re.escape(prefix)}[^\\n]*\\n?\\s*", "", tail, flags=re.IGNORECASE)
            return tail.strip()
        except Exception:
            continue
    return ""


def extract_response(page: Page, before: int, timeout: int, prompt: str) -> str:
    deadline = time.time() + timeout

    # `before` is the assistant-message count captured BEFORE send_prompt.
    # A fast reply can complete before any post-send snapshot, so waiting for
    # a post-send count/text delta races and hangs: wait for count > before.
    while time.time() < deadline:
        if _count_responses(page) > before:
            break
        time.sleep(0.5)

    # Wait for response to stabilize
    last_text = ""
    stable_count = 0
    while time.time() < deadline:
        try:
            text = _get_last_response_text(page)
        except Exception:
            text = ""
        if base.is_thinking_placeholder(text):
            time.sleep(base.POLL_SECONDS)
            continue
        # Consider it stable only after several consecutive identical reads
        if text == last_text:
            stable_count += 1
            if stable_count >= base.STABLE_READS:
                return text
        else:
            stable_count = 0
        last_text = text
        time.sleep(base.POLL_SECONDS)

    if last_text and len(last_text) > 0:
        return last_text

    # Fallback for hydrated/shadow DOM where data-message-author-role is not
    # available in the live DOM at the moment of extraction.
    fallback = _get_conversation_text_from_main(page, prompt)
    if fallback:
        return fallback
    raise PlaywrightTimeout("ChatGPT response did not stabilize")


def run(page: Page, prompt: str, timeout: int = 120) -> BrowserResult:
    start = time.time()
    try:
        navigate(page, timeout)
        before = _count_responses(page)
        send_prompt(page, prompt)
        elapsed = time.time() - start
        remaining = max(5.0, timeout - elapsed)
        text = extract_response(page, before, remaining, prompt)
        duration_ms = int((time.time() - start) * 1000)
        return BrowserResult(
            provider="chatgpt",
            status=BrowserStatus.SUCCESS,
            text=text,
            duration_ms=duration_ms,
        )
    except PlaywrightTimeout as exc:
        return BrowserResult(
            provider="chatgpt",
            status=BrowserStatus.SELECTOR_FAILURE,
            error=str(exc),
        )
    except Exception as exc:
        return BrowserResult(
            provider="chatgpt",
            status=BrowserStatus.UNKNOWN,
            error=str(exc),
        )


class ChatGPTAdapter:
    provider = "chatgpt"

    def _login_or_challenge(self, page: Page) -> Optional[BrowserResult]:
        for sel in [
            'h1:has-text("Log in")',
            'h1:has-text("Sign in")',
            'button:has-text("Log in")',
            'button:has-text("Sign in")',
            'input[type="password"]',
            '[data-testid="login-button"]',
        ]:
            try:
                page.locator(sel).first.wait_for(state="visible", timeout=1200)
                return BrowserResult(
                    provider="chatgpt",
                    status=BrowserStatus.LOGIN_REQUIRED,
                    error="ChatGPT login or challenge page detected",
                )
            except Exception:
                continue
        if "chatgpt.com" not in page.url:
            return BrowserResult(
                provider="chatgpt",
                status=BrowserStatus.LOGIN_REQUIRED,
                error=f"Unexpected ChatGPT URL: {page.url}",
            )
        return None

    def probe(self, page: Page) -> BrowserResult:
        found = self._login_or_challenge(page)
        if found:
            return found
        return BrowserResult(provider="chatgpt", status=BrowserStatus.SUCCESS, text="ok")

    def dispatch(self, page: Page, prompt: str, timeout: int = 120) -> BrowserResult:
        return run(page, prompt, timeout)

    def detect_challenge(self, page: Page) -> Optional[str]:
        found = self._login_or_challenge(page)
        if found:
            return found.status.value
        return None
