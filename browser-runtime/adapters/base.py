"""Web provider adapter contract for browser-runtime."""

import re
import time
from typing import Callable, Optional, Protocol, runtime_checkable

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout
from contracts.browser_result import BrowserResult, BrowserStatus

# Number of consecutive identical reads before a streamed response counts as
# finished. At POLL_SECONDS interval this is a ~4s stability window.
STABLE_READS = 4
POLL_SECONDS = 1.0

# Placeholder text shown while the model is still working. A stable placeholder
# is not a completed response.
THINKING_MARKERS = (
    "sta pensando",
    "thinking",
    "sto scrivendo",
    "reasoning",
    "cerco",
    "searching",
    "...",
    "…",
)


# Elements that indicate a response is still being generated. Used as a
# conservative in-flight signal (delay judgment, never a hard failure).
IN_FLIGHT_SELECTORS = (
    'button[aria-label*="Stop" i]',
    'button[aria-label*="Interrompi" i]',
    'button[aria-label*="Annulla" i]',
    '[data-testid*="stop" i]',
    '.stop-generating',
    '[aria-busy="true"]',
)

# Banner phrases that mean the provider refuses further messages in THIS
# conversation (context window, usage cap). Observed live on ChatGPT:
# "Continua in una nuova chat" + "Prova Plus gratuitamente".
CONTEXT_EXHAUSTED_PATTERNS = (
    "continua in una nuova chat",
    "continue in a new chat",
    "message limit",
    "limite di messaggi",
    "limite di contesto",
    "context limit",
    "raggiunto il limite",
    "out of messages",
    "usage limit",
    "rate limit",
)


def in_flight(page) -> bool:
    """True when a generation/stop indicator is visible on the page."""
    for sel in IN_FLIGHT_SELECTORS:
        try:
            if page.locator(sel).first.is_visible(timeout=800):
                return True
        except Exception:
            continue
    return False


# Transcript/composer elements hold echoed prompt text — a prompt that
# mentions "context limit" must not trip the refusal probe (a debate
# prompt can otherwise match its own echoed text).
_NON_BANNER_NODES = (
    ".message-bubble, [data-message-author-role], [class*='user-message'], "
    "[class*='entity-prose'], [class*='prose'], [data-testid='assistant-message'], "
    "[data-testid='user-message'], .ds-message, "
    "user-query, message-content, .font-claude-response, "
    ".font-user-message, textarea, [contenteditable='true'], "
    # Conversation-list sidebars echo prompt text as titles (observed:
    # deepseek .ds-virtual-list, grok history rail).
    "nav, aside, [class*='sidebar' i], [class*='virtual-list' i], "
    "[class*='chat-list' i], [class*='history' i]"
)


def context_exhausted(page) -> Optional[str]:
    """Return the matched refusal pattern, or None. Read-only probe.

    Scans body text with transcript and composer nodes removed — refusal
    banners live outside the conversation flow.
    """
    try:
        body = page.evaluate(
            """(sel) => {
                const clone = document.body.cloneNode(true);
                clone.querySelectorAll(sel).forEach(e => e.remove());
                return clone.innerText || '';
            }""",
            _NON_BANNER_NODES,
        )[:20000]
    except Exception:
        return None
    lowered = body.lower()
    for pat in CONTEXT_EXHAUSTED_PATTERNS:
        if pat in lowered:
            return pat
    return None


def normalize_text(text: str) -> str:
    """Whitespace-collapsed text for transcript/prompt comparison."""
    return re.sub(r"\s+", " ", (text or "").strip())


# Providers prefix the echoed user turn with a UI label (observed live:
# Gemini renders user-query as "Hai detto <prompt>").
USER_PREFIXES = ("hai detto", "you said")


def canonical_text(text: str) -> str:
    """Alphanumeric-only canonical form. Providers render markdown in user
    bubbles (backticks, bullets, nbsp vanish) — exact normalized equality
    cannot bridge rendering, canonical equality can."""
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def user_text_matches(observed: str, prompt_norm: str, prompt_canonical: str = "") -> str:
    """'exact' | 'canonical' | 'partial' | 'none' — reconciliation strength."""
    t = normalize_text(observed)
    lowered = t.lower()
    for prefix in USER_PREFIXES:
        if lowered.startswith(prefix):
            t = normalize_text(t[len(prefix):])
            break
    if not prompt_norm:
        return "none"
    if t == prompt_norm:
        return "exact"
    if prompt_canonical and canonical_text(t) == prompt_canonical:
        return "canonical"
    if prompt_norm in t or t in prompt_norm:
        return "partial"
    return "none"


