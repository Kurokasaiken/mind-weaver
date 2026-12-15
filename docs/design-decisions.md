# Design Decisions

These are the principal design decisions visible in the public implementation.
They are framed as decisions and trade-offs, not as universal best practices.

## 1. Human-in-the-loop authority is a system constraint

**Decision:** The human Director retains authority over intent, priorities,
scope and acceptance; automation handles execution, state and evidence.

**Why:** The project originated as a way to direct AI coding agents without
losing decision provenance. Fully autonomous execution would optimize the wrong
objective: it would reduce human effort at the cost of making acceptance and
intent ambiguous.

**Trade-off:** The system is not a hands-off autonomous agent. Some workflows
require human review or explicit rulings.

## 2. Files before databases

**Decision:** YAML, JSONL and JSON files are the primary persistence format.

**Why:** They are portable across tools, diffable, inspectable and recoverable.
A host coding agent can read and manipulate them without a database service.

**Trade-off:** Querying and concurrent multi-user access are weaker than in a
database-backed system. The original project is single-Director and therefore
does not optimize for multi-tenant concurrency.

## 3. Journals are authoritative; checkpoints are derived

**Decision:** In persistent debates, `events.jsonl` and provider conversation
journals are authoritative; `state.json` is rebuilt.

**Why:** A checkpoint can become stale or corrupt. Append-only journals retain
causal history and make recovery auditable.

**Trade-off:** Rebuilding state requires deterministic reduction logic and
careful handling of foreign or malformed journal entries.

## 4. Retry policy depends on side-effect semantics

**Decision:** Pure operations can retry; side-effecting operations cannot retry
unless an explicit retry strategy is declared.

**Why:** Retrying an externally visible write can duplicate real-world effects.
Fail-closed behavior is safer than optimistic automation.

**Trade-off:** More operations can dead-letter and require human inspection.
That is intentional.

## 5. A completed duplicate does not overwrite the accepted result

**Decision:** Reconciliation accepts one result per logical operation and marks
later completed duplicates as late unless the Director explicitly overrides.

**Why:** Local and remote execution can race. Silent overwrite destroys
provenance and can replace reviewed output with unreviewed output.

**Trade-off:** Potentially better late results are not automatically used. The
human can still choose them explicitly.

## 6. Endpoint metadata is separate from routing policy

**Decision:** Provider/model facts live in a catalog; routing profiles express
requirements and preferences independently.

**Why:** Provider availability, cost, context size and transport support change
faster than workflow design. Keeping them separate allows routing decisions to
be data-driven and inspectable.

**Trade-off:** The catalog must be maintained. Stale catalog facts can produce
suboptimal or unavailable endpoint selections.

## 7. Browser automation must be concurrency- and identity-aware

**Decision:** Browser tabs are bound to exact conversation identity and run
ownership, not merely provider host. Pool slots use leases, heartbeats and
identity-checked reclamation.

**Why:** Reusing a tab by host can corrupt another run or expose a user's active
conversation. Killing processes by port or name alone can destroy unrelated
browser work.

**Trade-off:** Implementation is more complex and operational setup is harder.

## 8. Typed ambiguity is better than blind retry

**Decision:** Web send/reconcile paths distinguish success, typed failure and
ambiguous outcomes; ambiguous outcomes are not knowingly duplicated.

**Why:** Browser automation can click or type without proof that a prompt was
accepted. At-most-once semantics are impossible in general, but the system can
refuse to create a known duplicate risk.

**Trade-off:** Some runs stop in ambiguous states requiring inspection instead
of automatically continuing.

## 9. Script layout is preserved in the portfolio edition

**Decision:** The public edition preserves the original script-oriented layout
instead of rewriting the system as a Python package.

**Why:** The goal is technical fidelity. Rewriting module boundaries for cosmetic
reasons would risk breaking the very mechanisms being showcased and make the
repository less representative of the real system.

**Trade-off:** Some entry points use hyphenated script names and are less idiomatic
as importable Python modules. Tests use explicit import mechanisms where needed.

## 10. Credential-free demos use real control flow, not fake platform code

**Decision:** Portable demos may use deterministic local executors or dry-run
provider dispatch, but they must exercise the real planner, orchestrator,
reliability and persistence modules.

**Why:** A polished mock would be easier to run but would not demonstrate the
engineering of the actual system.

**Trade-off:** Demo output is less flashy than a live multi-model conversation.
The documentation explicitly states what each demo does and does not prove.
