#!/usr/bin/env bash
set -euo pipefail

# Run from the repository root. No provider credentials are used: the final
# orchestration command is intentionally executed without --live.
if [[ -z "${PYTHON_BIN:-}" ]]; then
  if [[ -x ".venv/bin/python" ]]; then
    PYTHON_BIN=".venv/bin/python"
  else
    PYTHON_BIN="python3"
  fi
fi
OUT="examples/execution-graph/output"

# Keep Prefect metadata inside the demo output. This avoids depending on, or
# conflicting with, any pre-existing user-level Prefect database.
export PREFECT_HOME="$PWD/$OUT/prefect-home"
export PREFECT_SERVER_ANALYTICS_ENABLED=false
export DO_NOT_TRACK=1

mkdir -p "$OUT"
"$PYTHON_BIN" scripts/execution-strategist.py \
  examples/execution-graph/implementation-plan.yaml \
  --output-dir "$OUT"

"$PYTHON_BIN" execution/validate.py \
  "$OUT/execution_graph.yaml" \
  --type execution_graph

"$PYTHON_BIN" scripts/resolve-execution-routing.py \
  "$OUT/execution_graph.yaml" \
  --output "$OUT/resolved_execution_graph.yaml" \
  --catalog .mw/catalog \
  --routing .mw/routing

"$PYTHON_BIN" scripts/mw-orchestrate.py \
  "$OUT/resolved_execution_graph.yaml" \
  --execution-graph "$OUT/execution_graph.yaml" \
  --output-dir "$OUT/orchestrated"

LATEST_RUN=$(ls -td "$OUT"/orchestrated/mworchestrate-* | head -1)
"$PYTHON_BIN" execution/validate.py \
  "$LATEST_RUN/job_package.yaml" \
  --type job_package

echo
echo "Demo completed. Inspect:"
echo "  $OUT/execution_graph.yaml"
echo "  $OUT/resolved_execution_graph.yaml"
echo "  $OUT/orchestrated/"
