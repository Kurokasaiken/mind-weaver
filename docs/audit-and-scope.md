# Repository Audit and Public-Edition Scope

This document records the audit of the private Mind Weaver repository and the
scope selected for this public portfolio edition. It is intentionally explicit
about evidence boundaries: no capability is presented as production-ready merely
because the code exists.

## What Mind Weaver actually is

Mind Weaver is not a chatbot and not a replacement for a coding agent. It is a
human-in-the-loop orchestration enclosure around existing AI providers and host
agents. The human Director retains authority over intent, scope, priorities and
acceptance; software implements coordination, persistence, verification and
auditable execution.

The audited repository contains four especially strong engineering lines:

1. **Execution planning and orchestration** — implementation plans are compiled
   into validated execution graphs, endpoints are resolved through a catalogued
   routing policy, jobs carry execution contracts, and operations execute in
   dependency waves through Prefect.
2. **Reliability semantics** — operation attempts, retry policy, idempotency
   keys, side-effect retry restrictions, dead-letter states, late-result
   reconciliation, fan-in quorum and persistent run journals are implemented as
   code, not only described in prose.
3. **Multi-provider integration** — API providers and browser-session providers
   share a provider abstraction; routing metadata distinguishes transport,
   source, capability, privacy suitability, quota cooldown and cost/latency
   preferences. Private CLI-provider adapters from the original installation
   are excluded from this edition.
4. **Persistent web deliberation** — browser-backed providers can participate in
   durable multi-round debates. Journal files are authoritative; `state.json` is
   a rebuildable checkpoint. Turn ids, attempt ids, prompt hashes, semantic
   records, director questions/answers, objections, dispositions, acceptance and
   convergence preconditions are validated mechanically.

## Verified baseline in the original repository

Before extraction, the relevant original unit-test subset was executed with the
project virtual environment:

```text
67 passed in 14.67s
```

The subset covered execution validation, execution graph compilation, retry and
reconciliation, fan-in reduction, run logging, internal-data boundary policy gates, quota
cooldowns, browser pool concurrency and tab binding.

A dry-run orchestration of an authentication example had also been executed
successfully in the original audit environment, with job package, provider
events, parallelism report and result JSON written to disk. That result
demonstrated the orchestration path without making paid provider calls; it did
not prove live provider correctness. The public demo was later extended to five
tasks and parallel waves.


## Portfolio hardening applied during extraction

The public edition intentionally remains close to the audited implementation,
but several portability/correctness fixes were applied and covered by tests:

- browser runtime root paths now derive from the repository or `MW_ROOT`
  instead of a private absolute path;
- provider `.env` loading no longer reads a machine-specific parent-directory
  fallback;
- endpoint transport is propagated into orchestration bindings, so an API
  endpoint on a web-capable provider is not incorrectly classified as a
  browser-session agent; missing transport metadata remains conservative;
- non-active catalog endpoints are not selected as automatic routing targets;
- Prefect is pinned to a compatible version and the execution demo isolates
  `PREFECT_HOME` inside demo output, avoiding user-level database conflicts;
- the provider dispatch surface was reduced to documented API/web providers;
  private CLI-provider adapters and machine-specific quota assumptions were
  removed or made configurable;
- prompt enhancers and web-debate operational instructions were curated for
  the public scope;
- UTC timestamp formatting in run evidence was corrected;
- browser automation is focus-safe by default and CDP port cleanup refuses to
  kill unrecognized foreign processes;
- browser lease bookkeeping can be isolated through `MW_REGISTRY_DIR` instead
  of requiring a specific machine layout;
- process command scans used for browser identity checks request wide `ps`
  output so long Linux command lines are not truncated before matching;
- job-package schema validation was aligned with the orchestrator's actual
  artifact shape, and unresolved endpoint bindings now fail closed;
- fan-in reduction classifies operations without attempts as pending instead
  of omitting them;
- execution-plan compilation rejects duplicate task ids and unknown dependency
  references.

## Public-edition architecture decision

The public edition preserves the original script-oriented layout rather than
cosmetically rewriting it into a package. This keeps the implementation close to
the evidence and avoids replacing working mechanisms with superficial wrappers.
The boundary is:

- `execution/` — schemas and validation for execution graphs and task packages.
- `scripts/` — planning, routing, orchestration, reliability, provider access,
  deliberation, browser/MCP integration and concurrency management.
- `browser-runtime/` — browser provider adapters and persistent run-state layer.
- `.mw/catalog/` and `.mw/routing/` — non-secret sample endpoint catalog and
  routing profiles. Runtime state under `.mw/runs/`, `.mw/tmp/`,
  `.mw/providers/` and `.mw/browser-pool/` is excluded and ignored.
- `examples/` — reproducible demonstrations.
- `tests/` — selected tests that exercise public-edition components.

## Included

### Implemented and tested in this edition

- Implementation-plan compilation into dependency waves.
- Execution graph schema validation.
- Endpoint resolution from catalog facts and routing profiles.
- Dry-run dependency-wave orchestration with execution contracts.
- Retry, idempotency, dead-letter and late-result reconciliation primitives.
- Fan-in reduction and component quorum logic.
- Run manifest/event/usage logging with secret redaction.
- Internal-data boundary fail-closed operation gate.
- Quota cooldown classification and skip logic.
- Browser pool lease/queue/reclaim logic.
- Run-scoped browser tab binding rules.
- Persistent debate state journal rebuild and semantic transition guards.
- MCP adapter validation and structured error surface.

### Implemented but operational or environment-dependent

- Live API provider dispatch for OpenAI-compatible endpoints and Anthropic.
- Browser-session provider dispatch for ChatGPT, Claude, Gemini, Grok and DeepSeek.
- Persistent multi-round web debates using real browser sessions.
- MCP server integration with an MCP host.
- Iterative deliberation workflow with independent proposals, critiques,
  convergence machinery and intent-preservation ledgers.

These paths are real implementations, but they require credentials, browser
profiles, provider accounts, a compatible MCP host or interactive human review.
They are not represented as one-command portable demos.

### Experimental or research-grade

- Iterative deliberation intent-preservation machinery and evidence-ledger arms.
  Operator desiderata, slot configuration, rulings and manual-dispatch queues are
  local inputs/state and are excluded or gitignored.
- Some provider-specific browser selectors and challenge detection logic.
- Advanced debate semantics that depend on an orchestrating host agent.

## Excluded from the public edition

The following were present in the private repository but are deliberately not
part of this repository:

- Credentials, browser cookies, provider sessions, authentication state and
  browser profiles.
- Operational logs, quota ledgers, run directories, maintenance state and
  machine-specific process data.
- Private governance ledgers, request queues, handoff logs and internal plans.
- Unrelated private projects, work-specific material, trading/crypto research,
  screenshots and ingested chat exports.
- Local absolute paths and environment assumptions that cannot be generalized.
- Duplicate/legacy orchestration prototypes whose functionality is superseded or
  whose real dispatch was incomplete, including the older incompatible
  `execution-to-job` contract-compiler shape superseded by the orchestrator
  job-package builder.

## Known limitations before publication

- The repository has no license yet. Until one is chosen, it should be treated
  as all-rights-reserved preview material.
- Browser automation is inherently sensitive to provider UI changes.
- Live provider behavior depends on account quotas, model availability and
  external service reliability.
- The public edition is a portfolio-quality extraction, not a managed product
  release and not a claim of production deployment.
