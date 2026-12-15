#!/usr/bin/env python3
"""Validate execution graph and task package files against Mind Weaver schemas."""

import argparse
import os
import sys
from pathlib import Path

import yaml


def load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def type_matches(value, expected):
    if expected == "string":
        return isinstance(value, str)
    if expected in {"float", "number"}:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected in {"bool", "boolean"}:
        return isinstance(value, bool)
    if expected == "list":
        return isinstance(value, list)
    if expected == "dict":
        return isinstance(value, dict)
    return True


def validate_node(data, schema, path="root"):
    errors = []

    if isinstance(schema, dict):
        required = schema.get("required", False)
        if required and data is None:
            return [f"{path}: missing required value"]

        expected_type = schema.get("type")
        if data is not None and expected_type and not type_matches(data, expected_type):
            errors.append(f"{path}: expected {expected_type}, got {type(data).__name__}")

        if data is not None and "enum" in schema and data not in schema["enum"]:
            errors.append(f"{path}: expected one of {schema['enum']}, got {data!r}")

        if data is not None and expected_type == "list" and isinstance(data, list):
            item_schema = schema.get("item_type")
            if item_schema == "string":
                for i, item in enumerate(data):
                    if not isinstance(item, str):
                        errors.append(f"{path}[{i}]: expected string, got {type(item).__name__}")
            elif item_schema == "dict" and isinstance(item_schema, str):
                pass
            item_fields = schema.get("fields")
            if item_fields:
                for i, item in enumerate(data):
                    if not isinstance(item, dict):
                        errors.append(f"{path}[{i}]: expected dict, got {type(item).__name__}")
                    else:
                        errors.extend(validate_object(item, item_fields, f"{path}[{i}]"))

        if data is not None and expected_type == "dict" and isinstance(data, dict):
            fields = schema.get("fields", {})
            errors.extend(validate_object(data, fields, path))

    return errors


def validate_object(obj, fields, path="root"):
    errors = []

    if not isinstance(obj, dict):
        return [f"{path}: expected dict, got {type(obj).__name__}"]

    for name, sub_schema in fields.items():
        required = sub_schema.get("required", False)
        if required and name not in obj:
            errors.append(f"{path}.{name}: missing required field")
            continue

        value = obj.get(name)
        if value is not None:
            errors.extend(validate_node(value, sub_schema, f"{path}.{name}"))

    return errors


def validate_routing_profile(value, routing_dir, path="root.routing_profile"):
    if not isinstance(value, str):
        return []
    profile_path = Path(routing_dir) / "profiles" / f"{value}.yaml"
    if not profile_path.exists():
        return [f"{path}: routing profile '{value}' not found in {routing_dir}/profiles"]
    return []


def validate_file(file_path, schema_path, root_key=None, routing_dir=Path(".mw/routing")):
    data = load_yaml(file_path)
    if not isinstance(data, dict):
        return [f"{file_path}: expected YAML dict at root"]

    if root_key:
        if root_key not in data:
            return [f"{file_path}: missing root key '{root_key}'"]
        data = data[root_key]

    schema = load_yaml(schema_path)
    errors = validate_object(data, schema.get("fields", {}), "root")

    if root_key == "task_package":
        routing = data.get("routing_profile")
        if routing is not None:
            errors.extend(validate_routing_profile(routing, routing_dir, "root.routing_profile"))

    if root_key == "execution_graph":
        for i, tp in enumerate(data.get("task_packages", [])):
            routing = tp.get("routing_profile")
            if routing is not None:
                errors.extend(
                    validate_routing_profile(routing, routing_dir, f"root.task_packages[{i}].routing_profile")
                )

    return errors


def main():
    parser = argparse.ArgumentParser(description="Validate execution graph or task package")
    parser.add_argument("file", help="YAML file to validate")
    parser.add_argument(
        "--type",
        choices=["execution_graph", "task_package", "job_package"],
        required=True,
        help="Schema type to validate against",
    )
    args = parser.parse_args()

    here = Path(__file__).parent
    schema_path = here / "schemas" / f"{args.type}.schema.yaml"
    routing_dir = here.parent / ".mw" / "routing"

    root_key = None if args.type == "job_package" else args.type
    errors = validate_file(args.file, schema_path, root_key=root_key, routing_dir=routing_dir)
    if errors:
        for err in errors:
            print(f"[FAIL] {err}")
        return 1

    print(f"[OK] {args.file} is valid against {schema_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
