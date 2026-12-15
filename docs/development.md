# Development Guide

## Requirements

- Python 3.11 or newer.
- For tests: dependencies in `requirements-dev-lock.txt` (or direct specifications in `requirements-dev.txt`).
- For browser automation: Chrome/Chromium and Playwright browser dependencies.
- For live API providers: provider API keys configured locally, never committed.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev-lock.txt
```

The browser runtime historically uses `browser-runtime/.venv`. The MCP adapter
now falls back to the current Python interpreter when that nested environment is
absent, but a dedicated browser environment can still be created:

```bash
python3 -m venv browser-runtime/.venv
browser-runtime/.venv/bin/pip install -r browser-runtime/requirements.txt
```

If browser binaries are required for real Playwright use:

```bash
browser-runtime/.venv/bin/playwright install chromium
```

Automated browser entry points default to headless mode. Do not use `--headed`
for routine automation; reserve it for deliberate manual inspection. Interactive
provider login/bootstrap must happen outside the automated runtime and must use
a dedicated browser profile.

## Environment

Copy `.env.example` to `.env` only for live-provider work:

```bash
cp .env.example .env
```

Fill in only the keys needed. `.env` is ignored by git.

## Run tests

```bash
pytest
```

Some tests exercise concurrency and use local processes/sockets. They do not
require provider credentials.

## Run demos

```bash
./examples/execution-graph/run_demo.sh
.venv/bin/python examples/reliability/reliability_demo.py
.venv/bin/python examples/debate-journal/debate_journal_demo.py
```

Generated demo output is ignored by git.

## Live API provider smoke test

After configuring `.env`, use `scripts/providers.py` as a library or through the
orchestration demo with `--live`. Start with a small max-token/cost ceiling and
inspect generated evidence. Do not treat catalog entries as permanently accurate:
provider model availability and pricing change.

## Browser provider setup

Real web providers require manually authenticated browser session data. That
material is deliberately excluded from this repository. The expected local
layout is under `.mw/providers/`, which is gitignored.

At a high level:

0. Browser lease bookkeeping is stored outside the repository in
   `~/.mw/registry` by default. Set `MW_REGISTRY_DIR` to another local
   directory if you want an isolated registry. Do not commit it.
1. Create a dedicated browser profile, not your personal everyday profile.
2. Authenticate providers manually in that profile.
3. Export/create the session YAML format expected by the runtime.
4. Keep sessions local and never commit them.
5. Use the web-turn CLI or MCP adapter only after validating that the browser
   runtime can launch/attach safely in background mode.

Exact operational setup is intentionally not represented as a one-command portable
feature because provider login flows and account constraints vary.

## Code conventions in this extraction

- Keep implementation close to the audited source.
- Prefer small, inspectable scripts and explicit YAML/JSON artifacts.
- Do not introduce hidden global state.
- Do not silently retry ambiguous side effects.
- Preserve human decision points in workflow documentation.
- Add or update tests when changing reliability/state behavior.

## Repository hygiene

Before committing:

```bash
pytest
python3 -m compileall -q scripts browser-runtime execution examples
```

Review `git status` carefully. Runtime output, `.env`, browser sessions,
cookies, profiles and `.mw/runs/` content must never be committed.
