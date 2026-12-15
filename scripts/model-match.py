#!/usr/bin/env python3
"""Data-driven matcher that resolves a routing_profile to a concrete endpoint."""

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import yaml


def load_frontmatter(path: Path) -> Tuple[Dict[str, Any], str]:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)---\n", text, re.DOTALL)
    if not m:
        return {}, text
    return yaml.safe_load(m.group(1)) or {}, text[m.end():]


def load_catalog_index(catalog_dir: Path) -> Dict[str, Any]:
    index_path = catalog_dir / "INDEX.md"
    if not index_path.exists():
        return {"catalog_version": 0, "generated_at": None}
    front, _ = load_frontmatter(index_path)
    return front


def load_endpoints(catalog_dir: Path) -> List[Dict[str, Any]]:
    endpoints_dir = catalog_dir / "endpoints"
    endpoints = []
    for p in sorted(endpoints_dir.glob("*.yaml")):
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
        if data:
            endpoints.append(data)
    return endpoints


def load_profile(routing_dir: Path, profile_id: str) -> Dict[str, Any]:
    profile_path = routing_dir / "profiles" / f"{profile_id}.yaml"
    if not profile_path.exists():
        raise ValueError(f"Unknown routing profile: {profile_id}")
    return yaml.safe_load(profile_path.read_text(encoding="utf-8"))



def _satisfies(endpoint: Dict[str, Any], requirements: Dict[str, Any]) -> Tuple[bool, List[str]]:
    facts = endpoint.get("facts", {})
    why = []

    if "min_context" in requirements:
        context = facts.get("context") or 0
        if context < requirements["min_context"]:
            return False, []
        why.append(f"context {context} >= {requirements['min_context']}")

    if "max_cost" in requirements:
        cost = facts.get("cost_input_per_m")
        if cost is None:
            cost = math.inf
        if cost > requirements["max_cost"]:
            return False, []
        why.append(f"cost {cost} <= {requirements['max_cost']}")

    # internal_allowed: true means the task has internal data, so endpoint must be internal-safe
    if requirements.get("internal_allowed") is True:
        if not facts.get("internal_allowed"):
            return False, []
        why.append("endpoint is internal-safe")
    else:
        why.append("not an internal task")

    for key in ["reasoning", "tool_calling", "json_mode"]:
        if key in requirements:
            if facts.get(key) != requirements[key]:
                return False, []
            why.append(f"{key}={requirements[key]}")

    return True, why


def _preference_key(endpoint: Dict[str, Any], preference: str):
    facts = endpoint.get("facts", {})
    observations = endpoint.get("observations", {})

    if preference == "direct_source":
        return 0 if facts.get("source") == "direct" else 1
    if preference == "low_cost":
        c_in = facts.get("cost_input_per_m")
        c_out = facts.get("cost_output_per_m")
        return (
            c_in if c_in is not None else math.inf,
            c_out if c_out is not None else math.inf,
        )
    if preference == "low_output_cost":
        c = facts.get("cost_output_per_m")
        return c if c is not None else math.inf
    if preference == "low_latency":
        return observations.get("avg_latency_ms") if observations.get("avg_latency_ms") is not None else math.inf
    if preference == "high_context":
        return -facts.get("context", 0)
    return 0


def _preference_reverse(preference: str) -> bool:
    if preference.startswith("high_"):
        return True
    return False


def _tie_break_key(endpoint: Dict[str, Any], tie: Dict[str, str]):
    key, value = next(iter(tie.items()))
    if key == "endpoint_id" and value == "alphabetical":
        return endpoint.get("endpoint_id", "")
    return ""



