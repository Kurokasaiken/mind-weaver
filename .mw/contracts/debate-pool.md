# Debate tab isolation and fail-closed browser leases

**components:** `browser-runtime/core/browser.py` (`TabPool.get_page`,
`_new_background_page`), `browser-runtime/core/runstate.py` (lease guard),
`scripts/mw-web-turn.py` (inspect/reconcile/send call sites),
`scripts/mw-pool.py`

## Invariant

A web-debate run may touch only its own browser tabs:

1. A continuation rebinds only to a tab whose host+path matches the
   `conversation_url` recorded in run state; volatile query parameters are
   ignored.
2. A new conversation always receives a fresh background tab. An existing
   host-matched tab must not be reused as if it were the new conversation.
3. Parallel runs using the same shared browser profile must not steal each
   other's tabs.
4. A pooled `send`/`inspect`/`reconcile` verb without lease environment
   variables coherent with the registered lease fails closed with
   `LEASE_MISMATCH` before touching the browser. The shared profile is never
   a silent fallback for a pooled run.

## Verification

1. `.venv/bin/python -m pytest tests/unit/test_tab_binding.py tests/unit/test_mw_pool.py`
   covers exact-URL binding, FIFO behavior, reclaim behavior and lease
   mismatch handling.
2. `_lease_guard` must be present on inspect/reconcile/send call sites in
   `scripts/mw-web-turn.py`.
3. `Target.createTarget` uses `background: True`; newly created tabs are
   matched by exact `targetId`, not by being the first unfamiliar page.
4. Live browser validation is operator-dependent and is not part of the
   credential-free test suite. No automated verification may raise a
   foreground browser window.

**status:** active, with live operation classified as experimental and
environment-dependent
