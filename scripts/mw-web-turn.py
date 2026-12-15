#!/usr/bin/env python3
"""mw-web-turn — thin CLI for persistent web-AI debate runs.

One process invocation per provider turn. The tool owns identity, journaling,
locking and typed failures; all debate semantics live in the calling skill.

Verbs:
    run-create --run <id> --providers p1,p2,...
    send       --run <id> --provider X (--prompt|--prompt-file) --meta '{...}'
               [--session <yaml>] [--timeout N] [--headless]
    inspect    --run <id> --provider X        (read-only live state)
    reconcile  --run <id> --provider X --turn_id T   (read-only transcript
               classification + safe-action from the closed decision table)
    record     --run <id> --kind K --payload '{...}'  (validated semantic
               record -> events.jsonl; transition guards enforced)
    status     --run <id>

Outcome model (spec-v3): SUCCESS | typed FAILURE | AMBIGUOUS. A `send` on a
turn_id whose last physical attempt did not succeed runs
reconcile-before-send: the prompt must be provably absent from the provider
transcript, else the call returns AMBIGUOUS/EXTRACT without resending —
the guarantee is "never knowingly duplicate", not at-most-once.

Output: single JSON line on stdout {status, response, conversation_url,
duration_ms, turn_id, attempt_id, prompt_hash, fingerprint}.
"""

import argparse
import importlib
import inspect
import json
import logging
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "browser-runtime"))

from adapters import get_adapter  # noqa: E402
import adapters.base as adapter_base  # noqa: E402
from config.loader import load_provider_hosts  # noqa: E402
from contracts.browser_result import BrowserStatus
from web_adapters.image_attach import try_attach  # noqa: E402  # noqa: E402
from core.browser import AUTH_DIR, CdpBrowser, TabPool  # noqa: E402
from core.browser_session import load_session  # noqa: E402
from core.runstate import (  # noqa: E402
    RunError,
    RunState,
    fingerprint,
    prompt_hash,
)

DEFAULT_SESSIONS = ROOT / ".mw" / "providers" / "sessions"
LEASE_DIR = ROOT / ".mw" / "browser-pool" / "leases"

logger = logging.getLogger("mw-web-turn")