def resolve_endpoint(
    routing_profile: str,
    catalog_dir: Path = Path(".mw/catalog"),
    routing_dir: Path = Path(".mw/routing"),
    transport: str | None = None,
    preferred_transports: List[str] | None = None,
) -> Dict[str, Any]:
    profile = load_profile(routing_dir, routing_profile)
    endpoints = load_endpoints(catalog_dir)
    catalog_index = load_catalog_index(catalog_dir)

    candidates = []
    for endpoint in endpoints:
        # Deprecated and experimental endpoints remain in the catalog as
        # evidence/inventory, but they are not automatic routing targets.
        if endpoint.get("facts", {}).get("status", "active") != "active":
            continue
        ok, why = _satisfies(endpoint, profile.get("requirements", {}))
        if not ok:
            continue
        candidates.append({"endpoint": endpoint, "why": why})

    if not candidates:
        return {
            "selected": None,
            "routing": {"profile": routing_profile, "catalog_version": catalog_index.get("catalog_version", 0)},
            "why": ["no endpoint matches the routing profile requirements"],
            "alternatives": [],
        }

    # Apply transport filter or fallback.
    transport_filter: List[str] = []
    active_transport = transport
    if transport is not None:
        candidates = [c for c in candidates if transport in c["endpoint"].get("transports", ["api"])]
        transport_filter = [f"transport {transport} required"]
        if not candidates:
            return {
                "selected": None,
                "routing": {"profile": routing_profile, "catalog_version": catalog_index.get("catalog_version", 0)},
                "why": [f"no endpoint supports transport {transport}"],
                "alternatives": [],
            }
    elif preferred_transports or profile.get("transports"):
        ordered = preferred_transports or profile.get("transports", [])
        chosen = []
        for t in ordered:
            chosen = [c for c in candidates if t in c["endpoint"].get("transports", ["api"])]
            if chosen:
                active_transport = t
                break
        if chosen:
            candidates = chosen
            transport_filter = [f"transport fallback to {active_transport}"]
        else:
            return {
                "selected": None,
                "routing": {"profile": routing_profile, "catalog_version": catalog_index.get("catalog_version", 0)},
                "why": [f"no endpoint supports any of the transports {ordered}"],
                "alternatives": [],
            }

    preferences = profile.get("preferences", [])
    tie_breaks = profile.get("tie_break", [])

    # Apply tie-breakers (least significant) first, then preferences.
    # The last stable sort in the preferences loop is the most significant.
    for tie in reversed(tie_breaks):
        if isinstance(tie, dict):
            candidates.sort(
                key=lambda c: _tie_break_key(c["endpoint"], tie),
            )

    # Stable sort from least significant preference to most significant
    for pref in reversed(preferences):
        reverse = _preference_reverse(pref)
        candidates.sort(
            key=lambda c: _preference_key(c["endpoint"], pref),
            reverse=reverse,
        )

    winner = candidates[0]
    selected = winner["endpoint"]
    alternatives = [
        {
            "endpoint_id": c["endpoint"].get("endpoint_id"),
            "reason": "matches requirements",
        }
        for c in candidates[1:4]
    ]

    why = winner["why"][:] + transport_filter
    for pref in preferences:
        val = _preference_key(selected, pref)
        if pref == "direct_source":
            source = selected.get("facts", {}).get("source", "unknown")
            why.append(f"source is {source}")
        elif pref == "low_cost":
            cost = selected.get("facts", {}).get("cost_input_per_m")
            why.append(f"lowest input cost among matching endpoints: {cost}")
        elif pref == "low_latency":
            lat = selected.get("observations", {}).get("avg_latency_ms")
            why.append(f"lowest observed latency: {lat}")

    if active_transport is None:
        active_transport = selected.get("transports", ["api"])[0]
    return {
        "selected": {
            "endpoint_id": selected.get("endpoint_id"),
            "provider": selected.get("provider"),
            "model_id": selected.get("model_id"),
            "transport": active_transport,
        },
        "routing": {
            "profile": routing_profile,
            "catalog_version": catalog_index.get("catalog_version", 0),
        },
        "why": why,
        "alternatives": alternatives,
    }


def main():
    parser = argparse.ArgumentParser(description="Resolve a routing profile to a concrete endpoint.")
    parser.add_argument("--profile", required=True, help="Routing profile ID")
    parser.add_argument("--catalog", default=".mw/catalog", help="Catalog directory")
    parser.add_argument("--routing", default=".mw/routing", help="Routing directory")
    parser.add_argument("--transport", default=None, help="Filter endpoints by transport (api, web, ...)")
    parser.add_argument("--json", action="store_true", help="Output as JSON")
    args = parser.parse_args()

    result = resolve_endpoint(
        args.profile,
        Path(args.catalog),
        Path(args.routing),
        transport=args.transport,
    )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(yaml.safe_dump(result, sort_keys=False))


if __name__ == "__main__":
    main()
