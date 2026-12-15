# AI Endpoint Catalog — Schema v1 (Public Sample)

## Purpose

`.mw/catalog/` contains non-secret external-endpoint metadata: providers and
endpoints (`provider × model`). It is separate from `.mw/routing/`, which
contains routing policy.

The catalog in this repository is intentionally small and illustrative. It is
sufficient to exercise the matcher and orchestration demos, but it is **not**
an authoritative provider capability/pricing database. In a real deployment,
the operator must validate facts, costs, limits, privacy suitability and model
availability before relying on them.

## Directory

- `providers/<provider>.yaml` — provider metadata
- `endpoints/<provider>__<model-slug>.yaml` — endpoint metadata
- `INDEX.md` — human-readable aggregate index with `catalog_version`

## Rules

1. `facts` are declarative metadata. They are not proof of live availability.
2. `observations` should be written only from real local executions; the
   sample catalog uses zero sample sizes and null measurements.
3. Endpoint ID format: `<provider>__<model-slug>`, where `<model-slug>` is the
   normalized lowercase model id with `/` and `:` replaced by `-`.
4. `status` is `active`, `deprecated`, or `experimental`.
5. `source` is `direct`, `openrouter-aggregated`, or `web`.
6. `internal_allowed: true` means the endpoint is considered suitable for
   internal data by the operator. All public sample endpoints are `false`.
7. Catalog updates should be atomic and validated before use; never replace a
   useful catalog with an empty one.

## Provider YAML

```yaml
provider: <name>
base_url: <url>
auth:
  env: <ENV_VAR>
  type: bearer
notes: <string>
```

## Endpoint YAML

```yaml
endpoint_id: <provider>__<model-slug>
provider: <name>
model_id: <real-api-id-or-web-default>
transports:
  - api | web
requires_session: <bool>
facts:
  context: <int>
  cost_input_per_m: <float | null>
  cost_output_per_m: <float | null>
  reasoning: <bool>
  tool_calling: <bool>
  json_mode: <bool>
  source: direct | openrouter-aggregated | web
  internal_allowed: <bool>
  status: active | deprecated | experimental
  metadata_updated_at: <ISO-8601>
  rate_limit:
    rpm: <int | null>
    rpd: <int | null>
observations:
  sample_size: <int>
  avg_latency_ms: <float | null>
  timeout_rate: <float | null>
```
