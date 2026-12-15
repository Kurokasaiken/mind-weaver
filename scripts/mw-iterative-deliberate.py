#!/usr/bin/env python3
"""mw-iterative-deliberate: multi-AI iterative deliberation with calling agent.

Supports:
- explore: caller creates, A creates independently, B critiques caller, caller integrates.
- plan: caller creates, A creates independently, B critiques + counter-proposes,
  then iterative refinement up to max_cycles.

Usage:
    .venv/bin/python scripts/mw-iterative-deliberate.py \
        --phase explore \
        --desiderata .mw/desiderata.md \
        --prompt "How should .mw/ evolve?" \
        --config .mw/deliberation-config-planner.yaml \
        --out .mw/runs/iterative-explore

    .venv/bin/python scripts/mw-iterative-deliberate.py \
        --phase plan \
        --desiderata .mw/desiderata.md \
        --prompt "Plan the refactoring of scripts/" \
        --config .mw/deliberation-config-planner.yaml \
        --out .mw/runs/iterative-plan \
        --max-cycles 10
"""

import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

sys.path.insert(0, str(Path(__file__).parent))
from providers import call_model

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desiderata_slice import load_desiderata_input
import mw_blind

_match_spec = importlib.util.spec_from_file_location(
    "model_match", str(Path(__file__).parent / "model-match.py")
)
model_match = importlib.util.module_from_spec(_match_spec)
_match_spec.loader.exec_module(model_match)

# Import token optimizer if available
try:
    import token_optimize as token_opt
    TOKEN_OPT_AVAILABLE = True
except ImportError:
    TOKEN_OPT_AVAILABLE = False


DEFAULT_PROMPT_ENHANCERS = Path(".mw/prompt-enhancers.md")


# Load hat selector from mw-hat.py
_hat_spec = importlib.util.spec_from_file_location(
    "mw_hat", str(Path(__file__).parent / "mw-hat.py")
)
mw_hat = importlib.util.module_from_spec(_hat_spec)
_hat_spec.loader.exec_module(mw_hat)


def resolve_hat(args: argparse.Namespace) -> str | None:
    """Return a hat prompt to append to base enhancers, if requested."""
    if not (args.hat or args.auto_hat):
        return None
    available = mw_hat.load_hats(str(DEFAULT_PROMPT_ENHANCERS))
    if args.hat:
        name = args.hat
        prompt = mw_hat.get_hat_prompt(name, available)
        if prompt is None:
            raise ValueError(f"Hat '{name}' not found in {DEFAULT_PROMPT_ENHANCERS}")
        return prompt
    if args.auto_hat:
        name = mw_hat.select_hat(args.prompt, available, auto=True)
        if name:
            return mw_hat.get_hat_prompt(name, available)
    return None


