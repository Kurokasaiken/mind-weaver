import importlib.util
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("model_match", ROOT / "scripts" / "model-match.py")
model_match = importlib.util.module_from_spec(spec)
spec.loader.exec_module(model_match)


def write_catalog(tmp_path, endpoints):
    catalog = tmp_path / "catalog"
    routing = tmp_path / "routing"
    (catalog / "endpoints").mkdir(parents=True)
    (routing / "profiles").mkdir(parents=True)
    (catalog / "INDEX.md").write_text("---\ncatalog_version: 7\n---\n", encoding="utf-8")
    for endpoint in endpoints:
        name = endpoint["endpoint_id"] + ".yaml"
        (catalog / "endpoints" / name).write_text(yaml.safe_dump(endpoint), encoding="utf-8")
    (routing / "profiles" / "explore.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "explore",
                "requirements": {"min_context": 1000, "internal_allowed": False},
                "transports": ["api", "web"],
                "preferences": ["direct_source", "low_cost"],
                "tie_break": [{"endpoint_id": "alphabetical"}],
            }
        ),
        encoding="utf-8",
    )
    return catalog, routing


def endpoint(endpoint_id, provider="p", status="active", source="direct", transport="api"):
    return {
        "endpoint_id": endpoint_id,
        "provider": provider,
        "model_id": endpoint_id,
        "transports": [transport],
        "facts": {
            "context": 2000,
            "cost_input_per_m": None,
            "cost_output_per_m": None,
            "source": source,
            "internal_allowed": False,
            "status": status,
        },
        "observations": {"avg_latency_ms": None},
    }


def test_deprecated_endpoint_is_not_selected(tmp_path):
    catalog, routing = write_catalog(
        tmp_path,
        [
            endpoint("aaa-deprecated", status="deprecated"),
            endpoint("zzz-active", status="active"),
        ],
    )
    result = model_match.resolve_endpoint("explore", catalog, routing)
    assert result["selected"]["endpoint_id"] == "zzz-active"
    assert result["routing"]["catalog_version"] == 7


def test_api_transport_is_preserved_in_selection(tmp_path):
    catalog, routing = write_catalog(tmp_path, [endpoint("api-model", transport="api")])
    result = model_match.resolve_endpoint("explore", catalog, routing)
    assert result["selected"]["transport"] == "api"


def test_direct_source_preference_beats_alphabetical_tiebreak(tmp_path):
    catalog, routing = write_catalog(
        tmp_path,
        [
            endpoint("aaa-aggregated", source="openrouter-aggregated"),
            endpoint("zzz-direct", source="direct"),
        ],
    )
    result = model_match.resolve_endpoint("explore", catalog, routing)
    assert result["selected"]["endpoint_id"] == "zzz-direct"


def test_explicit_transport_filter_excludes_non_matching_endpoint(tmp_path):
    catalog, routing = write_catalog(tmp_path, [endpoint("web-only", transport="web")])
    result = model_match.resolve_endpoint("explore", catalog, routing, transport="api")
    assert result["selected"] is None
    assert "transport" in result["why"][0]


def test_preferred_api_transport_is_selected_before_web(tmp_path):
    catalog, routing = write_catalog(
        tmp_path,
        [
            endpoint("web-model", transport="web"),
            endpoint("api-model", transport="api"),
        ],
    )
    result = model_match.resolve_endpoint("explore", catalog, routing)
    assert result["selected"]["endpoint_id"] == "api-model"
    assert result["selected"]["transport"] == "api"
