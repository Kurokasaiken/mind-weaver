#!/usr/bin/env python3
"""mw_blind — critic blinding.

Dynamic labels `Response A/B/...`, randomly assigned at run start and stable
within a run. The provider↔label mapping lives in `<run_dir>/blind-map.json`
(orchestrator-side — journal and Director-facing artifacts keep real names).

Scoped substitution: provider/model identifiers are replaced with their labels
wherever they appear in critic-facing payloads — in a debate context those
tokens identify authorship. Subject-matter names (orgs, project terms like
"Anthropic skills") survive: only electorate names + known provider tokens are
scrubbed. Residual style-based de-anonymization is accepted (documented limitation).

Importable (mw-iterative-deliberate) and CLI (web-debate orchestrator):

    mw_blind.py init --dir <run_dir> --sources caller,A,B,C
    mw_blind.py pack --dir <run_dir> --files caller=x.md,A=y.md [--out f]
    mw_blind.py map  --dir <run_dir>
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

MAP_FILE = "blind-map.json"

# Provider/model tokens that identify authorship inside response bodies.
# Orgs and subject-matter terms (Anthropic, OpenAI, Google) intentionally absent.
PROVIDER_TOKENS = [
    "chatgpt", "claude", "gemini", "grok", "deepseek",
    "llama", "qwen", "kimi", "glm", "nemotron", "sonnet", "opus", "gpt-oss",
    "copilot", "perplexity", "openrouter",
]


def init_map(run_dir: Path, sources: List[str]) -> Dict[str, str]:
    """Create or load blind-map.json — random labels, stable for the run."""
    run_dir = Path(run_dir)
    path = run_dir / MAP_FILE
    if path.exists():
        m = json.loads(path.read_text(encoding="utf-8"))["map"]
        # Extend with any new sources, reusing only unassigned labels.
        missing = [s for s in sources if s not in m]
        if missing:
            used = set(m.values())
            pool = [f"Response {chr(65 + i)}" for i in range(26) if f"Response {chr(65 + i)}" not in used]
            random.SystemRandom().shuffle(pool)
            for s, lbl in zip(missing, pool):
                m[s] = lbl
            path.write_text(json.dumps({"map": m}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        return m
    labels = [f"Response {chr(65 + i)}" for i in range(len(sources))]
    random.SystemRandom().shuffle(labels)
    m = dict(zip(sources, labels))
    run_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"map": m}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return m


def scrub(text: str, mapping: Dict[str, str]) -> str:
    """Replace authorship-identifying tokens with their labels (whole-word, ci)."""
    for source, label in mapping.items():
        text = re.sub(rf"(?i)\b{re.escape(source)}\b", label, text)
    for tok in PROVIDER_TOKENS:
        text = re.sub(rf"(?i)\b{re.escape(tok)}\b", "a model", text)
    return text


def pack(mapping: Dict[str, str], named_bodies: List[Tuple[str, str]]) -> str:
    """Emit blinded `Response X` blocks, letter-sorted (stable presentation order)."""
    by_label = {mapping[src]: body for src, body in named_bodies if src in mapping}
    return "\n\n".join(f"{lbl}\n\n{scrub(body, mapping)}" for lbl, body in sorted(by_label.items()))


def main() -> int:
    ap = argparse.ArgumentParser(description="Critic blinding")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("--dir", required=True, type=Path)
    p.add_argument("--sources", required=True, help="comma-separated source names")
    p = sub.add_parser("pack")
    p.add_argument("--dir", required=True, type=Path)
    p.add_argument("--files", required=True, help="comma-separated name=path pairs")
    p.add_argument("--out", type=Path, default=None)
    p = sub.add_parser("map")
    p.add_argument("--dir", required=True, type=Path)
    args = ap.parse_args()

    if args.cmd == "init":
        m = init_map(args.dir, [s.strip() for s in args.sources.split(",") if s.strip()])
        print(json.dumps(m, indent=1))
        return 0
    if args.cmd == "map":
        print((args.dir / MAP_FILE).read_text(encoding="utf-8"))
        return 0
    # pack
    m = json.loads((args.dir / MAP_FILE).read_text(encoding="utf-8"))["map"]
    bodies = []
    for pair in args.files.split(","):
        name, _, path = pair.partition("=")
        bodies.append((name.strip(), Path(path.strip()).read_text(encoding="utf-8")))
    out = pack(m, bodies)
    if args.out:
        args.out.write_text(out, encoding="utf-8")
    else:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
