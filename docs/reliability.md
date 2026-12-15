# Reliability Model

Mind Weaver treats provider execution as unreliable distributed work. The core
assumption is that a call can fail before, during or after producing an effect,
and that the system must preserve enough evidence to avoid unsafe duplication.

## Operation states

`operation_runner.py` defines the principal states:

- `pending`
- `running`
- `completed`
- `failed`
- `timeout`
- `dead_letter`

The demo focuses on completed, failed and dead-letter behavior. Timeouts are
represented in the same state machine.

## Retry policy

A retry decision is not based only on error type. It also depends on whether the
operation is side-effecting:

- pure operations may retry within policy;
- side-effecting operations may retry only when an explicit
  `side_effect_retry_strategy` is declared;
- otherwise terminal failure becomes `dead_letter`.

This is fail-closed by design. A missing strategy is not interpreted as safe.

## Idempotency and attempt identity

Attempts receive deterministic keys derived from operation id and payload. The
orchestrator additionally derives idempotency keys from project id, operation id
and intent. These keys make duplicate inspection possible and give every attempt
stable evidence identity.

They do not magically make an external provider idempotent. They make local
deduplication, audit and reconciliation possible.

## Reconciliation

A logical operation can produce multiple physical completions when local and
remote work race, or when a retry was incorrectly believed to have failed. The
reconciliation policy is:

1. The first completed attempt is accepted.
2. Later completed attempts are marked late.
3. Late results do not overwrite the accepted result by default.
4. A Director can explicitly override by attempt id.
5. Failed/timeout attempts remain rejected evidence.

This preserves provenance and prevents silent result replacement.

## Fan-in and quorum

`fan_in.py` reduces operation results into:

- completed operations;
- dead letters;
- pending operations;
- late results;
- connected components of the dependency DAG.

Quorum is evaluated per connected component. A component does not meet quorum
when any of its operations is missing. This allows partial workflows to be
understood without hiding incomplete dependency chains.

## Quota cooldowns

`quota_state.py` classifies provider failures into cooldown categories such as
per-minute, hourly, daily or weekly quota exhaustion. A provider/model in
cooldown is skipped without another probe call. Successful calls clear stale
cooldown entries.

This reduces pointless retries against exhausted accounts while avoiding the
opposite failure: a generic network error must not park a provider for a week.

## Web-turn ambiguity

Browser-backed providers introduce a harder problem: a send action may or may
not have reached the remote UI. The web-turn layer therefore distinguishes:

- success;
- typed failure;
- ambiguous outcome.

After a non-success physical attempt, reconcile-before-send inspects the
provider transcript. If the prompt is already present, the engine does not send
it again. This is explicitly a "never knowingly duplicate" guarantee, not a
claim of perfect at-most-once execution.

## Debate-state recovery

Persistent debate state uses journals as the source of truth. `state.json` is
rebuilt when missing or stale. Transition guards enforce correlation and
terminal preconditions. The demo proves checkpoint recovery without browser
dependencies.

## Evidence and redaction

Run evidence is intended to be inspectable after the fact:

- `manifest.json` records run identity and cost ceilings;
- `log.jsonl` records events;
- `usage.jsonl` records token/provider usage where available;
- `provider_events.jsonl` records provider dispatch outcomes;
- `result.json` records terminal operation states;
- debate runs use `events.jsonl` and provider conversation journals.

Logging includes secret-redaction helpers. Redaction reduces accidental leakage
but does not replace a security review: secrets must never be written to logs in
the first place.

## Known limits

- The system cannot guarantee exactly-once effects across third-party services.
- Provider UIs can change and break browser adapters.
- Retry and cooldown decisions are only as accurate as error classification.
- Local evidence integrity is strong for audit, but this is not a tamper-proof
  compliance ledger.