def transcript_pairs(page, user_sel: str, asst_sel: str):
    """Interleaved transcript as [{role, text}] in DOM order.

    Reconcile needs positional correlation: the response belonging to a
    turn is the first assistant node AFTER the matched user node — not the
    last assistant node on the page (later turns may exist).
    """
    return page.evaluate(
        """([us, as]) => {
            const mk = (els, role) => Array.from(els).map(e => ({role, e}));
            const all = mk(document.querySelectorAll(us), 'user')
                .concat(mk(document.querySelectorAll(as), 'assistant'));
            all.sort((a, b) =>
                (a.e.compareDocumentPosition(b.e)
                    & Node.DOCUMENT_POSITION_PRECEDING) ? 1 : -1
            );
            return all.map(x => ({
                role: x.role,
                text: (x.e.innerText || '').trim(),
            }));
        }""",
        [user_sel, asst_sel],
    )


def verify_user_turn(page, prompt: str, user_sel: str, timeout: float = 10.0) -> None:
    """Raise PlaywrightTimeout unless the prompt appears as a user turn.

    A click on a disabled send button (empty composer, decoy editable that
    swallowed the insert) is a silent no-op — without this probe the run
    reports a dispatched turn while the tab holds an unanswered or empty
    chat and leave ghost tabs with no question. Head/tail canonical
    fragments: providers may collapse the middle of very long prompts, and
    prefix the bubble with a UI label ("Hai detto"/"You said").
    """
    canon = canonical_text(prompt)
    head, tail = canon[:300], canon[-300:]
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            for e in page.locator(user_sel).all():
                t = canonical_text(e.inner_text() or "")
                if (head and head in t) or (tail and tail in t):
                    return
        except Exception:
            pass
        time.sleep(0.5)
    raise PlaywrightTimeout(
        f"prompt did not appear as a user turn ({user_sel}) — send did not land"
    )


def is_thinking_placeholder(text: str) -> bool:
    """True when the captured text is a progress placeholder, not a response.

    A short-but-real reply ("READY", "yes") must not wait forever: only empty
    text and explicit markers count as placeholders; the stability window in
    the caller still guards against premature capture mid-stream.
    """
    cleaned = text.strip().lower()
    if not cleaned:
        return True
    return cleaned in THINKING_MARKERS or re.fullmatch(r"[.\s…]*", cleaned) is not None


@runtime_checkable
class WebProviderAdapter(Protocol):
    """Every web provider must implement probe, dispatch and detect_challenge."""

    provider: str

    def probe(self, page: Page) -> BrowserResult: ...
    def dispatch(self, page: Page, prompt: str, timeout: int = 120) -> BrowserResult: ...
    def detect_challenge(self, page: Page) -> Optional[str]: ...


class FunctionWebAdapter:
    """Wrap an existing `run(page, prompt, timeout)` function into the protocol."""

    provider: str

    def __init__(self, provider: str, run_fn: Callable[..., BrowserResult]):
        self.provider = provider
        self._run = run_fn

    def _login_or_challenge(self, page: Page) -> Optional[BrowserResult]:
        for sel in [
            'input[type="password"]',
            'input[autocomplete="current-password"]',
            'button:has-text("Sign in")',
            'button:has-text("Log in")',
            'button:has-text("Accedi")',
            'form#login',
        ]:
            try:
                page.locator(sel).first.wait_for(state="visible", timeout=1200)
                return BrowserResult(
                    provider=self.provider,
                    status=BrowserStatus.LOGIN_REQUIRED,
                    error="login or challenge page detected",
                )
            except Exception:
                continue
        return None

    def probe(self, page: Page) -> BrowserResult:
        found = self._login_or_challenge(page)
        if found:
            return found
        return BrowserResult(provider=self.provider, status=BrowserStatus.SUCCESS, text="ok")

    def dispatch(self, page: Page, prompt: str, timeout: int = 120) -> BrowserResult:
        return self._run(page, prompt, timeout)

    def detect_challenge(self, page: Page) -> Optional[str]:
        found = self._login_or_challenge(page)
        if found:
            return "LOGIN_REQUIRED"
        return None
