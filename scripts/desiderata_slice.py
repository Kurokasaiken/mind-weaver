#!/usr/bin/env python3
"""Canonical egress helpers for `.mw/desiderata.md` slices.

A *slice* is a file whose first line is:
    X-Desiderata-Slice: vNN sha256:<hex>
followed by the verbatim `## vNN —` section body. sha256 covers the body
bytes after the marker line (utf-8).

Consumers must call `load_desiderata_input(path)` instead of reading a
desiderata path directly: marked slices are hash-verified; a multi-version
desiderata file is auto-sliced to its latest FROZEN section (with a stderr
deprecation warning); any other unmarked file is refused.
"""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

VERSION_RE = re.compile(r"^## (v\d+)\s+—", re.M)
STATUS_RE = re.compile(r"\*\*Status:\*\*\s*`?([A-Z]+)`?")
ITEM_RE = re.compile(r"^(\d+)\.\s+\S", re.M)
MARKER_RE = re.compile(r"^X-Desiderata-Slice: (v\d+) sha256:([0-9a-f]{64})\s*$")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_versions(text: str) -> list[tuple[str, int, int]]:
    """Return [(version, start, end)] for every `## vNN —` section."""
    matches = list(VERSION_RE.finditer(text))
    return [
        (m.group(1), m.start(), matches[i + 1].start() if i + 1 < len(matches) else len(text))
        for i, m in enumerate(matches)
    ]


def section_status(body: str) -> str | None:
    m = STATUS_RE.search(body)
    return m.group(1) if m else None


def extract_slice(text: str, version: str | None, latest_frozen: bool) -> tuple[str, str]:
    """Return (version, verbatim section body). Refuses non-FROZEN / unknown."""
    versions = parse_versions(text)
    if not versions:
        raise SystemExit("no `## vNN —` sections found in desiderata file")

    if latest_frozen:
        frozen = [(v, s, e) for v, s, e in versions if section_status(text[s:e]) == "FROZEN"]
        if not frozen:
            raise SystemExit("no FROZEN version found in desiderata file")
        version, start, end = frozen[-1]
    else:
        match = [(v, s, e) for v, s, e in versions if v == version]
        if not match:
            raise SystemExit(f"version {version} not found; available: {', '.join(v for v, _, _ in versions)}")
        version, start, end = match[0]
        status = section_status(text[start:end])
        if status != "FROZEN":
            raise SystemExit(f"{version} status is {status or 'missing'}, not FROZEN — refusing non-FROZEN slice")

    body = text[start:end].rstrip("\n") + "\n"
    return version, body


def emit_slice(version: str, body: str) -> str:
    return f"X-Desiderata-Slice: {version} sha256:{sha256_text(body)}\n{body}"


def split_marked_slice(text: str) -> tuple[str, str] | None:
    """Return (version, body) if text carries a valid slice marker, else None."""
    first, _, body = text.partition("\n")
    m = MARKER_RE.match(first.strip())
    if not m:
        return None
    if m.group(2) != sha256_text(body):
        raise SystemExit(
            f"slice hash mismatch: declared {m.group(2)[:12]}… != actual {sha256_text(body)[:12]}…"
        )
    return m.group(1), body


def verify_slice(path: Path) -> str:
    marked = split_marked_slice(path.read_text(encoding="utf-8"))
    if marked is None:
        raise SystemExit("missing or malformed `X-Desiderata-Slice` marker")
    return marked[0]


def list_items(path: Path) -> list[str]:
    marked = split_marked_slice(path.read_text(encoding="utf-8"))
    if marked is None:
        raise SystemExit("missing or malformed `X-Desiderata-Slice` marker")
    version, body = marked
    return [f"{version}.item-{i}" for i, _ in enumerate(ITEM_RE.finditer(body), start=1)]


def load_desiderata_input(path: str | Path | None) -> str | None:
    """Slice-enforced loader for `--desiderata` call sites.

    Returns the desiderata text to inject into a model prompt, or None.
    - Marked slice file      → hash-verified, body returned.
    - Multi-version file     → auto-extracts latest FROZEN (stderr warning).
    - Any other file         → refused (SystemExit): unmarked input can no
                               longer reach a model payload.
    """
    if not path:
        return None
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None

    marked = split_marked_slice(text)
    if marked is not None:
        return marked[1].strip()

    if VERSION_RE.search(text):
        version, body = extract_slice(text, None, latest_frozen=True)
        print(
            f"desiderata-slice: {p} is a multi-version file — auto-sliced to {version} "
            "(pass a `mw-desiderata-slice` output file instead)",
            file=sys.stderr,
        )
        return body.strip()

    raise SystemExit(
        f"desiderata input {p} is neither a marked slice nor a desiderata file — refused"
    )
