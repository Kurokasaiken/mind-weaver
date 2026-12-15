# Security and Privacy Notes

This public edition was extracted selectively from a private working repository.
The extraction boundary is deliberate: operational convenience never justifies
publishing credentials, private sessions or unrelated personal material.

## Excluded sensitive classes

The public repository must not contain:

- `.env` files or real API keys;
- browser cookies, storage state, session YAML files or browser profiles;
- provider authentication state;
- private operational run logs, rulings, manual-dispatch queues and ledgers;
- local absolute paths tied to the original machine;
- employer/customer data;
- unrelated private projects or research;
- ingested private conversations or screenshots.

`.gitignore` is configured to exclude the runtime locations where such files
would normally appear.

## Secret handling in code

`run_logger.py` and `mw-web-mcp-server.py` include redaction helpers for common
secret shapes. Redaction is defense in depth, not permission to log secrets.
Configuration examples use empty placeholders only.

## Browser session risk

Browser-backed providers use real account sessions when operated live. Session
material is high-value data and remains local under ignored `.mw/providers/`
paths. The public repository contains no such files.

Browser lease bookkeeping under `~/.mw/registry` (or `MW_REGISTRY_DIR`)
can contain provider conversation URLs and browser target metadata. It is
runtime state, must remain local and must not be copied into the repository.

The runtime is designed around a dedicated browser profile rather than the
user's everyday browser profile. Automated entry points default to headless
mode, create new tabs in the background and should not steal focus. The runtime
also refuses to kill unrecognized processes occupying a CDP port instead of
treating them as stale browser instances.

## MCP adapter validation

The MCP adapter validates run ids, provider names, metadata, file names and
context paths before invoking the engine. It blocks access to authentication and
environment files and redacts secret-shaped output. These controls reduce risk
but do not make arbitrary browser automation safe; careful operational review is
still required.

## Publication checklist

Before publication:

1. Review every tracked file.
2. Run secret scanning over the working tree.
3. Search for personal paths and account identifiers.
4. Verify there is no runtime state under `.mw/runs/`, `.mw/tmp/`,
   `.mw/providers/`, `.mw/manual-dispatch/` or local deliberation-input files.
5. Verify `.env` is untracked and absent.
6. Review git history; because this edition starts with a clean initial commit,
   private history must not be imported.
7. Run tests and demos from a clean environment.
8. Choose a license explicitly before public release.
