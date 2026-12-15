"""CDP browser lifecycle and per-provider context pool for browser-runtime.

The runtime attaches to or launches a Chromium process for a CDP endpoint,
then isolates provider work through browser contexts and run-scoped tab binding.
"""

import json
import logging
import os
import platform
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

logger = logging.getLogger("mw.browser")

from playwright.sync_api import Browser, BrowserContext, Playwright, sync_playwright

from config.loader import load_provider_hosts
from core.browser_session import build_storage_state

CDP_PORT = int(os.environ.get("MW_CDP_PORT", "9222"))
ROOT = Path(os.environ.get("MW_ROOT") or Path(__file__).resolve().parents[2])
AUTH_DIR = ROOT / ".mw" / "providers" / "auth"
CHROME_PROFILE_DIR = Path(
    os.environ.get("MW_BROWSER_PROFILE")
    or (ROOT / ".mw" / "providers" / "profiles" / "shared")
)
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def _chrome_path() -> str:
    """Return a usable Chrome/Chromium binary path.

    Prefer a browser with a bundle ID different from the user's personal
    Google Chrome on macOS (Canary / Chromium) so the Mind Weaver browser
    runtime does not steal or leak that profile.
    """
    override = os.environ.get("MW_BROWSER_EXE")
    if override and Path(override).exists():
        return override
    localappdata = os.environ.get("LOCALAPPDATA", "")
    programfiles_x86 = os.environ.get("ProgramFiles(x86)", "")
    programfiles = os.environ.get("ProgramFiles", "")
    candidates = [
        # Windows: Mind Weaver dedicated browser (Edge-first, Canary fallback)
        os.path.join(localappdata, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(programfiles_x86, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(programfiles, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(localappdata, "Google", "Chrome SxS", "Application", "chrome.exe"),
        "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("google-chrome"),
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    raise RuntimeError("No Chrome/Chromium binary found")


def _chrome_bundle_path(chrome_path: str) -> Optional[str]:
    """Return the .app bundle path if chrome_path is inside one, else None."""
    path = Path(chrome_path)
    for parent in path.parents:
        if parent.suffix == ".app" and parent.is_dir():
            return str(parent)
    return None


def _cdp_version_url(port: int) -> str:
    return f"http://127.0.0.1:{port}/json/version"


def _is_cdp_reachable(port: int) -> bool:
    try:
        with urllib.request.urlopen(_cdp_version_url(port), timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def _process_command(pid: str) -> str:
    try:
        result = subprocess.run(
            ["ps", "-ww", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.stdout.strip()
    except Exception:
        return ""


def _is_managed_browser_command(command: str, port: int) -> bool:
    """Return true only for browser processes recognizable as Mind Weaver-owned.

    The classifier intentionally requires both the CDP port marker and a Mind
    Weaver profile/temporary-directory marker. A foreign process that happens
    to listen on the same port must never be killed by automation.
    """
    lower = command.lower()
    browser_marker = any(
        marker in lower for marker in ("chrome", "chromium", "msedge")
    )
    port_marker = f"--remote-debugging-port={port}" in command
    profile_markers = (
        str(CHROME_PROFILE_DIR),
        "mw-cdp-",
        "/.mw/",
        "\\.mw\\",
    )
    return browser_marker and port_marker and any(
        marker and marker in command for marker in profile_markers
    )


def _kill_stale_processes_on_port(port: int) -> None:
    """Terminate stale Mind Weaver browser processes on a CDP port.

    This is deliberately conservative: if the port belongs to a process that
    cannot be identified as a Mind Weaver-managed browser, fail fast instead
    of killing unrelated user or system processes.
    """
    try:
        result = subprocess.run(
            ["lsof", "-ti", f":{port}"],
            capture_output=True,
            text=True,
            check=False,
        )
        pids = [p for p in result.stdout.strip().splitlines() if p.strip().isdigit()]
        if not pids:
            return

        managed, foreign = [], []
        for pid in pids:
            command = _process_command(pid)
            if _is_managed_browser_command(command, port):
                managed.append(pid)
            else:
                foreign.append((pid, command))

        if foreign:
            details = "; ".join(f"pid {pid}: {cmd[:120]}" for pid, cmd in foreign)
            raise RuntimeError(
                f"CDP port {port} is occupied by a process not recognizable as a "
                f"Mind Weaver browser; refusing to kill it ({details}). "
                "Choose another MW_CDP_PORT or stop the process manually."
            )
        if not managed:
            return

        subprocess.run(
            ["kill", *managed],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(1)
        remaining = subprocess.run(
            ["lsof", "-ti", f":{port}"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip().splitlines()
        remaining = [p for p in remaining if p.strip().isdigit()]
        if remaining:
            subprocess.run(
                ["kill", "-9", *remaining],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(1)
    except RuntimeError:
        raise
    except Exception:
        pass


def _wait_for_cdp(port: int, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _is_cdp_reachable(port):
            return
        time.sleep(0.2)
    raise RuntimeError(f"Chrome did not expose CDP on port {port}")


class CdpBrowser:
    """Connect to an existing Chromium via CDP or launch one if missing."""

    def __init__(self, port: int = CDP_PORT, headless: bool = True, keep_alive: bool = False):
        self.port = port
        self.headless = headless
        self.keep_alive = keep_alive
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._process: Optional[subprocess.Popen] = None
        self._data_dir: Optional[Path] = CHROME_PROFILE_DIR if keep_alive else None

    def _start(self) -> Browser:
        self._playwright = sync_playwright().start()
        # Wait for an already-launching Chrome to finish starting up
        for _ in range(30):
            if _is_cdp_reachable(self.port):
                self._browser = self._playwright.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{self.port}", timeout=120000
                )
                logger.info(f"[browser] mode=attach port={self.port}")
                return self._browser
            time.sleep(1)
        # No CDP on this port; clear any stale Chrome and launch a fresh one
        _kill_stale_processes_on_port(self.port)
        self._launch()
        logger.info(f"[browser] mode=launch port={self.port}")
        self._browser = self._playwright.chromium.connect_over_cdp(
            f"http://127.0.0.1:{self.port}", timeout=120000
        )
        return self._browser

    def _launch(self) -> None:
        if self._data_dir is None:
            self._data_dir = Path(tempfile.gettempdir()) / f"mw-cdp-{int(time.time() * 1000)}"
        self._data_dir.mkdir(parents=True, exist_ok=True)
        chrome = _chrome_path()
        chrome_args = [
            f"--remote-debugging-port={self.port}",
            f"--user-data-dir={self._data_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--remote-allow-origins=*",
            "--disable-blink-features=AutomationControlled",
            # After a renderer/browser crash the "Restore pages?" bubble can
            # block the DevTools backend: ws upgrade succeeds but commands
            # never get answered. Never show it.
            "--hide-crash-restore-bubble",
        ]
        if self.headless:
            chrome_args.append("--headless=new")

        # The browser must never steal focus or create a visible foreground
        # window. On macOS, launch the .app bundle with
        # `open -g -j -n` (background, hidden, new instance). `--args` passes
        # the remaining Chrome flags to the binary. On other platforms, or if
        # the binary is not inside a .app bundle, fall back to direct binary
        # launch with a new session so the child does not die with the parent.
        bundle = _chrome_bundle_path(chrome)
        if platform.system() == "Darwin" and bundle:
            self._process = subprocess.Popen(
                ["open", "-g", "-j", "-n", bundle, "--args"] + chrome_args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            self._process = subprocess.Popen(
                [chrome] + chrome_args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        _wait_for_cdp(self.port, timeout=60.0)

    @property
    def browser(self) -> Browser:
        if self._browser is None:
            raise RuntimeError("CdpBrowser not started")
        return self._browser

    def close(self) -> None:
        if self.keep_alive:
            return
        for context in getattr(self._browser, "contexts", []) or []:
            try:
                context.close()
            except Exception:
                pass
        if self._browser:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._playwright:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None
        if self._process:
            try:
                self._process.terminate()
                self._process.wait(timeout=5)
            except Exception:
                try:
                    self._process.kill()
                    self._process.wait(timeout=5)
                except Exception:
                    pass
            self._process = None
        if self._data_dir:
            try:
                subprocess.run(
                    ["pkill", "-9", "-f", f"--user-data-dir={self._data_dir}"],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass
            if self._data_dir.exists():
                shutil.rmtree(self._data_dir, ignore_errors=True)
            self._data_dir = None

    def __enter__(self) -> "CdpBrowser":
        self._start()
        try:
            from core.runstate import register_browser_root

            register_browser_root(port=self.port, profile=str(CHROME_PROFILE_DIR))
        except Exception:
            pass
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class BrowserContextPool:
    """Create/reuse one isolated Playwright BrowserContext per provider.

    Each context is backed by a CDP `Target.createBrowserContext` call inside
    the shared Chromium, giving separate cookies, localStorage, and cache.
    """

    def __init__(
        self,
        cdp_browser: CdpBrowser,
        session: Dict[str, Any],
        auth_dir: Path = AUTH_DIR,
    ):
        self.cdp = cdp_browser
        self.session = session
        self.auth_dir = auth_dir
        self._contexts: Dict[str, BrowserContext] = {}
        self._user_agent = session.get("headers", {}).get(
            "User-Agent", DEFAULT_USER_AGENT
        )

    def _storage_state(self, provider: str) -> Optional[Dict[str, Any]]:
        auth_file = self.auth_dir / f"{provider}-auth.json"
        if auth_file.exists():
            return json.loads(auth_file.read_text(encoding="utf-8"))
        from core.browser_session import build_storage_state

        return build_storage_state(self.session)

    def get_context(self, provider: str) -> BrowserContext:
        if provider in self._contexts:
            return self._contexts[provider]
        storage_state = self._storage_state(provider)
        ctx = self.cdp.browser.new_context(
            user_agent=self._user_agent,
            storage_state=storage_state,
            viewport={"width": 1280, "height": 800},
        )
        self._contexts[provider] = ctx
        return ctx

    def close(self) -> None:
        for ctx in self._contexts.values():
            try:
                ctx.close()
            except Exception:
                pass
        self._contexts.clear()


class TabPool:
    """Shared BrowserContext with one reusable tab per provider.

    Keep a single Chrome window open, create one tab per provider, and reuse
    the same tab across runs when identity checks pass.
    """

    def __init__(
        self,
        cdp_browser: CdpBrowser,
        session: Dict[str, Any],
        auth_dir: Path = AUTH_DIR,
    ):
        self.cdp = cdp_browser
        self.session = session
        self.auth_dir = auth_dir
        self._context: Optional[BrowserContext] = None
        self._provider_hosts = load_provider_hosts()
        self._user_agent = session.get("headers", {}).get(
            "User-Agent", DEFAULT_USER_AGENT
        )

    def _auth_file(self, provider: str) -> Optional[Path]:
        auth_file = self.auth_dir / f"{provider}-auth.json"
        return auth_file if auth_file.exists() else None

    def _storage_state(self, provider: str) -> Dict[str, Any]:
        """Return Playwright storage state from auth file or session cookies."""
        auth_file = self._auth_file(provider)
        if auth_file:
            return json.loads(auth_file.read_text(encoding="utf-8"))
        return build_storage_state(self.session)

    def _match_hosts(self, provider: str) -> list:
        return self._provider_hosts.get(provider, {}).get("match_hosts", [provider])

    def _find_existing_context(self, provider: str) -> Optional[BrowserContext]:
        """Reuse a context that already has a live page for this provider."""
        hosts = self._match_hosts(provider)
        for ctx in self.cdp.browser.contexts:
            for page in ctx.pages:
                try:
                    if page.url and not page.is_closed() and any(host in page.url for host in hosts):
                        return ctx
                except Exception:
                    continue
        return None

    def _default_or_new_context(self, provider: str) -> BrowserContext:
        """Use the browser's default context when available (it carries the
        persistent profile cookies/localStorage). Only create a new isolated
        context as a last resort, in which case seed it with session cookies.
        """
        if self.cdp.browser.contexts:
            return self.cdp.browser.contexts[0]
        return self.cdp.browser.new_context(
            user_agent=self._user_agent,
            viewport={"width": 1280, "height": 800},
            storage_state=self._storage_state(provider),
        )

    def _get_context(self, provider: str) -> BrowserContext:
        if self._context is None:
            ctx = self._find_existing_context(provider)
            if ctx is not None:
                self._context = ctx
            else:
                self._context = self._default_or_new_context(provider)
        return self._context

    def _new_background_page(self, ctx: BrowserContext):
        """Create a new tab WITHOUT activating the browser window.

        CDP `Target.createTarget` accepts a `background` flag; the
        default page-creation path does not set it, so in headed Chromium
        the new target is activated — raising the window and stealing
        macOS focus even when Chrome was launched hidden (`open -j` hides
        only at launch time). Creating a fresh provider tab while attaching
        to an existing browser can otherwise bring a hidden window to the
        foreground.

        This helper sends `Target.createTarget` with `background: true`;
        the tab is created inactive and Playwright's auto-attach still
        wraps it as a Page in the context. There is deliberately NO
        fallback to the foreground-capable path: a path that can steal
        focus is defective a priori, so a failure here must fail the
        send, not degrade to foreground.
        """
        browser = self.cdp.browser
        bcid = None
        for anchor in ctx.pages:
            if not anchor.is_closed():
                info = ctx.new_cdp_session(anchor).send("Target.getTargetInfo")
                bcid = info.get("targetInfo", {}).get("browserContextId")
                break
        is_default_ctx = bool(browser.contexts) and ctx is browser.contexts[0]
        if bcid is None and not is_default_ctx:
            raise RuntimeError(
                "cannot create a background tab: non-default context has no "
                "live page to derive browserContextId from — refusing to "
                "fall back to a foreground-capable new_page()"
            )
        params = {"url": "about:blank", "background": True}
        if bcid:
            params["browserContextId"] = bcid

        for attempt in range(2):
            target_id = None
            session = browser.new_browser_cdp_session()
            try:
                res = session.send("Target.createTarget", params)  # params carry background: true
                target_id = res.get("targetId")
            except Exception as exc:
                # Stale anchor-derived browserContextId: the page we probed
                # belongs to a context the browser has since dropped (for example
                # after a shared-profile restart). Dropping the id retries the SAME background
                # creation in the default context — the tab still opens
                # inactive, so this is not a foreground-capable fallback.
                if "browser context" in str(exc).lower() and params.pop("browserContextId", None) is not None:
                    continue
                raise
            finally:
                try:
                    session.detach()
                except Exception:
                    pass

            # Match the created target by its targetId, not "any new page":
            # under parallel runs using the same shared browser, another
            # run's tab can attach first — id()-based scanning would steal
            # it, while our own target can be lost to auto-attach races
            # and leave an orphan about:blank tab.
            deadline = time.time() + 20
            while time.time() < deadline:
                for page in ctx.pages:
                    if page.is_closed():
                        continue
                    try:
                        info = ctx.new_cdp_session(page).send(
                            "Target.getTargetInfo"
                        )
                        if (
                            info.get("targetInfo", {}).get("targetId")
                            == target_id
                        ):
                            page._target_id = target_id
                            return page
                    except Exception:
                        continue
                time.sleep(0.25)

            # Never leave the created target as an orphan.
            if target_id:
                try:
                    cleanup = browser.new_browser_cdp_session()
                    cleanup.send(
                        "Target.closeTarget", {"targetId": target_id}
                    )
                    cleanup.detach()
                except Exception:
                    pass

        raise RuntimeError("background tab did not auto-attach within 20s (2 attempts)")

    def get_target_id(self, page) -> Optional[str]:
        if hasattr(page, "_target_id") and page._target_id:
            return page._target_id
        if hasattr(page, "context") and hasattr(page.context, "new_cdp_session"):
            try:
                session = page.context.new_cdp_session(page)
                info = session.send("Target.getTargetInfo")
                tid = info.get("targetInfo", {}).get("targetId")
                if tid:
                    page._target_id = tid
                    return tid
            except Exception:
                pass
        return None

    def get_page(
        self,
        provider: str,
        url: str,
        bound: bool = False,
        run_id: Optional[str] = None,
        purpose: str = "",
        retention_class: str = "normal",
    ):
        """Return a tab for a run.

        bound=True (continuation): reuse ONLY the tab already on this
            run's conversation — same host + path, ignoring volatile query
            params. Never a host-matched foreign tab.
        bound=False (new conversation): always a fresh background tab.
            Reusing a tab that happens to sit on the provider home could
            steal a tab another run is mid-first-send on, or hijack the
            operator's own tab — the tab-theft class behind concurrent-session
            corruption.
        """
        ctx = self._get_context(provider)

        page = None
        if bound:
            target = urlsplit(url)
            for p in ctx.pages:
                if not p.url or p.is_closed():
                    continue
                pu = urlsplit(p.url)
                if (
                    pu.netloc == target.netloc
                    and pu.path.rstrip("/") == target.path.rstrip("/")
                    and target.path.rstrip("/") != ""
                ):
                    logger.info(f"[browser] tab=reused provider={provider}")
                    page = p
                    break

        if page is None:
            page = self._new_background_page(ctx)
            logger.info(f"[browser] tab=new provider={provider} (background)")
            page.goto(url, wait_until="domcontentloaded", timeout=120000)

        tid = self.get_target_id(page)
        if run_id and tid:
            try:
                from core.runstate import record_tab_lease

                record_tab_lease(
                    run_id=run_id,
                    provider=provider,
                    target_id=tid,
                    target_url=page.url or url,
                    conversation_url=url if bound else (page.url or url),
                    purpose=purpose,
                    retention_class=retention_class,
                    port=CDP_PORT,
                    profile=str(CHROME_PROFILE_DIR),
                )
            except Exception as exc:
                logger.warning(f"[browser] tab lease recording failed: {exc}")

        return page

    def close(self) -> None:
        pass
