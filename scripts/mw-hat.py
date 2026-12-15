#!/usr/bin/env python3
"""Hat selector for Mind Weaver.

Parses `.mw/prompt-enhancers.md` and selects the best professional hat for a question.
"""
import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_HATS_PATH = ".mw/prompt-enhancers.md"
MISS_LOG = ".mw/log/hat-misses.log"


def _normalize(text: str) -> str:
    return re.sub(r"[^\w\s]", " ", text.lower())


def _word_set(text: str) -> set:
    return set(_normalize(text).split())


def load_hats(path: str = DEFAULT_HATS_PATH) -> list[dict]:
    """Load direct-answer hats from the prompt enhancers file."""
    text = Path(path).read_text(encoding="utf-8")
    # Find the Direct-answer hats section to the end of the file
    section_match = re.search(r"## Direct-answer hats\n(.*)", text, re.DOTALL)
    if not section_match:
        return []
    section = section_match.group(1)
    hats = []
    # Each hat is a ## `name` — ... heading in the section
    for m in re.finditer(
        r"^## `([^`]+)` — .+?\n(.*?)\n?(?=^## `[^`]+` — |\Z)",
        section,
        re.DOTALL | re.MULTILINE,
    ):
        name = m.group(1)
        body = m.group(2)
        # Keywords
        kw_match = re.search(r"\*\*Keywords:\*\*\s*(.+)", body)
        keywords = []
        if kw_match:
            keywords = [k.strip().lower() for k in kw_match.group(1).split(",")]
        # Prompt block
        prompt_match = re.search(r"```\n(.*?)```", body, re.DOTALL)
        prompt = prompt_match.group(1).strip() if prompt_match else ""
        hats.append({"name": name, "keywords": keywords, "prompt": prompt})
    return hats


def _score(question: str, keywords: list[str]) -> int:
    q = _normalize(question)
    q_words = _word_set(question)
    score = 0
    for kw in keywords:
        kw = kw.strip()
        if not kw:
            continue
        if " " in kw:
            if kw in q:
                score += 2  # phrases are stronger
        else:
            if kw in q_words:
                score += 1
    return score


def select_hat(question: str, available_hats: list[dict], auto: bool = False) -> str | None:
    """Return the best hat name for the question, or None if no match."""
    if not auto or not available_hats:
        return None
    best = max(
        (
            (h["name"], _score(question, h["keywords"]), -index)
            for index, h in enumerate(available_hats)
        ),
        key=lambda item: (item[1], item[2]),
    )
    if best[1] <= 0:
        return None
    return best[0]


def get_hat_prompt(name: str, available_hats: list[dict]) -> str | None:
    for h in available_hats:
        if h["name"] == name:
            return h["prompt"]
    # Allow short/partial matches (e.g. "ui" -> ui_developer)
    for h in available_hats:
        if name in h["name"]:
            return h["prompt"]
    return None


def log_miss(question: str, path: str = MISS_LOG) -> None:
    """Append a non-matching question to the misses log."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).isoformat()
    line = f"{ts} | {question.replace(chr(10), ' ').strip()}"
    with p.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def main():
    parser = argparse.ArgumentParser(description="Select or list professional hats.")
    parser.add_argument("--question", help="Question to match")
    parser.add_argument("--auto", action="store_true", help="Use keyword matching")
    parser.add_argument("--list", action="store_true", help="List available hats")
    parser.add_argument("--hat", help="Return prompt for a specific hat")
    parser.add_argument("--hats-file", default=DEFAULT_HATS_PATH)
    parser.add_argument("--log-misses", action="store_true", help="Log questions with no matching hat")
    args = parser.parse_args()

    hats = load_hats(args.hats_file)
    if args.list:
        for h in hats:
            print(h["name"])
        return
    if args.hat:
        prompt = get_hat_prompt(args.hat, hats)
        if prompt is None:
            print(f"Hat '{args.hat}' not found.", file=sys.stderr)
            sys.exit(1)
        print(prompt)
        return
    if args.question:
        name = select_hat(args.question, hats, auto=args.auto)
        if name:
            print(name)
        else:
            print("")
            if args.log_misses:
                log_miss(args.question)
        return
    parser.print_help()


if __name__ == "__main__":
    main()
