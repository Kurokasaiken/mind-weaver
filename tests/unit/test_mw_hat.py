import sys
from pathlib import Path

REPO = Path(__file__).parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import importlib.util

spec = importlib.util.spec_from_file_location("mw_hat", REPO / "scripts" / "mw-hat.py")
mw_hat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mw_hat)


def hats():
    return [
        {"name": "first", "keywords": ["architecture"], "prompt": "one"},
        {"name": "second", "keywords": ["architecture"], "prompt": "two"},
    ]


def test_tie_prefers_catalog_order():
    assert mw_hat.select_hat("architecture trade-off", hats(), auto=True) == "first"


def test_no_keyword_match_returns_none():
    assert mw_hat.select_hat("unrelated question", hats(), auto=True) is None


def test_public_prompt_enhancers_are_parseable():
    parsed = mw_hat.load_hats(str(REPO / ".mw" / "prompt-enhancers.md"))
    names = {h["name"] for h in parsed}
    assert {"system_design", "objective_critic"}.issubset(names)
    assert all(h["prompt"] for h in parsed)