def _lease_guard(run_id: str) -> None:
    """Lease continuity: a pooled run may only ever run against
    its claimed slot. When a lease exists for this run the caller MUST
    carry the matching MW_BROWSER_PROFILE / MW_CDP_PORT env on every
    verb; missing or mismatched env fails closed with LEASE_MISMATCH —
    never silently fall back to the shared profile (observed hazard:
    a pooled send without env attached to the shared :9222 browser while
    Director debates were live)."""
    lease_file = LEASE_DIR / f"{run_id}.json"
    if not lease_file.exists():
        return  # unpooled run — no constraint
    try:
        lease = json.loads(lease_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if (
        os.environ.get("MW_BROWSER_PROFILE") != lease.get("profile_path")
        or os.environ.get("MW_CDP_PORT") != str(lease.get("cdp_port"))
    ):
        raise RunError(
            "LEASE_MISMATCH",
            f"run {run_id} is pooled on slot {lease.get('slot')} "
            f"({lease.get('profile_path')}:{lease.get('cdp_port')}); "
            "env missing or mismatched — refusing to touch another profile",
        )


def _emit(result: dict, code: int = 0) -> None:
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(code)


def _same_conversation(a: str, b: str) -> bool:
    """True when two URLs resolve to the same provider conversation.

    Compares host + path only: providers may append volatile query params
    (e.g. grok's ?rid=) while the conversation id lives in the path.
    """
    pa, pb = urlsplit(a), urlsplit(b)
    return (
        pa.netloc == pb.netloc
        and pa.path.rstrip("/") == pb.path.rstrip("/")
        and pa.path.rstrip("/") != ""
    )


def _extract(mod, page, before: int, timeout: float, prompt: str) -> str:
    params = inspect.signature(mod.extract_response).parameters
    kwargs = {}
    if "before" in params:
        kwargs["before"] = before
    if "timeout" in params:
        kwargs["timeout"] = timeout
    if "prompt" in params:
        kwargs["prompt"] = prompt
    return mod.extract_response(page, **kwargs)


def _save_failure_bundle(run: RunState, provider: str, result: dict, page, console: list) -> None:
    """Persist a failure bundle the calling agent can inspect later."""
    bundle = run.path / "failures" / f"{result.get('turn_id')}-{result.get('attempt_id')}-{provider}"
    try:
        bundle.mkdir(parents=True, exist_ok=True)
        (bundle / "meta.json").write_text(
            json.dumps(
                {
                    "provider": provider,
                    "status": result["status"],
                    "error": result["error"],
                    "url": result["conversation_url"] or (page.url if page else None),
                    "turn_id": result.get("turn_id"),
                    "attempt_id": result.get("attempt_id"),
                    "fingerprint": result.get("fingerprint"),
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        if page is not None:
            try:
                page.screenshot(path=str(bundle / "screenshot.png"))
            except Exception:
                pass
            try:
                (bundle / "dom.txt").write_text(
                    page.locator("body").inner_text(timeout=3000)[:80000],
                    encoding="utf-8",
                )
            except Exception:
                pass
        if console:
            (bundle / "console.txt").write_text("\n".join(console), encoding="utf-8")
        result["failure_bundle"] = str(bundle)
    except Exception:
        logger.exception("failure bundle save failed")


def cmd_run_create(args) -> None:
    providers = [p.strip() for p in args.providers.split(",") if p.strip()]
    if not providers:
        _emit({"status": "FAILED", "error": "empty --providers"}, 1)
    hosts = load_provider_hosts()
    unknown = [p for p in providers if p not in hosts]
    if unknown:
        _emit({"status": "FAILED", "error": f"unknown providers: {unknown}"}, 1)
    try:
        run = RunState.create(args.run, providers)
        state = run.load()
        _emit({"status": "SUCCESS", "run": args.run, "state": state})
    except RunError as exc:
        _emit({"status": exc.status, "error": exc.error}, 1)


def _response_count(mod, page) -> int:
    try:
        if hasattr(mod, "_count_responses"):
            return mod._count_responses(page)
        for attr in ("RESPONSE_SELECTOR", "RESPONSE_SELECTORS"):
            sels = getattr(mod, attr, None)
            if not sels:
                continue
            sels = [sels] if isinstance(sels, str) else sels
            for s in sels:
                n = page.locator(s).count()
                if n:
                    return n
    except Exception:
        pass
    return -1


def _composer_present(mod, page) -> bool:
    sels = getattr(mod, "INPUT_SELECTORS", []) + getattr(
        mod, "FALLBACK_INPUT_SELECTORS", []
    )
    for s in sels:
        try:
            if page.locator(s).first.is_visible(timeout=800):
                return True
        except Exception:
            continue
    return False


def cmd_inspect(args) -> None:
    """Read-only live browser state — the agent's senses for recovery."""
    try:
        run = RunState.open(args.run)
        state = run.load()
    except RunError as exc:
        _emit({"status": exc.status, "error": exc.error}, 1)
    stored_url = state.get("conversation_urls", {}).get(args.provider)

    session_path = args.session or DEFAULT_SESSIONS / f"{args.provider}.yaml"
    session = load_session(session_path)
    hosts = load_provider_hosts()
    mod = importlib.import_module(f"adapters.{args.provider}")
    adapter = get_adapter(args.provider)

    out = {
        "status": "SUCCESS",
        "provider": args.provider,
        "stored_url": stored_url,
        "page_url": None,
        "on_stored_conversation": None,
        "probe": None,
        "response_count": None,
        "composer_present": None,
        "in_flight": None,
        "context_exhausted": None,
        "last_response_preview": None,
        "error": None,
    }
    try:
        _lease_guard(args.run)
        with CdpBrowser(keep_alive=True, headless=args.headless) as cdp:
            pool = TabPool(cdp, session, auth_dir=AUTH_DIR)
            page = pool.get_page(
                args.provider,
                stored_url or hosts[args.provider]["home_url"],
                bound=bool(stored_url),
                run_id=args.run,
                purpose=getattr(args, "purpose", "") or "mw-web-turn:inspect",
                retention_class=getattr(args, "retention_class", "normal"),
            )
            try:
                out["page_url"] = page.url
                if stored_url:
                    out["on_stored_conversation"] = _same_conversation(page.url, stored_url)
                probe = adapter.probe(page)
                out["probe"] = probe.status.value
                out["response_count"] = _response_count(mod, page)
                out["composer_present"] = _composer_present(mod, page)
                out["in_flight"] = adapter_base.in_flight(page)
                out["context_exhausted"] = adapter_base.context_exhausted(page)
                try:
                    if hasattr(mod, "_get_last_response_text"):
                        out["last_response_preview"] = mod._get_last_response_text(page)[:400]
                except Exception:
                    pass
            finally:
                if not stored_url:
                    # Read-only probe on a fresh background tab opened just
                    # to look at the provider home — never leave it as an
                    # orphan empty chat or a pile of unused provider-home tabs.
                    try:
                        page.close()
                    except Exception:
                        pass
    except Exception as exc:
        out["status"] = "FAILED"
        out["error"] = str(exc)
    _emit(out, 0 if out["status"] == "SUCCESS" else 1)


# ---------------------------------------------------------------------------
# Reconciliation (spec-v3 outcome model). Read-only probes classify the live
# provider transcript relative to a journaled prompt; the closed decision
# table maps a classification to exactly one safe action, else STOP.
# ---------------------------------------------------------------------------

SAFE_ACTIONS = ("SEND", "EXTRACT", "RESEED", "STOP")

_IN_FLIGHT_REPROBE_S = 8.0


def _user_texts(mod, page):
    fn = getattr(mod, "_user_texts", None)
    return fn(page) if fn else None


def _reconcile_transcript(mod, page, prompt: str) -> dict:
    """Classify the live transcript vs `prompt`. Read-only — never sends.

    Classifications:
      CONVERSATION_UNUSABLE  dead URL / provider refusal banner -> RESEED
      IN_FLIGHT              generation indicator persists -> AMBIGUOUS/STOP
      UNREADABLE             transcript cannot be enumerated -> STOP
      ABSENT                 prompt provably not in transcript -> SEND
      PRESENT                prompt proven + response complete -> EXTRACT
      PRESENT_INCOMPLETE     prompt proven, response missing/unstable -> STOP
      AMBIGUOUS              identity cannot be proven -> STOP
    """
    out = {
        "classification": None,
        "reason": None,
        "match_count": 0,
        "last_is_match": None,
        "user_count": None,
        "response_count": _response_count(mod, page),
        "response_complete": False,
    }
    exhausted = adapter_base.context_exhausted(page)
    if exhausted:
        out.update(classification="CONVERSATION_UNUSABLE", reason=exhausted)
        return out
    if adapter_base.in_flight(page):
        time.sleep(_IN_FLIGHT_REPROBE_S)  # bounded wait + single re-probe
        if adapter_base.in_flight(page):
            out["classification"] = "IN_FLIGHT"
            return out
    texts = None
    pairs = None
    tps = getattr(mod, "TRANSCRIPT_SELECTORS", None)
    if tps:
        try:
            pairs = adapter_base.transcript_pairs(page, *tps)
        except Exception:
            pairs = None
    if pairs is not None:
        texts = [p["text"] for p in pairs if p["role"] == "user"]
    else:
        texts = _user_texts(mod, page)
    if texts is None:
        out["classification"] = "UNREADABLE"
        return out
    out["user_count"] = len(texts)
    norm = adapter_base.normalize_text(prompt)
    canon = adapter_base.canonical_text(prompt)
    verdicts = [
        adapter_base.user_text_matches(t, norm, canon) for t in texts
    ]
    # canonical = presence proof too: markdown rendering strips syntax from
    # user bubbles (observed: grok drops backticks/bullets). The LAST
    # matching user message correlates to the last physical attempt.
    exact = [i for i, v in enumerate(verdicts) if v in ("exact", "canonical")]
    out["match_kind"] = (
        "exact" if "exact" in verdicts else ("canonical" if exact else None)
    )
    partial = [i for i, v in enumerate(verdicts) if v == "partial"]
    if not exact:
        if partial:
            out.update(
                classification="AMBIGUOUS",
                reason="prompt substring-matched but not equal",
                match_count=len(partial),
            )
        else:
            out["classification"] = "ABSENT"
        return out
    out["match_count"] = len(exact)
    out["last_is_match"] = exact[-1] == len(texts) - 1
    # Positional correlation: the response for THIS turn is the first
    # assistant node after the matched user node in DOM order — later turns
    # on the page must not shadow it.
    response_text = ""
    if pairs is not None:
        seen = -1
        pos = None
        for i, p in enumerate(pairs):
            if p["role"] == "user":
                seen += 1
                if seen == exact[-1]:
                    pos = i
                    break
        if pos is not None:
            for p in pairs[pos + 1 :]:
                if p["role"] == "assistant":
                    response_text = p["text"]
                    break
    elif hasattr(mod, "_get_last_response_text"):
        try:
            response_text = mod._get_last_response_text(page)
        except Exception:
            response_text = ""
    out["response_text"] = response_text
    out["response_complete"] = bool(
        response_text
    ) and not adapter_base.is_thinking_placeholder(response_text)
    out["classification"] = "PRESENT" if out["response_complete"] else "PRESENT_INCOMPLETE"
    return out


def _safe_action(classification: str, response_complete: bool) -> str:
    """Closed decision table — exactly one applies, else STOP."""
    if classification == "CONVERSATION_UNUSABLE":
        return "RESEED"
    if classification == "ABSENT":
        return "SEND"
    if classification == "PRESENT" and response_complete:
        return "EXTRACT"
    return "STOP"


def cmd_reconcile(args) -> None:
    """Classify a recorded turn against the live provider transcript.

    Read-only: consumes no attempt budget, sends nothing. The journaled
    prompt text (stored in the turn record) is matched against the
    provider's user-message list.
    """
    try:
        run = RunState.open(args.run)
        state = run.load()
    except RunError as exc:
        _emit({"status": exc.status, "error": exc.error}, 1)
    records = [
        t for t in run.turns(args.provider) if t.get("turn_id") == args.turn_id
    ]
    if not records:
        _emit(
            {"status": "FAILED", "error": f"turn {args.turn_id} not journaled"},
            1,
        )
    prompt = next(
        (r.get("prompt") for r in reversed(records) if r.get("prompt")), None
    )
    if not prompt and args.prompt:
        # Legacy records predate prompt journaling; accept the prompt only
        # when it hash-matches the recorded attempt — the caller cannot
        # substitute a different prompt for this turn.
        recorded = next(
            (r.get("prompt_hash") for r in reversed(records) if r.get("prompt_hash")),
            None,
        )
        if recorded and prompt_hash(args.prompt) == recorded:
            prompt = args.prompt
        else:
            _emit(
                {
                    "status": "META_MISMATCH",
                    "error": "--prompt does not hash-match the recorded turn",
                },
                1,
            )
    if not prompt:
        _emit(
            {
                "status": "FAILED",
                "error": "turn prompt not journaled; cannot prove presence",
            },
            1,
        )
    stored_url = state.get("conversation_urls", {}).get(args.provider) or records[
        -1
    ].get("conversation_url")
    if not stored_url:
        _emit(
            {"status": "FAILED", "error": "no conversation_url recorded"},
            1,
        )

    session_path = args.session or DEFAULT_SESSIONS / f"{args.provider}.yaml"
    session = load_session(session_path)
    mod = importlib.import_module(f"adapters.{args.provider}")
    adapter = get_adapter(args.provider)

    out = {
        "status": "SUCCESS",
        "provider": args.provider,
        "turn_id": args.turn_id,
        "stored_url": stored_url,
        "page_url": None,
        "error": None,
    }
    try:
        _lease_guard(args.run)
        with CdpBrowser(keep_alive=True, headless=args.headless) as cdp:
            pool = TabPool(cdp, session, auth_dir=AUTH_DIR)
            page = pool.get_page(
                args.provider,
                stored_url,
                bound=True,
                run_id=args.run,
                purpose=getattr(args, "purpose", "") or "mw-web-turn:reconcile",
                retention_class=getattr(args, "retention_class", "normal"),
            )
            if not _same_conversation(page.url, stored_url):
                page.goto(
                    stored_url, wait_until="domcontentloaded", timeout=30000
                )
                page.wait_for_timeout(2000)
            out["page_url"] = page.url
            if not _same_conversation(page.url, stored_url):
                out["classification"] = "CONVERSATION_UNUSABLE"
                out["reason"] = f"stored URL resolves to {page.url}"
            else:
                probe = adapter.probe(page)
                if probe.status != BrowserStatus.SUCCESS:
                    out["classification"] = "CONVERSATION_UNUSABLE"
                    out["reason"] = probe.error or probe.status.value
                else:
                    out.update(_reconcile_transcript(mod, page, prompt))
            out["safe_action"] = _safe_action(
                out.get("classification"), out.get("response_complete")
            )
    except Exception as exc:
        out["status"] = "FAILED"
        out["error"] = str(exc)
    _emit(out, 0 if out["status"] == "SUCCESS" else 1)


def cmd_record(args) -> None:
    """Append a validated semantic record to events.jsonl.

    Shape validation + transition guards run in the session layer; the
    record reaches the journal only if every precondition holds.
    """
    try:
        payload = json.loads(args.payload) if args.payload else {}
    except json.JSONDecodeError as exc:
        _emit({"status": "RECORD_SHAPE", "error": f"invalid --payload JSON: {exc}"}, 1)
    try:
        run = RunState.open(args.run)
        run.acquire_lock()
    except RunError as exc:
        _emit({"status": exc.status, "error": exc.error}, 1)
    try:
        record = run.append_record(args.kind, payload)
        if args.kind in ("converged", "decision_memo", "aborted"):
            try:
                from core.runstate import mark_run_tabs_terminal

                mark_run_tabs_terminal(
                    args.run, artifact_persisted=(args.kind == "converged")
                )
            except Exception:
                logger.exception("tab lease terminal marking failed")
        _emit({"status": "SUCCESS", "record": record})
    except RunError as exc:
        _emit({"status": exc.status, "error": exc.error}, 1)
    finally:
        run.release_lock()


def cmd_status(args) -> None:
    try:
        run = RunState.open(args.run)
    except RunError as exc:
        _emit({"status": exc.status, "error": exc.error}, 1)
    state = run.load()
    state["turn_counts"] = {
        f.stem: sum(1 for _ in f.open(encoding="utf-8"))
        for f in sorted(run.conv_dir.glob("*.jsonl"))
    }
    _emit({"status": "SUCCESS", "state": state})


def _profile_prefix(prompt):
    from profile_slice import director_profile_block
    try:
        block = director_profile_block()
    except RuntimeError:
        return prompt
    return prompt if not block else block + "\n\n" + prompt

def cmd_send(args) -> None:
    prompt = args.prompt or (
        args.prompt_file.read_text(encoding="utf-8") if args.prompt_file else ""
    )
    if not prompt.strip():
        _emit({"status": "FAILED", "error": "empty prompt"}, 1)
    try:
        meta = json.loads(args.meta) if args.meta else {}
    except json.JSONDecodeError as exc:
        _emit({"status": "META_MISMATCH", "error": f"invalid --meta JSON: {exc}"}, 1)

    result = {
        "status": "UNKNOWN",
        "provider": args.provider,
        "response": None,
        "conversation_url": None,
        "error": None,
    }
    page = None
    existing_url = None
    console_msgs = []
    start = time.time()
    try:
        run = RunState.open(args.run)
        run.acquire_lock()
    except RunError as exc:
        _emit({"status": exc.status, "error": exc.error}, 1)

    try:
        state = run.load()
        prompt = _profile_prefix(prompt)  # profile injection on all provider sends
        phash = prompt_hash(prompt)
        run.check_meta(args.provider, meta, phash)
        result.update(turn_id=meta["turn_id"], prompt_hash=phash)

        # Transition guards on dispatch (spec-v3): a run awaiting Director
        # answers or already terminal cannot accept new provider turns.
        if state["run_status"] == "waiting_for_director":
            raise RunError(
                "LOCKED",
                "run awaiting_director: unanswered director_question(s) "
                f"{state.get('open_questions')}",
            )
        if state["run_status"] in ("converged", "decision_memo", "aborted"):
            raise RunError(
                "LOCKED", f"run is terminal: {state['run_status']}"
            )

        # Stored conversation_url => continuation. Never silently start a
        # second conversation for a bound provider — EXCEPT after a recorded
        # reseed, which explicitly breaks lineage (context-exhaustion path).
        pending_reseed = args.provider in state.get("pending_reseed", [])
        existing_url = (
            None
            if pending_reseed
            else state.get("conversation_urls", {}).get(args.provider)
        )

        session_path = args.session or DEFAULT_SESSIONS / f"{args.provider}.yaml"
        session = load_session(session_path)
        hosts = load_provider_hosts()
        home_url = hosts[args.provider]["home_url"]
        mod = importlib.import_module(f"adapters.{args.provider}")
        adapter = get_adapter(args.provider)

        _lease_guard(args.run)
        with CdpBrowser(keep_alive=True, headless=args.headless) as cdp:
            pool = TabPool(cdp, session, auth_dir=AUTH_DIR)
            page = pool.get_page(
                args.provider,
                existing_url or home_url,
                bound=bool(existing_url),
                run_id=args.run,
                purpose=getattr(args, "purpose", "") or "mw-web-turn:send",
                retention_class=getattr(args, "retention_class", "normal"),
            )
            page.on(
                "console",
                lambda m: console_msgs.append(f"{m.type}: {m.text[:300]}")
                if m.type in ("error", "warning")
                else None,
            )

            probe = adapter.probe(page)
            if probe.status != BrowserStatus.SUCCESS:
                raise RunError(probe.status.value, probe.error or "probe failed")

            if existing_url:
                # Recovery navigation: align the tab to the recorded
                # conversation only when it points elsewhere. But never
                # hijack a tab that is mid-generation on a DIFFERENT
                # conversation — that is evidence of another live client
                # sharing the profile; otherwise a send can land on a foreign
                # response and silently rebind the run.
                if not _same_conversation(page.url, existing_url):
                    try:
                        busy = adapter_base.in_flight(page)
                    except Exception:
                        busy = False
                    if busy:
                        raise RunError(
                            "CONCURRENT_SESSION",
                            f"tab is mid-generation on {page.url} — "
                            "another client is using this provider; "
                            "refusing to hijack. Retry after it finishes.",
                        )
                    try:
                        page.goto(
                            existing_url,
                            wait_until="domcontentloaded",
                            timeout=args.timeout * 1000,
                        )
                        page.wait_for_timeout(2000)
                    except Exception as exc:
                        raise RunError(
                            "CONVERSATION_UNAVAILABLE",
                            f"cannot load stored conversation "
                            f"{existing_url}: {exc}",
                        )
                if not _same_conversation(page.url, existing_url):
                    raise RunError(
                        "CONVERSATION_UNAVAILABLE",
                        f"stored URL redirected to {page.url}",
                    )
                probe = adapter.probe(page)
                if probe.status != BrowserStatus.SUCCESS:
                    raise RunError(
                        probe.status.value,
                        probe.error or "probe failed on stored conversation",
                    )
            else:
                mod.navigate(page, args.timeout)

            # Reconcile-before-send (spec-v3): if this turn_id already has a
            # physical attempt that did not succeed, the prompt may already be
            # in the provider transcript. Prove it absent before resending —
            # the guarantee is "never knowingly duplicate", not at-most-once.
            # Reconcile-only paths consume no attempt budget.
            prior = [
                t
                for t in run.turns(args.provider)
                if t.get("turn_id") == meta["turn_id"] and t.get("attempt_id")
            ]
            needs_send = True
            if prior:
                rec = _reconcile_transcript(mod, page, prompt)
                action = _safe_action(
                    rec["classification"], rec["response_complete"]
                )
                result["reconcile"] = rec
                result["safe_action"] = action
                result["conversation_url"] = page.url
                if action == "EXTRACT":
                    result["via"] = "reconcile_extract"
                    # The response correlated to the matched turn position —
                    # NOT necessarily the last assistant text on the page.
                    healed = rec.get("response_text") or ""
                    if not healed:
                        try:
                            healed = _extract(mod, page, 0, 60.0, prompt)
                        except Exception:
                            healed = ""
                    if healed:
                        result["status"] = "SUCCESS"
                        result["response"] = healed
                    else:
                        result["status"] = "AMBIGUOUS"
                        result["error"] = (
                            "prompt proven present but response not extractable"
                        )
                    needs_send = False
                elif action != "SEND":
                    needs_send = False
                    result["via"] = "reconcile_stop"
                    result["status"] = (
                        "CONTEXT_EXHAUSTED"
                        if rec["classification"] == "CONVERSATION_UNUSABLE"
                        else "AMBIGUOUS"
                    )
                    result["error"] = (
                        f"reconcile={rec['classification']} -> {action}: "
                        "no unique safe resend"
                    )
            if needs_send:
                attempt_id = run.next_attempt(args.provider, meta["turn_id"])
                fprint = fingerprint(
                    args.provider, meta["turn_id"], attempt_id, meta, phash
                )
                result.update(
                    turn_id=meta["turn_id"],
                    attempt_id=attempt_id,
                    prompt_hash=phash,
                    fingerprint=fprint,
                )
                run.append_event(
                    "send_attempt",
                    {
                        "provider": args.provider,
                        "turn_id": meta["turn_id"],
                        "attempt_id": attempt_id,
                        "prompt_hash": phash,
                        "fingerprint": fprint,
                        "phase": meta.get("phase"),
                        "round": meta.get("round"),
                        "turn_kind": meta.get("kind"),
                        "provenance": meta.get("provenance"),
                    },
                )
                before = (
                    mod._count_responses(page)
                    if hasattr(mod, "_count_responses")
                    else 0
                )
                if args.image:
                    for img in args.image:
                        if not try_attach(page, str(img)):
                            raise RunError(
                                "ATTACH_FAILED",
                                f"no upload affordance found for {img}",
                            )
                        page.wait_for_timeout(1200)
                    result["image_attached"] = len(args.image)
                pre_send_url = page.url
                try:
                    mod.send_prompt(page, prompt)
                except Exception:
                    # If the URL advanced past the new-chat page, a
                    # conversation was created — the send probably landed
                    # before the exception (e.g. post-send verify timeout
                    # on a slow render). Journal it so a retry reconciles
                    # and extracts instead of resending on a fresh tab.
                    if page.url != pre_send_url:
                        result["conversation_url"] = page.url
                    raise

                # Provider-side refusal (context window / usage cap) is a
                # typed state, not a generic failure: the orchestrator may
                # RESEED.
                exhausted = adapter_base.context_exhausted(page)
                if exhausted:
                    result["conversation_url"] = page.url
                    raise RunError(
                        "CONTEXT_EXHAUSTED",
                        f"provider refusal banner: {exhausted}",
                    )

                if args.post_only:
                    # Fan-out mode: submit only — the response keeps
                    # streaming in the background tab and is harvested
                    # later by `collect`. A freshly-created conversation
                    # needs a beat to be assigned its URL before we bind
                    # it to the run.
                    if not existing_url:
                        try:
                            page.wait_for_url(
                                lambda u: u != home_url and u != pre_send_url,
                                timeout=10000,
                            )
                        except Exception:
                            pass
                        page.wait_for_timeout(1500)
                    result["conversation_url"] = page.url
                    if existing_url and not _same_conversation(
                        page.url, existing_url
                    ):
                        result["status"] = "CONVERSATION_MISMATCH"
                        result["error"] = (
                            f"prompt posted on {page.url}, expected "
                            f"{existing_url} — concurrent client on "
                            "shared profile?"
                        )
                        raise RunError(result["status"], result["error"])
                    result["status"] = "POSTED"
                    result["response_count_before"] = before
                else:
                    remaining = max(10.0, args.timeout - (time.time() - start))
                    try:
                        text = _extract(mod, page, before, remaining, prompt)
                        extract_err = None
                    except Exception as exc:
                        text, extract_err = None, exc

                    if not text:
                        # Stale-render heal: a reload only re-reads the
                        # page, it can never resubmit — safe mechanical
                        # recovery before failing. Observed behavior: a response can be present in the
                        # conversation but the tab's render was stale;
                        # reload surfaced it.
                        try:
                            page.reload(
                                wait_until="domcontentloaded",
                                timeout=min(30.0, args.timeout) * 1000,
                            )
                            page.wait_for_timeout(2000)
                            healed = _extract(mod, page, 0, 60.0, prompt)
                            if healed:
                                text, extract_err = healed, None
                        except Exception:
                            pass

                    # conversation_url is journaled even when extraction
                    # fails: the submission may have landed — losing the
                    # URL would orphan it.
                    result["conversation_url"] = page.url
                    if existing_url and not _same_conversation(
                        page.url, existing_url
                    ):
                        # The turn executed on a foreign conversation
                        # (shared-profile race). The captured response/URL
                        # are forensic data, not this turn's outcome —
                        # never bind them.
                        result["status"] = "CONVERSATION_MISMATCH"
                        result["error"] = (
                            f"turn landed on {page.url}, expected "
                            f"{existing_url} — concurrent client on "
                            "shared profile? Response discarded."
                        )
                        result["response"] = None
                        raise RunError(result["status"], result["error"])
                    if text:
                        result["status"] = "SUCCESS"
                        result["response"] = text
                    else:
                        result["status"] = "FAILED"
                        result["error"] = (
                            str(extract_err)
                            if extract_err
                            else "empty response"
                        )
    except RunError as exc:
        result["status"] = exc.status
        result["error"] = exc.error
    except Exception as exc:
        result["status"] = "FAILED"
        result["error"] = str(exc)
    finally:
        if result["status"] not in ("SUCCESS", "POSTED"):
            _save_failure_bundle(run, args.provider, result, page, console_msgs)
            if page is not None and not existing_url:
                # Orphan guard: a send that failed before its
                # conversation_url could be journaled leaves a ghost tab —
                # the retry would open yet another one. Tabs bound to a
                # stored conversation are kept: they may hold the run's
                # live transcript and are reused by the next attempt.
                try:
                    page.close()
                except Exception:
                    pass
        record = {
            "provider": args.provider,
            "turn_id": meta.get("turn_id"),
            "attempt_id": result.get("attempt_id"),
            "prompt_hash": result.get("prompt_hash") or prompt_hash(prompt),
            "response_count_before": result.get("response_count_before"),
            "fingerprint": result.get("fingerprint"),
            "status": result["status"],
            "error": result["error"],
            "conversation_url": result["conversation_url"],
            "response_len": len(result["response"]) if result["response"] else 0,
            "prompt": prompt,
            "meta": meta,
            "via": result.get("via"),
            "reconcile": result.get("reconcile"),
            "duration_ms": int((time.time() - start) * 1000),
        }
        try:
            if result.get("attempt_id") or result.get("via"):
                # Physical send attempt OR a reconcile outcome for this turn —
                # both belong in the per-provider turn journal.
                run.append_turn(args.provider, record)
            else:
                # Rejected before dispatch: event only, never a provider turn.
                run.append_event("send_rejected", record)
            run.sync()
        except Exception:
            logger.exception("journal append failed")
        try:
            tid = getattr(page, "_target_id", None) if page is not None else None
            if tid:
                from core.runstate import heartbeat_tab_lease

                heartbeat_tab_lease(
                    tid,
                    target_url=page.url,
                    conversation_url=result.get("conversation_url") or page.url,
                )
        except Exception:
            pass
        run.release_lock()

    result["duration_ms"] = int((time.time() - start) * 1000)
    _emit(result, 0 if result["status"] in ("SUCCESS", "POSTED") else 1)


def cmd_collect(args) -> None:
    """Harvest the response of a `send --post-only` turn (fan-out mode).

    Finds the provider's latest POSTED turn record (filtered by --turn_id
    when given), reattaches to its bound conversation tab, waits for the
    in-flight generation to finish, then extracts and journals the
    response as a second turn record on the same turn_id/attempt_id with
    `via: "collect"`. A POSTED record whose (turn_id, attempt_id) pair
    already has a collect resolution is skipped — collect is idempotent.
    """
    result = {
        "status": "UNKNOWN",
        "provider": args.provider,
        "response": None,
        "conversation_url": None,
        "error": None,
    }
    page = None
    console_msgs = []
    posted = None
    prompt = ""
    meta: dict = {}
    start = time.time()
    try:
        run = RunState.open(args.run)
        run.acquire_lock()
    except RunError as exc:
        _emit({"status": exc.status, "error": exc.error}, 1)

    try:
        state = run.load()
        resolved = {
            (t.get("turn_id"), t.get("attempt_id"))
            for t in run.turns(args.provider)
            if t.get("via") == "collect"
        }
        pending = [
            t
            for t in run.turns(args.provider)
            if t.get("status") == "POSTED"
            and (t.get("turn_id"), t.get("attempt_id")) not in resolved
            and (not args.turn_id or t.get("turn_id") == args.turn_id)
        ]
        if not pending:
            raise RunError(
                "FAILED",
                f"no pending POSTED turn for {args.provider}"
                + (f" (turn {args.turn_id})" if args.turn_id else ""),
            )
        posted = pending[-1]
        turn_id = posted.get("turn_id")
        attempt_id = posted.get("attempt_id")
        prompt = posted.get("prompt") or ""
        meta = posted.get("meta") or {}
        before = posted.get("response_count_before") or 0
        stored_url = posted.get("conversation_url") or state.get(
            "conversation_urls", {}
        ).get(args.provider)
        if not stored_url:
            raise RunError(
                "CONVERSATION_UNAVAILABLE",
                f"POSTED turn {turn_id} has no conversation_url",
            )
        result.update(
            turn_id=turn_id,
            attempt_id=attempt_id,
            prompt_hash=posted.get("prompt_hash"),
            fingerprint=posted.get("fingerprint"),
            conversation_url=stored_url,
        )

        session_path = args.session or DEFAULT_SESSIONS / f"{args.provider}.yaml"
        session = load_session(session_path)
        mod = importlib.import_module(f"adapters.{args.provider}")
        adapter = get_adapter(args.provider)

        _lease_guard(args.run)
        with CdpBrowser(keep_alive=True, headless=args.headless) as cdp:
            pool = TabPool(cdp, session, auth_dir=AUTH_DIR)
            page = pool.get_page(
                args.provider,
                stored_url,
                bound=True,
                run_id=args.run,
                purpose=getattr(args, "purpose", "") or "mw-web-turn:collect",
                retention_class=getattr(args, "retention_class", "normal"),
            )
            page.on(
                "console",
                lambda m: console_msgs.append(f"{m.type}: {m.text[:300]}")
                if m.type in ("error", "warning")
                else None,
            )

            probe = adapter.probe(page)
            if probe.status != BrowserStatus.SUCCESS:
                raise RunError(probe.status.value, probe.error or "probe failed")

            # Recovery navigation — identical to send: never hijack a tab
            # mid-generation on a DIFFERENT conversation.
            if not _same_conversation(page.url, stored_url):
                try:
                    busy = adapter_base.in_flight(page)
                except Exception:
                    busy = False
                if busy:
                    raise RunError(
                        "CONCURRENT_SESSION",
                        f"tab is mid-generation on {page.url} — another "
                        "client is using this provider; refusing to "
                        "hijack. Retry after it finishes.",
                    )
                try:
                    page.goto(
                        stored_url,
                        wait_until="domcontentloaded",
                        timeout=args.timeout * 1000,
                    )
                    page.wait_for_timeout(2000)
                except Exception as exc:
                    raise RunError(
                        "CONVERSATION_UNAVAILABLE",
                        f"cannot load stored conversation "
                        f"{stored_url}: {exc}",
                    )
            if not _same_conversation(page.url, stored_url):
                raise RunError(
                    "CONVERSATION_UNAVAILABLE",
                    f"stored URL redirected to {page.url}",
                )
            probe = adapter.probe(page)
            if probe.status != BrowserStatus.SUCCESS:
                raise RunError(
                    probe.status.value,
                    probe.error or "probe failed on stored conversation",
                )

            # The wait lives HERE, not at post time: generations across
            # providers streamed in parallel while the fan-out loop
            # returned immediately.
            deadline = time.time() + args.timeout
            while time.time() < deadline:
                try:
                    if not adapter_base.in_flight(page):
                        break
                except Exception:
                    break
                page.wait_for_timeout(2000)

            exhausted = adapter_base.context_exhausted(page)
            if exhausted:
                raise RunError(
                    "CONTEXT_EXHAUSTED",
                    f"provider refusal banner: {exhausted}",
                )

            remaining = max(10.0, deadline - time.time())
            try:
                text = _extract(mod, page, before, remaining, prompt)
                extract_err = None
            except Exception as exc:
                text, extract_err = None, exc

            if not text:
                # Same stale-render heal as send.
                try:
                    page.reload(
                        wait_until="domcontentloaded",
                        timeout=min(30.0, args.timeout) * 1000,
                    )
                    page.wait_for_timeout(2000)
                    healed = _extract(mod, page, 0, 60.0, prompt)
                    if healed:
                        text, extract_err = healed, None
                except Exception:
                    pass

            result["conversation_url"] = page.url
            if not _same_conversation(page.url, stored_url):
                result["status"] = "CONVERSATION_MISMATCH"
                result["error"] = (
                    f"collect landed on {page.url}, expected "
                    f"{stored_url} — response discarded."
                )
                result["response"] = None
                raise RunError(result["status"], result["error"])
            if text:
                result["status"] = "SUCCESS"
                result["response"] = text
            else:
                result["status"] = "FAILED"
                result["error"] = (
                    str(extract_err) if extract_err else "empty response"
                )
    except RunError as exc:
        result["status"] = exc.status
        result["error"] = exc.error
    except Exception as exc:
        result["status"] = "FAILED"
        result["error"] = str(exc)
    finally:
        if result["status"] != "SUCCESS":
            _save_failure_bundle(run, args.provider, result, page, console_msgs)
        record = {
            "provider": args.provider,
            "turn_id": result.get("turn_id") or args.turn_id,
            "attempt_id": result.get("attempt_id"),
            "prompt_hash": result.get("prompt_hash"),
            "fingerprint": result.get("fingerprint"),
            "status": result["status"],
            "error": result["error"],
            "conversation_url": result["conversation_url"],
            "response_len": len(result["response"]) if result["response"] else 0,
            "prompt": prompt,
            "meta": meta,
            "via": "collect",
            "duration_ms": int((time.time() - start) * 1000),
        }
        try:
            if result.get("attempt_id"):
                run.append_turn(args.provider, record)
                run.append_event(
                    "collect",
                    {
                        "provider": args.provider,
                        "turn_id": record["turn_id"],
                        "attempt_id": record["attempt_id"],
                        "status": result["status"],
                    },
                )
            else:
                run.append_event("collect_rejected", record)
            run.sync()
        except Exception:
            logger.exception("journal append failed")
        run.release_lock()

    result["duration_ms"] = int((time.time() - start) * 1000)
    _emit(result, 0 if result["status"] == "SUCCESS" else 1)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    parser = argparse.ArgumentParser(prog="mw-web-turn")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run-create")
    p.add_argument("--run", required=True)
    p.add_argument("--providers", required=True)
    p.set_defaults(fn=cmd_run_create)

    p = sub.add_parser("record")
    p.add_argument("--run", required=True)
    p.add_argument("--kind", required=True)
    p.add_argument("--payload", default="{}")
    p.set_defaults(fn=cmd_record)

    p = sub.add_parser("status")
    p.add_argument("--run", required=True)
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("inspect")
    p.add_argument("--run", required=True)
    p.add_argument("--provider", required=True)
    p.add_argument("--session", type=Path)
    p.add_argument("--purpose", default="")
    p.add_argument("--retention-class", default="normal", choices=["normal", "visual-artifact"])
    p.add_argument("--headless", dest="headless", action="store_true", default=True,
                   help="run browser headlessly (default; focus-safe)")
    p.add_argument("--headed", dest="headless", action="store_false",
                   help="run browser headed only for deliberate manual inspection")
    p.set_defaults(fn=cmd_inspect)

    p = sub.add_parser("reconcile")
    p.add_argument("--run", required=True)
    p.add_argument("--provider", required=True)
    p.add_argument("--turn_id", required=True)
    p.add_argument("--prompt")
    p.add_argument("--session", type=Path)
    p.add_argument("--purpose", default="")
    p.add_argument("--retention-class", default="normal", choices=["normal", "visual-artifact"])
    p.add_argument("--headless", dest="headless", action="store_true", default=True,
                   help="run browser headlessly (default; focus-safe)")
    p.add_argument("--headed", dest="headless", action="store_false",
                   help="run browser headed only for deliberate manual inspection")
    p.set_defaults(fn=cmd_reconcile)

    p = sub.add_parser("send")
    p.add_argument("--run", required=True)
    p.add_argument("--provider", required=True)
    p.add_argument("--prompt")
    p.add_argument("--prompt-file", type=Path)
    p.add_argument("--meta", default="{}")
    p.add_argument("--session", type=Path)
    p.add_argument("--image", type=Path, action="append",
                   help="attach image(s) to the composer before sending "
                   "(repeatable; critique transport)")
    p.add_argument("--timeout", type=int, default=180)
    p.add_argument(
        "--post-only",
        action="store_true",
        help="fan-out mode: submit the prompt and return immediately "
        "(status POSTED); the response is harvested later via `collect`",
    )
    p.add_argument("--purpose", default="")
    p.add_argument("--retention-class", default="normal", choices=["normal", "visual-artifact"])
    p.add_argument("--headless", dest="headless", action="store_true", default=True,
                   help="run browser headlessly (default; focus-safe)")
    p.add_argument("--headed", dest="headless", action="store_false",
                   help="run browser headed only for deliberate manual inspection")
    p.set_defaults(fn=cmd_send)

    p = sub.add_parser("collect")
    p.add_argument("--run", required=True)
    p.add_argument("--provider", required=True)
    p.add_argument(
        "--turn_id",
        help="restrict to a specific pending POSTED turn (default: latest)",
    )
    p.add_argument("--session", type=Path)
    p.add_argument("--timeout", type=int, default=180)
    p.add_argument("--purpose", default="")
    p.add_argument("--retention-class", default="normal", choices=["normal", "visual-artifact"])
    p.add_argument("--headless", dest="headless", action="store_true", default=True,
                   help="run browser headlessly (default; focus-safe)")
    p.add_argument("--headed", dest="headless", action="store_false",
                   help="run browser headed only for deliberate manual inspection")
    p.set_defaults(fn=cmd_collect)

    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
