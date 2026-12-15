"""Browser-runtime core utilities.

Browser-dependent symbols are loaded lazily so the persistence layer
(`core.runstate`) remains usable in credential-free and browser-free contexts.
"""

__all__ = ["AUTH_DIR", "BrowserContextPool", "CdpBrowser", "CDP_PORT"]


def __getattr__(name):
    if name in __all__:
        from . import browser

        return getattr(browser, name)
    raise AttributeError(name)
