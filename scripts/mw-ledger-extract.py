#!/usr/bin/env python3
"""mw-ledger-extract.py — shadow-mode claim extraction.
Parses a fenced ```claims block from a provider response and appends entries to
evidence.jsonl via mw-ledger conventions. Malformed items -> rejected.jsonl,
never silently dropped. AUDIT ONLY — does not change what rounds consume.

Claim block format providers are asked to emit (one JSON object per line):
```claims
{"id":"E-101","claim":"...","quote":"...","source":{...},"citable":true|false,
 "status":"proposed","supersedes":null}
```
"""
import json, os, re, subprocess, sys
from pathlib import Path

CLAIM_RE = re.compile(r"```claims\s*\n(.*?)```", re.S)
LEDGER = Path(__file__).parent / "mw-ledger.py"

def extract(text: str):
    blocks = CLAIM_RE.findall(text)
    items = []
    for b in blocks:
        for line in b.strip().splitlines():
            line = line.strip()
            if not line: continue
            try: items.append(json.loads(line))
            except json.JSONDecodeError:
                items.append({"__malformed__": line})
    return items

PATH_RE = re.compile(r"[\`\s(]([\w./-]+\.(?:py|ts|tsx|md|json|yaml|yml))(?::(\d+)(?:-(\d+))?)?")
SEQ = [200]

def retro_extract(text: str, repo: Path):
    """Post-hoc extraction: converts file citations
    already present in the text into proposed ledger entries. Answers the C7
    question — how citable is the current loop WITHOUT a format contract."""
    items, seen = [], set()
    for m in PATH_RE.finditer(text):
        path, l1, l2 = m.group(1), m.group(2), m.group(3)
        if not (repo / path).exists():
            continue
        key = (path, l1 or "")
        if key in seen:
            continue
        seen.add(key)
        lines = f"{l1}-{l2 or l1}" if l1 else None
        src = {"kind": "repo", "path": path}
        if lines: src["lines"] = lines
        items.append({
            "id": f"E-{SEQ[0]}", "claim": f"cites {path}" + (f":{lines}" if lines else ""),
            "source": src, "citable": bool(lines), "status": "proposed",
        })
        SEQ[0] += 1
    return items

def main():
    args = [a for a in sys.argv[1:] if a != "--retro"]
    retro = "--retro" in sys.argv
    if len(args) < 3:
        print("usage: mw-ledger-extract.py [--retro] <response_file> <run_dir> <round> [provider]", file=sys.stderr); sys.exit(2)
    resp, run_dir, rnd = Path(args[0]), Path(args[1]), args[2]
    provider = args[3] if len(args) > 3 else resp.stem
    if retro:
        items = retro_extract(resp.read_text(encoding="utf-8"), Path(os.environ.get("MW_REPO", ".")))
    else:
        items = extract(resp.read_text(encoding="utf-8"))
    ledger = run_dir / "evidence.jsonl"; rejected = run_dir / "rejected.jsonl"
    ok = bad = 0
    for it in items:
        if "__malformed__" in it:
            subprocess.run([sys.executable, str(LEDGER), "append", str(rejected),
                            json.dumps({"raw": it["__malformed__"], "round": int(rnd), "provider": provider}, ensure_ascii=False)], check=False)
            bad += 1; continue
        it.setdefault("round", int(rnd)); it.setdefault("provider", provider)
        it.setdefault("status", "proposed"); it.setdefault("citable", False)
        subprocess.run([sys.executable, str(LEDGER), "append", str(ledger), json.dumps(it, ensure_ascii=False)], check=False)
        ok += 1
    print(f"extracted {ok} claims -> {ledger} ({bad} rejected -> {rejected})")

if __name__ == "__main__":
    main()