def load_text(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8").strip()


def load_desiderata(path: Optional[str]) -> Optional[str]:
    return load_desiderata_input(path)


def load_prompt_enhancers() -> Dict[str, str]:
    """Load prompt enhancer templates from .mw/prompt-enhancers.md.

    Returns a dict keyed by enhancer name (e.g. 'create_proposal').
    """
    enhancers: Dict[str, str] = {}
    if not DEFAULT_PROMPT_ENHANCERS.exists():
        return enhancers
    text = DEFAULT_PROMPT_ENHANCERS.read_text(encoding="utf-8")
    pattern = re.compile(r"^##\s+`([^`]+)`\s+.*?```\n(.*?)```", re.MULTILINE | re.DOTALL)
    for m in pattern.finditer(text):
        key = m.group(1).strip()
        body = m.group(2).strip()
        enhancers[key] = body
    return enhancers


def optimize_tokens(text: str) -> str:
    if not TOKEN_OPT_AVAILABLE:
        return text
    return token_opt.remove_redundancies(text)


def resolve_slot(slot: str, slot_config: Dict[str, Any]) -> Dict[str, Any]:
    if "model" in slot_config and "provider" in slot_config:
        return {**slot_config}
    if "routing_profile" in slot_config:
        resolved = model_match.resolve_endpoint(
            slot_config["routing_profile"],
            transport=slot_config.get("transport"),
        )
        if resolved["selected"] is None:
            raise ValueError(f"Slot {slot}: routing_profile resolved to no endpoint")
        resolved_cfg = {**slot_config}
        resolved_cfg["provider"] = resolved["selected"]["provider"]
        resolved_cfg["model"] = resolved["selected"]["model_id"]
        resolved_cfg["endpoint_id"] = resolved["selected"]["endpoint_id"]
        resolved_cfg["catalog_version"] = resolved["routing"].get("catalog_version")
        resolved_cfg["resolution_reason"] = resolved["why"]
        resolved_cfg["transport"] = resolved["selected"].get("transport")
        return resolved_cfg
    raise ValueError(f"Slot {slot} has neither concrete provider/model nor routing_profile")


def call_agent(
    provider: str,
    model: str,
    messages: List[Dict[str, str]],
    max_tokens: int = 4096,
    timeout: int = 120,
) -> Dict[str, Any]:
    result = call_model(provider, model, messages, max_tokens=max_tokens, timeout=timeout)
    if result.get("success") and result.get("content") is None:
        result["success"] = False
        result["error"] = "model returned empty/None content"
    return result


def call_slot(
    slot: str,
    slot_config: Dict[str, Any],
    messages: List[Dict[str, str]],
    fallbacks: List[Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    resolved = resolve_slot(slot, slot_config)
    provider = resolved["provider"]
    model = resolved["model"]
    max_tokens = resolved.get("max_tokens", 4096)
    timeout = resolved.get("timeout_s", 120)

    result = call_agent(provider, model, messages, max_tokens, timeout)
    result["slot"] = slot
    result["provider"] = provider
    result["model"] = model
    result["timestamp"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    if result.get("success"):
        return result

    if not fallbacks:
        return result

    for fb in fallbacks:
        try:
            fb_resolved = resolve_slot(slot, fb)
        except ValueError as exc:
            continue
        fb_result = call_agent(
            fb_resolved["provider"],
            fb_resolved["model"],
            messages,
            fb_resolved.get("max_tokens", 4096),
            fb_resolved.get("timeout_s", 120),
        )
        if fb_result.get("success"):
            fb_result["slot"] = slot
            fb_result["provider"] = fb_resolved["provider"]
            fb_result["model"] = fb_resolved["model"]
            fb_result["timestamp"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            fb_result["is_fallback"] = True
            return fb_result

    return result


def build_messages(
    system: str,
    user: str,
    desiderata: Optional[str] = None,
) -> List[Dict[str, str]]:
    system_content = system
    if desiderata:
        system_content = f"DESIDERATA (FROZEN):\n{desiderata}\n\n{system}"
    from profile_slice import director_profile_block
    _profile = director_profile_block()  # raises → abort before send
    if _profile:
        system_content = f"{system_content}\n\n{_profile}"
    return [
        {"role": "system", "content": optimize_tokens(system_content)},
        {"role": "user", "content": optimize_tokens(user)},
    ]


def _with_hat(base: str, hat_prompt: Optional[str]) -> str:
    if hat_prompt:
        return f"{base}\n\n{hat_prompt}"
    return base


def integrate_responses(
    caller_response: str,
    a_response: str,
    b_response: str,
    slot_config: Dict[str, Any],
    fallbacks: List[Dict[str, Any]],
    desiderata: Optional[str],
    enhancers: Dict[str, str],
    prompt: str,
    hat_prompt: Optional[str] = None,
    extra_critics: Optional[List[Tuple[str, str]]] = None,
) -> Dict[str, Any]:
    """Explorer integration: the calling agent synthesizes caller, A and all critics."""
    system = _with_hat(
        enhancers.get(
            "create_proposal",
            "You are the calling agent. Integrate the CALLER, A and all CRITIC responses into a single coherent final answer that respects the desiderata. Be concise."
        ),
        hat_prompt,
    )
    critics_block = f"CRITIC B:\n{b_response}\n\n"
    for name, text in (extra_critics or []):
        critics_block += f"CRITIC {name}:\n{text}\n\n"
    user = (
        f"TASK: {prompt}\n\n"
        f"CALLER:\n{caller_response}\n\n"
        f"INDEPENDENT A:\n{a_response}\n\n"
        f"{critics_block}"
        "Integrate all of them into one final answer. Preserve the strongest points, resolve contradictions explicitly, and drop low-value content."
    )
    messages = build_messages(system, user, desiderata)
    return call_slot("caller", slot_config, messages, fallbacks)


# ---------------------------------------------------------------------------
# Intent preservation
# ---------------------------------------------------------------------------

# Mandatory output contract appended to every critic (B/extra) prompt.
B_FORMAT_SPEC = (
    "\n\nOUTPUT FORMAT (mandatory):\n"
    "First line: `critique_count: N` — the exact number of critique items you produced. "
    "If you have none, write `critique_count: 0` and the marker `NO_CRITIQUES`.\n"
    "Then one numbered item per critique, each starting with a field line:\n"
    "  axis: taste|correctness; direction: neutral|reduction|contradiction; target: <section or excerpt affected>\n"
    "followed by the critique text.\n"
    "axis=taste for anything touching direction, feel, vision, experience, scope choices or artistic intent; "
    "if a critique mixes taste and correctness, tag it taste as a whole.\n"
    "direction=reduction for anything proposing to remove, cut, simplify, defer or shrink scope or effort; "
    "contradiction for anything conflicting with the desiderata/vision; otherwise neutral."
)

# Optional claim ledger (shadow mode — audit only).
# Appended to critic prompts when MW_LEDGER_CLAIMS=1; entries land in
# <run_dir>/evidence.jsonl, malformed in rejected.jsonl. Nothing here changes
# what subsequent rounds consume (A/B arm not yet enabled).
CLAIMS_FORMAT_SPEC = (
    "\n\nCLAIMS LEDGER (mandatory when you cite sources, after your critique):\n"
    "Every factual claim in your response that cites a file, doc or snippet MUST also\n"
    "appear as one JSON object per line inside a single fenced block:\n"
    "```claims\n"
    '{"id":"E-101","claim":"<claim>","quote":"<verbatim <=300 chars from source>",'
    '"source":{"kind":"repo|snapshot|grounding","path":"<file>","lines":"<a-b>"},'
    '"citable":true,"status":"proposed","supersedes":null}\n'
    "```\n"
    "Rules: ids sequential E-101,E-102,...; kind=repo for repository files (with path\n"
    "and lines), kind=grounding for material provided in this prompt; citable=false\n"
    "for claims from your own knowledge; never invent line numbers. If you cite no\n"
    "sources at all, emit the empty block anyway: ```claims\\n```"
)

TASTE_KEYWORDS = [
    "feel", "style", "tone", "vision", "experience", "aesthetic", "artistic",
    "mood", "tension", "sacrifice", "taste", "direction", "identity", "intent",
    "atmosphere", "emotion", "creative",
]
CORRECTNESS_KEYWORDS = [
    "bug", "error", "fail", "incorrect", "impossible", "missing", "break",
    "security", "crash", "invalid", "wrong", "inconsisten", "undefined",
    "untested", "unparseable", "exception", "regression",
]
REDUCTION_KEYWORDS = [
    "remove", "cut", "drop", "simplif", "minimal", "reduce", "eliminat",
    "defer", "out of scope", "mvp", "lean", "less is more", "strip",
    "shrink", "narrow", "postpone", "skip", "optional", "trim",
]
CONTRADICTION_KEYWORDS = [
    "contradict", "conflict", "violate", "against the vision",
    "incompatible with", "opposite of",
]

MAX_OPEN_FLAGS = 5
MAX_FLAG_CYCLES = 3
NEGATIVE_SHRINK_RATIO = 0.3
NEGATIVE_LIST_ITEMS_REMOVED = 2

RULINGS_PATH = Path(".mw/director-rulings.md")
FLAG_QUEUE_DIR = Path(".mw/manual-dispatch/pending")

RULING_TYPES = ["ACCEPT_CRITIQUE", "ACCEPT_WITH_REDUCTION", "REJECT_CRITIQUE", "DEFER"]


def resolve_vision(desiderata: str, prompt: str, vision_path: Optional[str]) -> str:
    """FROZEN is always the base; prompt and --vision are additive only."""
    parts = [f"FROZEN DESIDERATA (authoritative):\n{desiderata}"]
    if prompt:
        parts.append(f"ORIGINAL USER PROMPT (verbatim):\n{prompt}")
    if vision_path:
        extra = Path(vision_path).read_text(encoding="utf-8").strip()
        if extra:
            parts.append(f"ADDITIONAL VISION (--vision, additive only):\n{extra}")
    return "\n\n".join(parts)


def build_vision_items(vision_text: str, items_file: Optional[str], out_dir: Path) -> List[Dict[str, Any]]:
    """Structured intent anchor: element|purpose|desired_effect|negotiable.

    Director-supplied file format (markdown bullets):
        - element: <what> | purpose: <why> | effect: <felt quality> | negotiable: yes|no
    Fallback: each bullet under the User-stated section becomes an item.
    """
    items: List[Dict[str, Any]] = []
    if items_file:
        for line in Path(items_file).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            m = re.match(r"^[-*]\s*element:\s*(.+)", line, re.IGNORECASE)
            if not m:
                continue
            fields = dict(p.strip().split(":", 1) for p in
                          re.split(r"\s*\|\s*", m.group(0).lstrip("-* "))
                          if ":" in p)
            items.append({
                "element": fields.get("element", "").strip(),
                "purpose": fields.get("purpose", "").strip(),
                "effect": fields.get("effect", "").strip(),
                "negotiable": fields.get("negotiable", "no").strip().lower(),
                "source": "declared",
            })
    if not items:
        # Extract bullets from the User-stated section of the FROZEN text.
        in_stated = False
        for line in vision_text.splitlines():
            ls = line.strip()
            if re.search(r"user[- ]stated", ls, re.IGNORECASE):
                in_stated = True
                continue
            if in_stated and ls.startswith("**") and not ls.startswith("**User"):
                in_stated = False
            if in_stated:
                m = re.match(r"^[-*]\s+(.+)", ls)
                if m:
                    items.append({
                        "element": m.group(1).strip(),
                        "purpose": "",
                        "effect": "",
                        "negotiable": "yes",
                        "source": "extracted",
                    })
    for i, item in enumerate(items, 1):
        item["id"] = f"V{i}"
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = ["# Vision items\n"]
    for it in items:
        lines.append(
            f"- id: {it['id']} | element: {it['element']} | purpose: {it['purpose']} | "
            f"effect: {it['effect']} | negotiable: {it['negotiable']} | source: {it['source']}"
        )
    (out_dir / "vision-items.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return items


def parse_critique_count(text: str) -> Optional[int]:
    m = re.search(r"critique_count\s*[:=]\s*(\d+)", text, re.IGNORECASE)
    return int(m.group(1)) if m else None


def has_no_critiques_marker(text: str) -> bool:
    return bool(
        re.search(r"NO_CRITIQUES", text)
        or re.search(r"critique_count\s*[:=]\s*0", text, re.IGNORECASE)
        or re.search(r"\bno critiques\b|\bnessuna critica\b", text, re.IGNORECASE)
    )


_NEGATIVITY_RE = re.compile(
    r"(manca|errato|incoerent|troppo|poco|non\s|contradict|missing|assumption|"
    r"unsupported|risk|wrong|fail|gap|vague|unclear|overlook|underspec|"
    r"under-specif|weak|flaw|issue|bug|ambigu)",
    re.IGNORECASE,
)


def _parse_field_line(text: str) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    for name in ("axis", "direction", "target"):
        m = re.search(rf"\b{name}\s*:\s*([^;\n|]+)", text, re.IGNORECASE)
        if m:
            fields[name] = m.group(1).strip().lower()
    return fields


def _new_critique(text: str, origin: str) -> Dict[str, Any]:
    fields = _parse_field_line(text)
    return {
        "id": None,
        "text": text,
        "axis": fields.get("axis"),
        "direction": fields.get("direction"),
        "target": fields.get("target", ""),
        "origin": origin,
    }


def extract_critiques(text: str) -> List[Dict[str, Any]]:
    """Extract structured critique items (negativity-filtered fallback)."""
    raw: List[Tuple[str, str]] = []

    # Markdown table rows: | n | TYPE | text |. Missing these rows can
    # make real critiques invisible to the parser and cause false convergence.
    lines = text.splitlines()
    for i, line in enumerate(lines):
        ls = line.strip()
        if not (ls.startswith("|") and ls.count("|") >= 3):
            continue
        # Skip the header row: it is followed by a |---| separator line.
        if i + 1 < len(lines) and re.match(r"^\s*\|[\s\-:|]+\|\s*$", lines[i + 1]):
            continue
        if re.match(r"^\|[\s\-:|]+\|$", ls):
            continue
        cells = [c.strip().strip("*") for c in ls.strip("|").split("|")]
        cells = [c for c in cells if c and not re.fullmatch(r"[-: ]+", c)]
        if cells and not all(re.fullmatch(r"\d+", c) for c in cells):
            joined = " ".join(cells)
            # Negativity must live in the early cells (type/description), not in a
            # trailing justification/rationale column (counter-proposal tables).
            head = " ".join(cells[:2])
            if _NEGATIVITY_RE.search(head) or _parse_field_line(joined):
                raw.append((joined, "table"))

    # Under critique headings: numbered/bulleted items.
    for heading in ["## Critique", "### Critiche", "### Critiques",
                    "**Criticte**", "**CRITICHE**", "**CRITIQUE", "**Critic"]:
        idx = text.find(heading)
        if idx == -1:
            continue
        body = text[idx + len(heading):]
        for line in body.splitlines():
            ls = line.strip()
            if ls.startswith("##"):
                break
            m = re.match(r"^[-*•]?\s*\d+[.):]\s*(.*)", ls) or re.match(r"^[-*•]\s+(.*)", ls)
            if m and m.group(1).strip():
                raw.append((m.group(1).strip(), "heading"))

    # Anywhere: numbered/bulleted items carrying explicit field lines.
    for m in re.finditer(r"(?m)^\s*(?:[-*•]\s*)?\d+[.):]\s*(.*?axis\s*:.*)$", text):
        raw.append((m.group(1).strip(), "fielded"))

    if not raw:
        # Fallback: negativity heuristics, not mere bullet presence.
        for line in text.splitlines():
            m = re.match(r"^[-*•]\s+(.*)", line.strip())
            if m and _NEGATIVITY_RE.search(m.group(1)) and "ACCORDO" not in m.group(1).upper():
                raw.append((m.group(1).strip(), "fallback"))

    # Dedup identical items collected via multiple paths.
    seen: set = set()
    critiques: List[Dict[str, Any]] = []
    for item, origin in raw:
        key = re.sub(r"\s+", " ", item)[:120]
        if key in seen:
            continue
        seen.add(key)
        critiques.append(_new_critique(item, origin))
    return critiques


def classify_critique(c: Dict[str, Any]) -> Dict[str, Any]:
    """Fill missing axis/direction. Uncertain→taste, missing direction→reduction."""
    text = c["text"]
    if not c.get("axis"):
        if any(k in text.lower() for k in TASTE_KEYWORDS):
            c["axis"] = "taste"
        elif any(k in text.lower() for k in CORRECTNESS_KEYWORDS):
            c["axis"] = "correctness"
        else:
            c["axis"] = "taste"  # asymmetric default: escalate, never silently absorb
    if not c.get("direction"):
        if any(k in text.lower() for k in CONTRADICTION_KEYWORDS):
            c["direction"] = "contradiction"
        elif any(k in text.lower() for k in REDUCTION_KEYWORDS):
            c["direction"] = "reduction"
        elif c["axis"] == "correctness":
            c["direction"] = "neutral"
        else:
            c["direction"] = "reduction"  # missing direction → reduction
    return c


def normalize_section(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def section_bodies(text: str) -> Dict[str, str]:
    """Split a markdown artifact into {heading_key: body_text} incl. «preamble»."""
    sections: Dict[str, str] = {}
    current = "«preamble»"
    buf: List[str] = []
    for line in text.splitlines():
        if re.match(r"^#{1,4}\s+", line):
            sections[current] = "\n".join(buf).strip()
            current = line.strip()
            buf = []
        else:
            buf.append(line)
    sections[current] = "\n".join(buf).strip()
    return sections


def _list_items(body: str) -> List[str]:
    return [l.strip() for l in body.splitlines()
            if re.match(r"^[-*•]\s+|^\d+[.)]\s+", l.strip())]


def negative_diffs(old: Dict[str, str], new: Dict[str, str]) -> List[Dict[str, Any]]:
    """Mechanical reduction detection on section bodies — no LLM involved."""
    diffs: List[Dict[str, Any]] = []
    for key, old_body in old.items():
        new_body = new.get(key)
        if new_body is None:
            diffs.append({"section": key, "kind": "section_removed", "severity": "high",
                          "detail": f"section '{key}' removed"})
            continue
        if normalize_section(old_body) == normalize_section(new_body):
            continue
        diffs.append({"section": key, "kind": "section_modified", "severity": "low",
                      "detail": "body changed"})
        old_items, new_items = _list_items(old_body), _list_items(new_body)
        removed_items = [i for i in old_items
                         if normalize_section(i) not in {normalize_section(x) for x in new_items}]
        if len(removed_items) >= NEGATIVE_LIST_ITEMS_REMOVED:
            diffs.append({"section": key, "kind": "list_items_removed", "severity": "high",
                          "detail": f"{len(removed_items)} list items removed: "
                                    + "; ".join(removed_items[:5])})
        if len(old_body) > 0 and len(new_body) < len(old_body) * (1 - NEGATIVE_SHRINK_RATIO):
            diffs.append({"section": key, "kind": "section_shrunk", "severity": "high",
                          "detail": f"body shrank {len(old_body)}→{len(new_body)} chars "
                                    f"(>{int(NEGATIVE_SHRINK_RATIO*100)}%)"})
        for para in re.split(r"\n\s*\n", old_body):
            if re.search(r"purpose|motivation|perch[eé]|motivazion|vision|why", para, re.IGNORECASE):
                if normalize_section(para) not in normalize_section(new_body):
                    diffs.append({"section": key, "kind": "rationale_removed", "severity": "high",
                                  "detail": f"rationale/purpose paragraph removed: {para[:120]}"})
    for key in new:
        if key not in old:
            diffs.append({"section": key, "kind": "section_added", "severity": "low",
                          "detail": f"section '{key}' added"})
    return diffs


def make_flag_id(target: str, direction: str) -> str:
    """Anchored to target+direction, NOT critique text — the critic rewords each cycle."""
    h = hashlib.sha1(normalize_section(target + "|" + direction).encode()).hexdigest()[:10]
    return f"F-{h}"


def make_flag(critique: Dict[str, Any], cycle: int, artifact: str) -> Dict[str, Any]:
    target = critique.get("target") or "(whole artifact)"
    sections = section_bodies(artifact)
    body = sections.get(target, "")
    return {
        "flag_id": make_flag_id(target, critique.get("direction", "reduction")),
        "target": target,
        "direction": critique.get("direction", "reduction"),
        "axis": critique.get("axis", "taste"),
        "critique_text": critique["text"],
        "cycle_opened": cycle,
        "count": 1,
        "status": "open",
        "body_hash": hashlib.sha1(normalize_section(body).encode()).hexdigest() if body else None,
    }


def append_flags(flags: List[Dict[str, Any]], cycle: int) -> Optional[Path]:
    flags = [f for f in flags if not f.get("queued")]
    if not flags:
        return None
    for f in flags:
        f["queued"] = True
    FLAG_QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = FLAG_QUEUE_DIR / f"intent-flags-{ts}.md"
    lines = [f"# Intent flags — cycle {cycle} \n",
             "Director rulings: `mw-iterative-deliberate.py --ruling add <flag_id> "
             "<ACCEPT_CRITIQUE|ACCEPT_WITH_REDUCTION|REJECT_CRITIQUE|DEFER> "
             "--scope run|project --note \"...\"`\n"]
    for f in flags:
        lines.append(
            f"\n## {f['flag_id']} — direction:{f['direction']} axis:{f['axis']} "
            f"status:{f['status']}\n"
            f"- target: {f['target']}\n- cycle: {f['cycle_opened']} | seen: {f['count']}\n"
            f"- critique (verbatim):\n\n> " + f["critique_text"].replace("\n", "\n> ")
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    index = FLAG_QUEUE_DIR / "intent-flags-INDEX.md"
    with index.open("a", encoding="utf-8") as fh:
        for f in flags:
            fh.write(f"- {f['flag_id']} | {f['status']} | {f['direction']} | "
                     f"{f['target'][:60]} | {path.name}\n")
    return path


def load_rulings(path: Path = RULINGS_PATH) -> List[Dict[str, str]]:
    rulings = []
    if not path.exists():
        return rulings
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("::")]
        if len(parts) >= 2 and parts[0].startswith("F-"):
            rulings.append({
                "flag_id": parts[0], "type": parts[1],
                "scope": parts[2] if len(parts) > 2 else "run",
                "note": parts[3] if len(parts) > 3 else "",
            })
    return rulings


def add_ruling(flag_id: str, ruling_type: str, scope: str, note: str) -> None:
    if ruling_type not in RULING_TYPES:
        raise ValueError(f"ruling type must be one of {RULING_TYPES}")
    RULINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not RULINGS_PATH.exists():
        RULINGS_PATH.write_text(
            "# Director rulings\n"
            "# format: flag_id :: TYPE :: scope :: note :: source\n", encoding="utf-8")
    line = (f"{flag_id} :: {ruling_type} :: {scope} :: {note} :: "
            f"source:cli,date:{datetime.now(timezone.utc).date()}\n")
    with RULINGS_PATH.open("a", encoding="utf-8") as fh:
        fh.write(line)


def apply_rulings(flags: Dict[str, Dict[str, Any]], vision_items: List[Dict[str, Any]],
                  rulings: List[Dict[str, str]]) -> None:
    """Ruling transitions. Mutates flags and vision_items in place."""
    for r in rulings:
        flag = flags.get(r["flag_id"])
        if not flag or flag["status"] != "open":
            continue
        if r["type"] in ("ACCEPT_CRITIQUE", "ACCEPT_WITH_REDUCTION"):
            flag["status"] = f"ruled:{r['type']}"
            flag["ruling"] = r
            if r["type"] == "ACCEPT_WITH_REDUCTION":
                for it in vision_items:
                    if normalize_section(flag["target"]) in normalize_section(it["element"]) \
                            or normalize_section(it["element"]) in normalize_section(flag["target"]):
                        it["ruled"] = "reduced"
        elif r["type"] == "REJECT_CRITIQUE":
            flag["status"] = "ruled:REJECT_CRITIQUE"
            flag["ruling"] = r
        elif r["type"] == "DEFER":
            flag["count"] += 0  # stays open, still counts toward caps


_CHANGELOG_RE = re.compile(r"(?im)^#+\s*CHANGE-?LOG\b.*?(?=^#{1,4}\s|\Z)", re.DOTALL)


def strip_change_log(text: str) -> str:
    """The CHANGE-LOG is metadata, not artifact content — remove before diffing/storing."""
    return _CHANGELOG_RE.sub("", text).strip()


def parse_change_log(text: str) -> List[Dict[str, str]]:
    entries = []
    m = _CHANGELOG_RE.search(text)
    body = m.group(0) if m else ""
    for line in body.splitlines():
        parts = [p.strip() for p in line.split("::")]
        if len(parts) >= 3 and re.match(r"^chg", parts[0], re.IGNORECASE):
            sect = parts[2]
            if "->" in sect:
                old_s, new_s = [s.strip() for s in sect.split("->", 1)]
            else:
                old_s = new_s = sect
            entries.append({"change_id": parts[0], "source_id": parts[1],
                            "old_section": old_s, "new_section": new_s})
    return entries


def validate_change_log(plan_text: str, prev_sections: Dict[str, str],
                        log_entries: List[Dict[str, str]],
                        correctness_ledger: List[Dict[str, Any]],
                        rulings: List[Dict[str, str]]) -> List[str]:
    """Every changed section needs a log entry citing a matching-target critique
    or an existing ruling. Returns list of violations (empty = pass)."""
    new_sections = section_bodies(plan_text)
    changed = {k for k in set(prev_sections) | set(new_sections)
               if normalize_section(prev_sections.get(k, "")) != normalize_section(new_sections.get(k, ""))}
    logged_targets = set()
    violations = []
    for e in log_entries:
        logged_targets.add(normalize_section(e["old_section"]))
        logged_targets.add(normalize_section(e["new_section"]))
        src = e["source_id"]
        ok = any(
            c["id"] == src and c.get("axis") == "correctness" and c.get("status", "open") == "open"
            and (not c.get("target") or normalize_section(c["target"]) in logged_targets
                 or normalize_section(e["old_section"]) in normalize_section(c["target"])
                 or normalize_section(c["target"]) in normalize_section(e["old_section"]))
            for c in correctness_ledger
        ) or any(r["flag_id"] == src or r.get("id") == src for r in rulings)
        if not ok:
            violations.append(f"{e['change_id']} cites {src} — not an open correctness "
                              f"critique for this target nor a ruling")
    for sect in changed:
        if normalize_section(sect) not in logged_targets:
            violations.append(f"undeclared change to section '{sect[:60]}'")
    return violations


def evaluate_convergence(cycle_critiques: List[Dict[str, Any]],
                         vision: str, vision_items: List[Dict[str, Any]],
                         artifact: str,
                         slot_config: Dict[str, Any],
                         fallbacks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Binding per-item intent verdict + technical verdict on correctness only ."""
    items_block = "\n".join(
        f"{it['id']}: {it['element']}"
        + (f" (purpose: {it['purpose']})" if it.get("purpose") else "")
        + (f" (effect: {it['effect']})" if it.get("effect") else "")
        for it in vision_items
    )
    correctness = [c for c in cycle_critiques if c.get("axis") == "correctness"]
    system = (
        "You are the convergence judge AND the intent-fidelity judge for a deliberation loop. "
        "You must use the Director's vision — it is authoritative over model defaults."
    )
    user = (
        f"DIRECTOR'S VISION (authoritative):\n{vision}\n\n"
        f"INTENT ITEMS:\n{items_block}\n\n"
        f"CURRENT ARTIFACT:\n{artifact}\n\n"
        f"CORRECTNESS CRITIQUES THIS CYCLE:\n"
        + ("\n".join(f"- [{c['id']}] {c['text']}" for c in correctness) or "(none)")
        + "\n\nINSTRUCTIONS:\n"
        "1) For EACH intent item output one line: "
        "`Vn: INTACT|WEAKENED|REMOVED|CONTRADICTED :: <verbatim citation from the artifact or 'none'>`. "
        "WEAKENED means the words remain but the function/purpose is hollowed out — treat it as not intact.\n"
        "2) Output `TECHNICAL: YES|NO :: reason` — YES only if a correctness critique changes "
        "scope/sequence/feasibility/correctness. Ignore taste/direction critiques; those go to the Director."
    )
    result = call_slot("judge", slot_config, build_messages(system, user, None), fallbacks)
    out: Dict[str, Any] = {"judge_raw": result.get("content") or "",
                           "item_verdicts": {}, "machine_done": False}
    if not result.get("success"):
        out["reason"] = "judge model failed"
        return out
    content = result["content"]
    for m in re.finditer(r"(V\d+)\s*:\s*(INTACT|WEAKENED|REMOVED|CONTRADICTED)\s*::?\s*(.*)",
                         content, re.IGNORECASE):
        out["item_verdicts"][m.group(1).upper()] = {
            "verdict": m.group(2).upper(), "citation": m.group(3).strip()}
    tm = re.search(r"TECHNICAL\s*:\s*(YES|NO)", content, re.IGNORECASE)
    out["machine_done"] = bool(tm and tm.group(1).upper() == "NO") or not correctness
    out["reason"] = content[:300]
    return out


def build_drift_report(run_state: Dict[str, Any]) -> str:
    """Mechanical report from logs — never LLM-summarized (D12)."""
    lines = ["# Drift report\n",
             f"Generated: {datetime.now(timezone.utc).isoformat()}Z",
             f"Exit status: {run_state.get('exit_status', 'running')}\n",
             "## Vision items\n"]
    for it in run_state.get("vision_items", []):
        v = run_state.get("item_verdicts", {}).get(it["id"], {})
        lines.append(f"- {it['id']}: {it['element'][:100]} | negotiable:{it['negotiable']} "
                     f"| verdict:{v.get('verdict', 'n/d')} | ruled:{it.get('ruled', '-')}")
    lines.append("\n## Flags (taste/reduction/contradiction)\n")
    flags = run_state.get("flags", {})
    if not flags:
        lines.append("(none)")
    for f in flags.values():
        lines.append(f"- {f['flag_id']} | {f['status']} | {f['direction']} | "
                     f"target: {f['target'][:60]} | seen x{f['count']}")
    lines.append("\n## Negative diffs (mechanical)\n")
    negs = [d for d in run_state.get("drift_log", []) if d.get("kind") != "info"]
    if not negs:
        lines.append("(none)")
    for d in negs:
        lines.append(f"- cycle {d.get('cycle')} | {d.get('severity')} | "
                     f"{d.get('kind')} | {d.get('detail', '')[:160]}")
    lines.append("\n## Change-log violations\n")
    viols = [d for d in run_state.get("drift_log", []) if d.get("kind") == "info"]
    if not viols:
        lines.append("(none)")
    for d in viols:
        lines.append(f"- cycle {d.get('cycle')} | {d.get('detail', '')[:160]}")
    lines.append("\n## Rulings\n")
    rulings = run_state.get("rulings", [])
    if not rulings:
        lines.append("(none)")
    for r in rulings:
        lines.append(f"- {r['flag_id']} :: {r['type']} :: {r['scope']} :: {r.get('note','')}")
    lines.append("\n## Residual risk\n"
                 "- Per-item verdicts are still LLM-produced (citation required but semantic).\n"
                 "- Provenance gate verifies declaration+target, not semantics — covered by "
                 "negative-diff detection and this report.\n")
    return "\n".join(lines)


def save_state(out_dir: Path, state: Dict[str, Any]) -> None:
    (out_dir / "state.json").write_text(
        json.dumps(state, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def load_state(run_dir: Path) -> Dict[str, Any]:
    return json.loads((run_dir / "state.json").read_text(encoding="utf-8"))


def build_b_prompt(base_sys: str) -> str:
    spec = base_sys + B_FORMAT_SPEC
    if os.environ.get("MW_LEDGER_CLAIMS") == "1":
        spec += CLAIMS_FORMAT_SPEC
    return spec


def detect_ai_language(text: str) -> bool:
    """Heuristic: treat structured/numbered/bulleted text or code blocks as AI-generated."""
    if not text:
        return False
    # Has markdown structure
    if re.search(r"(##\s|\*\*|```|^- |^\d+\. )", text, re.MULTILINE):
        return True
    # Has classification tags
    if any(tag in text.upper() for tag in ["ASSUMPTION", "MISSING", "UNSUPPORTED", "CONTRADICTION", "RISK"]):
        return True
    # Very long and formal
    if len(text) > 500 and text.count(".") > 5:
        return True
    return False


def integrate_external_input(external_text: str, context: str) -> str:
    """Merge external AI-like input into the context string."""
    if detect_ai_language(external_text):
        return f"{context}\n\nEXTERNAL INPUT (AI-like):\n{external_text}"
    return f"{context}\n\nUSER INPUT:\n{external_text}"


def run_explorer_phase(
    desiderata: str,
    prompt: str,
    context: str,
    config: Dict[str, Any],
    out_dir: Path,
    external_input: Optional[str] = None,
    hat_prompt: Optional[str] = None,
) -> Dict[str, Any]:
    """Run one explore cycle: caller, A, B, then integrate."""
    out_dir.mkdir(parents=True, exist_ok=True)
    enhancers = load_prompt_enhancers()
    slots = config.get("models", {})
    fallbacks = config.get("fallbacks", [])

    if external_input:
        context = integrate_external_input(external_input, context)

    # Caller creates its own version
    caller_sys = _with_hat(enhancers.get("create_proposal", "You are the calling agent. Create a proposal."), hat_prompt)
    caller_user = f"TASK: {prompt}\n\nCONTEXT:\n{context}"
    caller = call_slot("caller", slots.get("A", {}), build_messages(caller_sys, caller_user, desiderata), fallbacks)
    if not caller.get("success"):
        return {"status": "failed", "error": f"caller failed: {caller.get('error')}", "attempts": [caller]}

    # A: independent, no context
    a_sys = _with_hat(enhancers.get("create_proposal", "You are a lead senior system designer. Create an independent proposal."), hat_prompt)
    a_user = f"TASK: {prompt}"
    a = call_slot("A", slots.get("A", {}), build_messages(a_sys, a_user, desiderata), fallbacks)

    # B: critiques caller, with context + A response (structured contract)
    # Critic blinding: the critic sees neutral `Response X` labels — random per
    # run, stable within it; mapping in <run>/blind-map.json (orchestrator-side).
    blind = mw_blind.init_map(
        out_dir, ["caller", "A", "B"] + sorted(k for k in slots if k not in ("A", "B")))
    blinded_proposals = (
        f"PROPOSALS UNDER REVIEW (blinded — same task, authorship masked):\n\n"
        f"{blind['caller']}\n\n{mw_blind.scrub(caller.get('content', ''), blind)}\n\n"
        f"{blind['A']}\n\n{mw_blind.scrub(a.get('content', '') if a.get('success') else '(not available)', blind)}"
    )
    b_sys = build_b_prompt(enhancers.get("ruthless_critique", "You are a ruthless but constructive critic."))
    b_user = (
        f"TASK: {prompt}\n\n"
        f"{blinded_proposals}\n\n"
        f"CONTEXT:\n{context}"
    )
    b = call_slot("B", slots.get("B", {}), build_messages(b_sys, b_user, desiderata), fallbacks)

    # Extra critics C, D, E...: each sees the same blinded proposals + all
    # previous critiques (critics labeled by their blind labels too).
    extra_attempts = []
    extra_critics: List[Tuple[str, str]] = []
    prior_critics = (
        f"{blind.get('B', 'B')}\n\n{mw_blind.scrub(b.get('content', ''), blind)}"
        if b.get("success") else "(not available)"
    )
    for name in sorted(k for k in slots if k not in ("A", "B")):
        c_user = (
            f"TASK: {prompt}\n\n"
            f"{blinded_proposals}\n\n"
            f"PREVIOUS CRITIQUES (blinded):\n{prior_critics}\n\n"
            f"CONTEXT:\n{context}"
        )
        c = call_slot(name, slots[name], build_messages(b_sys, c_user, desiderata), fallbacks)
        extra_attempts.append(c)
        if c.get("success"):
            extra_critics.append((name, c.get("content", "")))
            prior_critics += f"\n\n--- {blind.get(name, name)} ---\n{mw_blind.scrub(c.get('content', ''), blind)}"

    # Integrate
    integrated = integrate_responses(
        caller.get("content", ""),
        a.get("content", "") if a.get("success") else "(not available)",
        b.get("content", "") if b.get("success") else "(not available)",
        slots.get("A", {}),
        fallbacks,
        desiderata,
        enhancers,
        prompt,
        hat_prompt,
        extra_critics=extra_critics,
    )

    attempts = [caller, a, b, *extra_attempts, integrated]
    write_outputs(out_dir, attempts, "explore")

    # Classify critiques; taste/reduction/contradiction go to the Director queue.
    b_content = b.get("content", "") if b.get("success") else ""
    cycle_critiques = [classify_critique(c) for c in extract_critiques(b_content)]
    for name, text in extra_critics:
        for c in extract_critiques(text):
            c["origin"] = f"critic-{name}"
            cycle_critiques.append(classify_critique(c))
    flags = [make_flag(c, 1, integrated.get("content") or "") for c in cycle_critiques
             if not (c["axis"] == "correctness" and c["direction"] == "neutral")]
    flag_path = append_flags(flags, 1)

    return {
        "status": "success" if integrated.get("success") else "failed",
        "phase": "explore",
        "final": integrated.get("content") if integrated.get("success") else None,
        "attempts": attempts,
        "open_flags": [f["flag_id"] for f in flags if f["status"] == "open"],
        "flag_file": str(flag_path) if flag_path else None,
    }


def _exit_run(out_dir: Path, run_state: Dict[str, Any], exit_status: str,
              result: Dict[str, Any]) -> Dict[str, Any]:
    """Every exit writes state.json + the mechanical drift report."""
    run_state["exit_status"] = exit_status
    save_state(out_dir, run_state)
    report = build_drift_report(run_state)
    (out_dir / "drift-report.md").write_text(report, encoding="utf-8")
    result["exit_status"] = exit_status
    result["drift_report"] = str(out_dir / "drift-report.md")
    return result


def run_plan_phase(
    desiderata: str,
    prompt: str,
    context: str,
    config: Dict[str, Any],
    out_dir: Path,
    max_cycles: int = 10,
    external_input: Optional[str] = None,
    hat_prompt: Optional[str] = None,
    vision_path: Optional[str] = None,
    vision_items_file: Optional[str] = None,
    resume_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run iterative plan refinement with intent preservation."""
    out_dir.mkdir(parents=True, exist_ok=True)
    enhancers = load_prompt_enhancers()
    slots = config.get("models", {})
    fallbacks = config.get("fallbacks", [])

    if external_input:
        context = integrate_external_input(external_input, context)

    vision = resolve_vision(desiderata, prompt, vision_path)
    rulings = load_rulings()

    # Resume state or fresh start
    if resume_dir and (resume_dir / "state.json").exists():
        prev = load_state(resume_dir)
        plan = prev.get("plan", "")
        start_cycle = prev.get("cycle", 0) + 1
        flags: Dict[str, Dict[str, Any]] = {f["flag_id"]: f for f in prev.get("flags", {}).values()}
        correctness_ledger = prev.get("correctness_ledger", [])
        drift_log = prev.get("drift_log", [])
        vision_items = prev.get("vision_items", [])
        vision_snapshot = prev.get("vision", "")
        if vision_snapshot != vision:
            drift_log.append({"cycle": start_cycle, "kind": "info", "severity": "low",
                              "detail": "vision changed since previous run — Director decision"})
    else:
        vision_items = build_vision_items(vision, vision_items_file, out_dir)
        if not vision_items:
            raise SystemExit("FATAL: zero vision items resolved — run aborted (no intent anchor)")
        plan = ""
        start_cycle = 1
        flags = {}
        correctness_ledger = []
        drift_log = []

    run_state: Dict[str, Any] = {
        "vision": vision, "vision_items": vision_items, "flags": flags,
        "correctness_ledger": correctness_ledger, "drift_log": drift_log,
        "rulings": rulings, "item_verdicts": {}, "plan": plan, "cycle": start_cycle - 1,
    }
    apply_rulings(flags, vision_items, rulings)

    all_attempts: List[Dict[str, Any]] = []

    # Initial caller plan (unless resuming with an existing one)
    if not plan:
        caller_sys = _with_hat(enhancers.get("create_plan", "You are the calling agent. Create a structured plan."), hat_prompt)
        caller = call_slot("caller", slots.get("A", {}),
                           build_messages(caller_sys, f"TASK: {prompt}\n\nCONTEXT:\n{context}", desiderata),
                           fallbacks)
        if not caller.get("success"):
            return _exit_run(out_dir, run_state, "FAILED",
                             {"status": "failed", "error": f"caller failed: {caller.get('error')}", "attempts": [caller]})
        plan = caller.get("content", "")
        all_attempts.append(caller)
        run_state["plan"] = plan

    cycles_with_open_flags = 0

    for cycle in range(start_cycle, max_cycles + 1):
        run_state["cycle"] = cycle
        cycle_dir = out_dir / f"cycle-{cycle:02d}"
        cycle_dir.mkdir(parents=True, exist_ok=True)

        # A: independent plan
        a_sys = _with_hat(enhancers.get("create_plan", "You are a lead senior system architect. Create an independent plan."), hat_prompt)
        a = call_slot("A", slots.get("A", {}), build_messages(a_sys, f"TASK: {prompt}", desiderata), fallbacks)

        # B: critique with structured contract + settled rulings injected
        settled = [f for f in flags.values() if f["status"].startswith("ruled:")]
        settled_block = ("\n\nSETTLED RULINGS (Director already decided — do not repropose):\n"
                         + "\n".join(f"- {f['flag_id']}: {f['status']} on {f['target'][:60]}"
                                     for f in settled)) if settled else ""
        b_sys = build_b_prompt(enhancers.get(
            "critique_and_counterplan",
            "You are a lead senior system architect. Critique and produce a counter-proposal."))

        # A/B arm: MW_LEDGER_ARM=ledger compresses the
        # round context — brief + rendered ledger + last position (<=15 lines).
        # Raw transcripts stay immutable on disk in BOTH arms.
        arm = os.environ.get("MW_LEDGER_ARM", "transcript")
        run_state["evidence_mode"] = arm
        # Critic blinding: role labels carry no provider identity; scrub
        # bodies so self-references can't deanonymize authorship.
        blind = mw_blind.init_map(out_dir, ["caller", "A"])
        a_full = mw_blind.scrub(a.get("content", "") if a.get("success") else "(not available)", blind)
        if arm == "ledger":
            # Cold-start fix: at cycle 1, seed the ledger by
            # retro-extracting citations from prompt+context+plan so the first
            # rendered handoff is not empty. Round>=2 entries come from claims.
            if cycle == 1 and not (out_dir / "evidence.jsonl").exists():
                _seed = cycle_dir / "ledger-seed.md"
                _seed.write_text(f"{prompt}\n\n{context}\n\n{plan}", encoding="utf-8")
                subprocess.run(
                    [sys.executable, str(Path(__file__).parent / "mw-ledger-extract.py"),
                     "--retro", str(_seed), str(out_dir), "0", "seed"],
                    capture_output=True, text=True,
                    env={**os.environ, "MW_REPO": os.getcwd()})
            a_section = "A LAST POSITION (<=15 lines):\n" + "\n".join(a_full.splitlines()[:15])
            _r = subprocess.run(
                [sys.executable, str(Path(__file__).parent / "mw-ledger.py"),
                 "render", str(out_dir / "evidence.jsonl")],
                capture_output=True, text=True)
            evidence_block = ("\n\nEVIDENCE LEDGER (preferred handoff; raw transcripts remain on disk):\n"
                              + (_r.stdout or "(ledger empty)"))
        else:
            a_section = f"INDEPENDENT PLAN:\n{a_full}"
            evidence_block = ""
        b_user = (
            f"TASK: {prompt}\n\n"
            f"CANDIDATE PLAN:\n{mw_blind.scrub(plan, blind)}\n\n"
            f"{a_section}{evidence_block}\n\n"
            f"CONTEXT:\n{context}{settled_block}"
        )
        b = call_slot("B", slots.get("B", {}), build_messages(b_sys, b_user, desiderata), fallbacks)
        all_attempts.extend([a, b])
        b_content = b.get("content", "") if b.get("success") else ""

        # Extraction + critique_count contract
        cycle_critiques = extract_critiques(b_content)
        declared = parse_critique_count(b_content)
        for i, c in enumerate(cycle_critiques, 1):
            c["id"] = f"c{cycle}-{i}"
            classify_critique(c)
        (cycle_dir / "critiques.json").write_text(
            json.dumps(cycle_critiques, indent=2, ensure_ascii=False), encoding="utf-8")

        # Claim-ledger extraction (shadow mode, env-gated).
        if os.environ.get("MW_LEDGER_CLAIMS") == "1" and b_content:
            (cycle_dir / "claims-source.md").write_text(b_content, encoding="utf-8")
            _run = subprocess.run(
                [sys.executable, str(Path(__file__).parent / "mw-ledger-extract.py"),
                 str(cycle_dir / "claims-source.md"), str(out_dir), str(cycle), "B"],
                capture_output=True, text=True)
            if _run.returncode not in (0,):
                drift_log.append({"cycle": cycle, "kind": "info", "severity": "low",
                                  "detail": f"claims extraction rc={_run.returncode}: {_run.stderr[:200]}"})

        suspect = (
            (declared is not None and declared != len(cycle_critiques))
            or (len(cycle_critiques) == 0 and not has_no_critiques_marker(b_content))
            or (declared == 0 and not has_no_critiques_marker(b_content))
        )
        if suspect:
            (cycle_dir / "extraction-suspect.md").write_text(
                f"declared: {declared}\nextracted: {len(cycle_critiques)}\n\nRAW B OUTPUT:\n{b_content}",
                encoding="utf-8")
            write_outputs(cycle_dir, [a, b], "plan")
            append_flags([make_flag({"text": f"EXTRACTION_SUSPECT: declared={declared} "
                                           f"extracted={len(cycle_critiques)} — raw B in "
                                           f"{cycle_dir}/extraction-suspect.md",
                                     "axis": "taste", "direction": "contradiction",
                                     "target": "(extraction)"}, cycle, plan)], cycle)
            drift_log.append({"cycle": cycle, "kind": "info", "severity": "high",
                              "detail": f"EXTRACTION_SUSPECT: declared={declared} extracted={len(cycle_critiques)}"})
            return _exit_run(out_dir, run_state, "EXTRACTION_SUSPECT",
                             {"status": "success", "phase": "plan", "cycles": cycle,
                              "converged": False, "final": plan,
                              "residual_critiques": [c["text"] for c in cycle_critiques],
                              "attempts": all_attempts})

        # Classify → correctness ledger vs Director flags
        for c in cycle_critiques:
            if c["axis"] == "correctness" and c["direction"] == "neutral":
                if not any(l["id"] == c["id"] for l in correctness_ledger):
                    c["status"] = "open"
                    correctness_ledger.append(c)
            else:
                flag = make_flag(c, cycle, plan)
                if flag["flag_id"] in flags:
                    flags[flag["flag_id"]]["count"] += 1
                else:
                    flags[flag["flag_id"]] = flag
        append_flags([f for f in flags.values() if f["status"] == "open"], cycle)

        # Judge: binding per-item verdicts + technical verdict
        conv = evaluate_convergence(cycle_critiques, vision, vision_items, plan,
                                    slots.get("B", {}), fallbacks)
        run_state["item_verdicts"] = conv.get("item_verdicts", {})
        for it in vision_items:
            v = run_state["item_verdicts"].get(it["id"], {})
            if v.get("verdict") in ("WEAKENED", "REMOVED", "CONTRADICTED") and not it.get("ruled"):
                flag = make_flag({"text": f"intent item {it['id']} verdict {v['verdict']}: "
                                          f"{v.get('citation','')[:200]} — {it['element'][:120]}",
                                  "axis": "taste",
                                  "direction": "contradiction" if v["verdict"] == "CONTRADICTED" else "reduction",
                                  "target": it["element"][:80]}, cycle, plan)
                if flag["flag_id"] in flags:
                    flags[flag["flag_id"]]["count"] += 1
                else:
                    flags[flag["flag_id"]] = flag
                    append_flags([flag], cycle)

        open_flags = [f for f in flags.values() if f["status"] == "open"]
        cycles_with_open_flags = cycles_with_open_flags + 1 if open_flags else 0
        machine_done = conv.get("machine_done", False)
        intent_pending = bool(open_flags)

        write_outputs(cycle_dir, [a, b], "plan")
        (cycle_dir / "convergence.txt").write_text(
            f"machine_done: {machine_done}\nintent_pending: {intent_pending}\n"
            f"open_flags: {len(open_flags)}\njudge: {conv.get('reason', '')}", encoding="utf-8")

        if machine_done and not intent_pending:
            return _exit_run(out_dir, run_state, "CONVERGED",
                             {"status": "success", "phase": "plan", "cycles": cycle,
                              "converged": True, "final": plan,
                              "residual_critiques": [], "attempts": all_attempts})

        if intent_pending and (machine_done or len(open_flags) > MAX_OPEN_FLAGS
                               or cycles_with_open_flags > MAX_FLAG_CYCLES
                               or cycle == max_cycles):
            append_flags(open_flags, cycle)
            return _exit_run(out_dir, run_state, "AWAIT_DIRECTOR",
                             {"status": "await_director", "phase": "plan", "cycles": cycle,
                              "converged": False, "final": plan,
                              "open_flags": [f["flag_id"] for f in open_flags],
                              "residual_critiques": [c["text"] for c in correctness_ledger if c.get("status") == "open"],
                              "attempts": all_attempts})

        if cycle == max_cycles:
            break

        # Caller refines — frozen sections + mandatory change-log
        frozen = [f for f in open_flags]
        frozen_block = ""
        if frozen:
            frozen_block = ("\n\nFROZEN SECTIONS (pending Director ruling — you must NOT "
                            "modify, rename, merge or split their content):\n"
                            + "\n".join(f"- {f['target']} [flag {f['flag_id']}]" for f in frozen))
        refine_sys = _with_hat(enhancers.get("create_plan", "You are the calling agent. Refine the plan."), hat_prompt)
        refine_user = (
            f"TASK: {prompt}\n\n"
            f"CURRENT PLAN:\n{plan}\n\n"
            f"CRITICISM:\n{b_content}\n\n"
            f"INDEPENDENT PLAN:\n{a.get('content', '') if a.get('success') else '(not available)'}\n\n"
            f"{frozen_block}\n\n"
            "Produce a revised plan that addresses the important correctness critiques. "
            "Keep the same structure. Do NOT apply critiques flagged as Director-pending.\n\n"
            "After the plan, output a `## CHANGE-LOG` section with one line per changed section:\n"
            "chg-N :: <critique_id|ruling_id> :: <old_section[ -> new_section]>\n"
            "Every section whose body differs must be listed with the critique or ruling "
            "that justifies it."
        )
        refined = call_slot("caller", slots.get("A", {}),
                            build_messages(refine_sys, refine_user, desiderata), fallbacks)
        all_attempts.append(refined)
        if not refined.get("success"):
            return _exit_run(out_dir, run_state, "FAILED",
                             {"status": "failed", "error": f"refine failed at cycle {cycle}: {refined.get('error')}",
                              "attempts": all_attempts})
        new_plan = refined.get("content", "")
        log_entries = parse_change_log(new_plan)
        new_plan = strip_change_log(new_plan)

        # Provenance gate  + freeze validator  + negative diffs
        prev_sections = section_bodies(plan)
        violations = validate_change_log(new_plan, prev_sections, log_entries,
                                         correctness_ledger, rulings)
        diffs = negative_diffs(prev_sections, section_bodies(new_plan))
        for d in diffs:
            d["cycle"] = cycle
            drift_log.append(d)
        new_sections = section_bodies(new_plan)
        for f in open_flags:
            if f.get("body_hash") is None:
                continue
            cur = new_sections.get(f["target"])
            if cur is None or hashlib.sha1(normalize_section(cur).encode()).hexdigest() != f["body_hash"]:
                f["status"] = "open:TAMPERED"
                drift_log.append({"cycle": cycle, "kind": "info", "severity": "high",
                                  "detail": f"TAMPERED: frozen section '{f['target'][:60]}' changed while flag {f['flag_id']} open"})
        # High-severity negative diffs → Director flags regardless of axis
        for d in diffs:
            if d["severity"] == "high":
                flag = make_flag({"text": f"mechanical negative-diff: {d['detail']}",
                                  "axis": "taste", "direction": "reduction",
                                  "target": d["section"]}, cycle, plan)
                if flag["flag_id"] in flags:
                    flags[flag["flag_id"]]["count"] += 1
                else:
                    flags[flag["flag_id"]] = flag
        if violations:
            for v in violations:
                drift_log.append({"cycle": cycle, "kind": "info", "severity": "high",
                                  "detail": f"provenance violation: {v}"})
                flag = make_flag({"text": f"undeclared/unjustified change: {v}",
                                  "axis": "taste", "direction": "contradiction",
                                  "target": "(artifact)"}, cycle, plan)
                if flag["flag_id"] not in flags:
                    flags[flag["flag_id"]] = flag
            # Gate: unprovenanced changes do not enter the artifact.
            drift_log.append({"cycle": cycle, "kind": "info", "severity": "high",
                              "detail": "refined plan REJECTED by provenance gate — previous plan kept"})
        else:
            for e in log_entries:
                for c in correctness_ledger:
                    if c["id"] == e["source_id"]:
                        c["status"] = "resolved"
            plan = new_plan
            run_state["plan"] = plan
        save_state(out_dir, run_state)

    return _exit_run(out_dir, run_state,
                     "AWAIT_DIRECTOR" if any(f["status"].startswith("open") for f in flags.values()) else "MAX_CYCLES",
                     {"status": "await_director", "phase": "plan", "cycles": max_cycles,
                      "converged": False, "final": plan,
                      "residual_critiques": [c["text"] for c in correctness_ledger if c.get("status") == "open"],
                      "attempts": all_attempts})


def write_outputs(out_dir: Path, attempts: List[Dict[str, Any]], phase: str) -> None:
    """Write per-slot response files and metadata."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for attempt in attempts:
        slot = attempt.get("slot", "unknown")
        suffix = "_final" if slot == "caller" and attempt.get("success") else ""
        (out_dir / f"{slot}{suffix}.md").write_text(
            attempt.get("content") or f"ERROR: {attempt.get('error')}",
            encoding="utf-8",
        )

    metadata = {
        "phase": phase,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "attempts": [
            {
                "slot": a.get("slot"),
                "provider": a.get("provider"),
                "model": a.get("model"),
                "status": "success" if a.get("success") else "failed",
                "error": a.get("error"),
                "is_fallback": a.get("is_fallback"),
                "timestamp": a.get("timestamp"),
            }
            for a in attempts
        ],
    }
    (out_dir / "metadata.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")


def load_config(path: str) -> Dict[str, Any]:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Iterative multi-AI deliberation.")
    parser.add_argument("--phase", choices=["explore", "plan"])
    parser.add_argument("--desiderata", default=".mw/desiderata.md", help="Path to FROZEN desiderata")
    parser.add_argument("--vision", default=None, help="Optional extra vision file (additive; never replaces FROZEN)")
    parser.add_argument("--vision-items", default=None, help="Director-declared vision items file")
    parser.add_argument("--resume", default=None, help="Run dir with state.json to resume after rulings")
    parser.add_argument("--ruling", nargs=3, metavar=("FLAG_ID", "TYPE", "SCOPE"),
                        help="Record a Director ruling: --ruling F-xxx REJECT_CRITIQUE run --note '...'")
    parser.add_argument("--note", default="", help="Note for --ruling")
    prompt_group = parser.add_mutually_exclusive_group()
    prompt_group.add_argument("--prompt", help="User prompt")
    prompt_group.add_argument("--prompt-file", help="Path to file containing user prompt")
    parser.add_argument("--context", default="", help="Extra context")
    parser.add_argument("--context-file", default=None, help="Path to file containing context")
    parser.add_argument("--external-input", default=None, help="External AI-like or user input")
    parser.add_argument("--config", default=".mw/deliberation-config-planner.yaml", help="Slot config")
    parser.add_argument("--max-cycles", type=int, default=10, help="Max plan refinement cycles")
    parser.add_argument("--out", default=".mw/runs/iterative-deliberation", help="Output directory")
    parser.add_argument("--hat", default=None, help="Named professional hat to append to base enhancer")
    parser.add_argument("--auto-hat", action="store_true", help="Automatically select a hat from the prompt")
    args = parser.parse_args()
    if args.ruling:
        flag_id, ruling_type, scope = args.ruling
        add_ruling(flag_id, ruling_type, scope, args.note)
        print(f"Ruling recorded: {flag_id} :: {ruling_type} :: {scope}", file=sys.stderr)
        sys.exit(0)
    if not args.phase:
        parser.error("--phase is required unless --ruling is used")
    if not args.prompt and not args.prompt_file and not args.resume:
        parser.error("--prompt/--prompt-file is required unless --resume is used")
    if args.prompt_file:
        args.prompt = Path(args.prompt_file).read_text(encoding="utf-8").strip()
    if args.context_file:
        args.context = Path(args.context_file).read_text(encoding="utf-8").strip()
    return args


def main() -> None:
    args = parse_args()
    desiderata = load_desiderata(args.desiderata)
    if desiderata is None:
        print("Desiderata not found or not FROZEN", file=sys.stderr)
        sys.exit(2)
    config = load_config(args.config)
    out_dir = Path(args.out)
    hat_prompt = resolve_hat(args)

    resume_dir = Path(args.resume) if args.resume else None
    if resume_dir and not args.prompt:
        args.prompt = "(resumed run — see state.json)"
    if resume_dir and args.out == ".mw/runs/iterative-deliberation":
        out_dir = resume_dir

    if args.phase == "explore":
        result = run_explorer_phase(desiderata, args.prompt, args.context, config, out_dir, args.external_input, hat_prompt)
    else:
        result = run_plan_phase(desiderata, args.prompt, args.context, config, out_dir,
                                args.max_cycles, args.external_input, hat_prompt,
                                vision_path=args.vision, vision_items_file=args.vision_items,
                                resume_dir=resume_dir)

    final = result.get("final")
    if final:
        (out_dir / "final.md").write_text(final, encoding="utf-8")
        print(final)
    else:
        print(result.get("error", "unknown error"), file=sys.stderr)
        sys.exit(1)

    print(f"\n\nIterative deliberation complete: {out_dir}", file=sys.stderr)
    print(f"Cycles: {result.get('cycles', 1)} | Converged: {result.get('converged', True)}", file=sys.stderr)
    if result.get("residual_critiques"):
        print(f"Residual critiques: {len(result['residual_critiques'])}", file=sys.stderr)


if __name__ == "__main__":
    main()
