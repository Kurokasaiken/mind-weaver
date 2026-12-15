---
title: Web Debate Runtime
type: reference
updated: 2026-12-15
---

# Web Debate Runtime Notes

Persistent multi-turn provider conversations for the `mw-web-debate`
protocol. This is separate from one-shot prompt broadcast: a debate run owns
conversation identity, journals, recovery state and artifact revisions.

The browser-backed system is real implementation code, but it is inherently
environment-dependent. Provider web interfaces change, account state matters,
and the public test suite does not perform live provider automation. Treat
the provider-specific notes below as historical development observations and
debugging guidance, not as current compatibility guarantees.

## Layout

- `scripts/mw-web-turn.py` — CLI verbs: `run-create`, `send`, `collect`,
  `reconcile`, `record`, `status`, `inspect`.
- `scripts/mw-web-mcp-server.py` — typed MCP adapter over the CLI runtime.
- `browser-runtime/core/runstate.py` — run state layer: lock identity,
  authoritative `events.jsonl` and `conversations/<provider>.jsonl` journals,
  derived atomic `state.json`, semantic record guards.
- `.mw/runs/<run>/` — per-run runtime data (always gitignored): journals,
  checkpoint, failure bundles, artifact revisions, grounding ledger,
  decision memo and report.

## Identity and safety

- `turn_id` is logical and stable across reconciliation; `attempt_id` is
  physical; `prompt_hash` is the normalized prompt hash; fingerprints are
  audit evidence.
- `MAX_ATTEMPTS_PER_TURN=5` and `MAX_ROUNDS=10` are tool-owned safety
  ceilings. Debate budgets are orchestrator conventions.
- Reconcile-before-send is mandatory when prior physical attempts exist.
  The closed action set is `SEND`, `EXTRACT`, `RESEED`, `STOP`.
- Reconcile-only paths consume no attempt budget.
- Transcript correlation is positional: the response is the first assistant
  node after the matched user node, not merely the latest assistant text.

## Provider selector quirks observed during development

These selectors and quirks are intentionally concentrated in adapters and
runtime code rather than hard-coded in the orchestrator.

| Provider | User message evidence | Assistant message evidence | Historical gotcha |
|---|---|---|---|
| ChatGPT | `[data-message-author-role="user"]` | `[data-message-author-role="assistant"]` | refusal banners can be ambiguous; long responses once produced user/assistant extraction confusion |
| DeepSeek | `.ds-message` without assistant child | `.ds-assistant-message-main-content` | virtualized DOM means only visible messages may exist |
| Gemini | `user-query` | `message-content .markdown` | multiline typing can submit early because Enter sends in the composer |
| Grok | user bubble classes/structure | assistant bubble classes/structure | markdown-like user bubbles make exact prompt echo matching unreliable |
| Claude | `[data-testid="user-message"]`, `.font-user-message` | `.font-claude-response` | authentication/session expiry must be handled by the operator |

Do not treat this table as stable provider documentation. Inspect the live
DOM and update adapters when providers change their interfaces.

## Concurrency model

Default model: one persistent browser profile, one tab per
`(run × provider)` conversation.

- `TabPool.get_page(provider, url, bound=...)` reuses a continuation tab only
  when host+path match the recorded conversation URL. Volatile query strings
  are ignored.
- A new conversation (`bound=False`) receives a fresh background tab rather
  than reusing an unrelated host-matched tab.
- New tabs are bound by exact CDP target id. This avoids stealing a tab
  created by another concurrent client.
- `CONCURRENT_SESSION` and `CONVERSATION_MISMATCH` remain violation
  detectors.
- A run lock serializes verbs inside one run. Multi-provider parallelism is
  therefore implemented as sequential `send --post-only` fan-out followed by
  per-provider `collect`, not concurrent blocking sends on the same run.
- Provider-side rate limits remain a residual risk because parallel runs may
  share the same account.

The optional pool (`scripts/mw-pool.py`) can allocate isolated persistent
browser profiles. A pooled verb must carry coherent lease environment
variables; `LEASE_MISMATCH` is fail-closed and must not fall back to the
shared profile. See `.mw/contracts/debate-pool.md`.

## MCP adapter

`scripts/mw-web-mcp-server.py` is a typed adapter over this runtime, not a
reimplementation. It validates inputs, constrains file access, redacts common
secret shapes, invokes the existing engine without a shell and returns
structured results. Identity, reconcile-before-send, post-only fan-out and
no-automatic-retry guarantees remain runtime guarantees.

## Tool guarantees versus orchestrator conventions

Tool guarantees: identity, ceilings, reconciliation criteria, guards,
terminal statuses and failure bundles.

Orchestrator conventions: faithful quoting, genuine objections, honest
acceptance and meaningful mediation. `converged` is journal bookkeeping, not
semantic proof of correctness. Audit through `report.md` and the underlying
journals.

## Failure modes worth remembering

- A stale render can make a response invisible even when generation
  completed. Reload/read-only extraction is safe and does not resubmit.
- Extraction timeout is not proof that generation did not happen; reconcile
  before sending again.
- Context-exhaustion probes must exclude composer/transcript/sidebar text so
  a prompt discussing context limits does not trigger itself.
- Some providers can flake while waiting for DOM stabilization even when a
  response is present. Reconciliation may classify the safe action as
  `EXTRACT`.
- Multiline prompt insertion is provider-specific. In Gemini-like composers,
  literal Enter events can submit the message; safe insertion avoids key
  events or uses the correct newline modifier.
- Any operation that opens a fresh unbound tab must close it if it does not
  produce a useful conversation binding. Orphan tabs make later tab matching
  ambiguous.
- Shared post-send verification should prove that a canonical head/tail of
  the prompt appears in the user turn. A no-op send must become a typed
  failure rather than a silent empty tab.
- If prompt submission fails after the provider has already advanced to a
  conversation URL, that URL must still be journaled so recovery reconciles
  in the same conversation instead of creating another one.
