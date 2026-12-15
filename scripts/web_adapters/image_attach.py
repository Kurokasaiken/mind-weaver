"""image_attach — shared composer image-attach strategy.

Used by mw-web-turn --image
(critique transport). Strategy: existing hidden file input → attach
button + file chooser → insert/plus menu → upload item + file chooser.
"""

def _preview_visible(page, timeout_ms=4500) -> bool:
    """True only if an attachment preview/indicator appears near the composer.

    set_input_files can succeed on a dead hidden <input type=file> that is
    not wired to the composer (a hidden input can accept a file without wiring it to the composer). Verify, don't trust.
    """
    sels = [
        'img[src^="blob:"]', 'img[src^="data:image"]',
        '[data-testid*="attachment" i]', '[data-testid*="image" i]',
        '[data-testid*="upload" i]', '[data-attachment-id]',
        'button[aria-label*="Remove" i]', 'button[aria-label*="rimuovi" i]',
        'button[aria-label*="elimina" i]', '[role="listitem"] img',
        'div[class*="attachment" i] img', 'div[class*="preview" i] img',
        'div[class*="thumbnail" i]', '[class*="file-chip" i]',
    ]
    import time
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        for sel in sels:
            try:
                el = page.locator(sel).first
                if el.count() > 0 and el.is_visible(timeout=300):
                    return True
            except Exception:
                continue
        page.wait_for_timeout(300)
    return False


def try_attach(page, img_path: str) -> bool:
    """Attach image to composer. Strategy: (1) existing hidden file input;
    (2) click candidate attach buttons inside a file-chooser capture."""
    try:
        inputs = page.locator('input[type="file"]')
        order = list(range(min(inputs.count(), 12)))
        def accepts_image(idx):
            try:
                accept = (inputs.nth(idx).get_attribute('accept') or '').lower()
                return 'image' in accept
            except Exception:
                return False
        order.sort(key=lambda idx: 0 if accepts_image(idx) else 1)
        for idx in order:
            fi = inputs.nth(idx)
            fi.set_input_files(img_path)
            if _preview_visible(page, timeout_ms=12000):
                return True
    except Exception:
        pass
    for sel in [
        'button[aria-label*="Attach"]', 'button[aria-label*="attach"]',
        'button[aria-label*="allega"]', 'button[aria-label*="Allega"]',
        'button[aria-label*="upload"]', 'button[aria-label*="Upload"]',
        'button[aria-label*="image"]', 'button[aria-label*="foto"]',
        '[data-testid*="attach"]', '[data-testid*="upload"]',
        'button:has(svg[class*="clip"])', 'button:has(svg[class*="plus"])',
    ]:
        try:
            btn = page.locator(sel).first
            if btn.count() == 0 or not btn.is_visible(timeout=800):
                continue
            with page.expect_file_chooser(timeout=5000) as fc:
                btn.click()
            fc.value.set_files(img_path)
            if _preview_visible(page):
                return True
        except Exception:
            continue
    # Phase 2: open an "insert/plus" menu, then click the upload menu item
    # inside a file-chooser capture (gemini pattern).
    for open_sel in [
        'button[aria-label*="insert" i]', 'button[aria-label*="inserisci" i]',
        'button[aria-label*="aggiungi" i]', 'button[aria-label*="add" i]',
        'button[aria-label*="Caricamento" i]', 'button[aria-label*="upload" i]',
        'button[aria-label*="più opzioni"]', 'button[aria-label*="more" i]',
        'button[aria-label*="+"]',
    ]:
        try:
            ob = page.locator(open_sel).first
            if ob.count() == 0 or not ob.is_visible(timeout=800):
                continue
            ob.click(timeout=3000)
            for item_sel in [
                '[role="menuitem"]:has-text("file")', '[role="menuitem"]:has-text("File")',
                'button:has-text("File")', 'button:has-text("Carica file")',
                'button:has-text("Upload")', 'button:has-text("Carica")',
                '[role="menuitem"]:has-text("image")', '[role="menuitem"]:has-text("foto")',
                'li:has-text("Upload")', 'li:has-text("Carica")',
            ]:
                try:
                    it = page.locator(item_sel).first
                    if it.count() == 0 or not it.is_visible(timeout=1000):
                        continue
                    with page.expect_file_chooser(timeout=5000) as fc:
                        it.click()
                    fc.value.set_files(img_path)
                    if _preview_visible(page):
                        return True
                except Exception:
                    continue
            page.keyboard.press("Escape")
        except Exception:
            continue
    return False
