#!/usr/bin/env python3
"""Resolve routing_profile for each task package in an execution graph."""

import argparse
import importlib.util
import sys
from pathlib import Path

import yaml


def load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def save_yaml(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True)


def import_model_match():
    here = Path(__file__).parent
    spec = importlib.util.spec_from_file_location(
        "model_match", str(here / "model-match.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def resolve_execution_graph(input_path, output_path, catalog_dir, routing_dir):
    model_match = import_model_match()
    data = load_yaml(input_path)
    if not isinstance(data, dict) or "execution_graph" not in data:
        raise ValueError("input must contain root 'execution_graph' key")

    graph = data["execution_graph"]
    task_packages = graph.get("task_packages", [])
    if not task_packages:
        raise ValueError("execution_graph contains no task_packages")

    resolved_packages = []
    for tp in task_packages:
        profile = tp.get("routing_profile", "explore")
        try:
            resolution = model_match.resolve_endpoint(profile, catalog_dir, routing_dir)
        except ValueError as exc:
            resolution = {
                "selected": None,
                "routing": {"profile": profile, "catalog_version": 0},
                "why": [str(exc)],
                "alternatives": [],
            }
        selected = resolution.get("selected") or {}

        resolved_packages.append({
            "task_id": tp.get("id"),
            "routing_profile": profile,
            "endpoint_id": selected.get("endpoint_id"),
            "provider": selected.get("provider"),
            "model_id": selected.get("model_id"),
            "transport": selected.get("transport"),
            "catalog_version": resolution.get("routing", {}).get("catalog_version"),
            "why": resolution.get("why", []),
        })

    output = {
        "resolved_execution_graph": {
            "source_execution_graph": str(input_path),
            "catalog_version": resolution.get("routing", {}).get("catalog_version"),
            "task_packages": resolved_packages,
        }
    }
    save_yaml(output_path, output)
    return resolved_packages


def main():
    parser = argparse.ArgumentParser(
        description="Resolve routing_profile for each task package in an execution graph"
    )
    parser.add_argument("input", help="execution_graph.yaml")
    parser.add_argument("--output", default="resolved_execution_graph.yaml", help="output file")
    parser.add_argument("--catalog", default=".mw/catalog", help="catalog directory")
    parser.add_argument("--routing", default=".mw/routing", help="routing directory")
    args = parser.parse_args()

    resolve_execution_graph(
        Path(args.input),
        Path(args.output),
        Path(args.catalog),
        Path(args.routing),
    )
    print(f"[OK] resolved execution graph written to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
