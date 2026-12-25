#!/usr/bin/env bash
# Runs one load test against a service that is already up.
set -euo pipefail

HOST="${HOST:-http://localhost:8000}"
USERS="${USERS:-200}"
SPAWN_RATE="${SPAWN_RATE:-20}"
RUN_TIME="${RUN_TIME:-2m}"
RESULT_DIR="${RESULT_DIR:-benchmark/results}"
RUN_NAME="${RUN_NAME:-matchmaking-$(date -u +%Y%m%dT%H%M%SZ)}"
# Set to 1 to sample container CPU and memory. Needs the Compose stack.
SAMPLE_RESOURCES="${SAMPLE_RESOURCES:-0}"
# Set to check Redis for lost or doubly assigned players after the run.
AUDIT_REDIS_URL="${AUDIT_REDIS_URL:-}"
REDIS_NAMESPACE="${REDIS_NAMESPACE:-matchmaking}"

mkdir -p "$RESULT_DIR"
PREFIX="$RESULT_DIR/$RUN_NAME"

echo "Running matchmaking benchmark"
echo "  host:       $HOST"
echo "  users:      $USERS"
echo "  spawn rate: $SPAWN_RATE users/s"
echo "  duration:   $RUN_TIME"
echo "  output:     $PREFIX"

extras=()
if [[ "$SAMPLE_RESOURCES" == "1" ]]; then
  python loadtest/sample_resources.py --output "${PREFIX}_resources.csv" &
  sampler=$!
  trap 'kill "$sampler" 2>/dev/null || true' EXIT
  extras+=(--resources "${PREFIX}_resources.csv")
fi

# A failed check still has results worth summarizing, so report it at the end.
status=0
LOADTEST_OUTPUT_PREFIX="$PREFIX" locust \
  -f loadtest/locustfile.py \
  --headless \
  --host "$HOST" \
  --users "$USERS" \
  --spawn-rate "$SPAWN_RATE" \
  --run-time "$RUN_TIME" \
  --csv "$PREFIX" \
  --html "$PREFIX.html" \
  --only-summary || status=$?
extras+=(--embed "lifecycle=${PREFIX}_lifecycle.json")

if [[ "$SAMPLE_RESOURCES" == "1" ]]; then
  kill "$sampler" 2>/dev/null || true
  wait "$sampler" 2>/dev/null || true
fi

if [[ -n "$AUDIT_REDIS_URL" ]]; then
  sleep 3 # Let the ticks in flight finish so the counters settle.
  python loadtest/audit_state.py \
    --redis-url "$AUDIT_REDIS_URL" \
    --namespace "$REDIS_NAMESPACE" \
    --players "${PREFIX}_players.csv" \
    --output "${PREFIX}_audit.json" || status=1
  extras+=(--embed "audit=${PREFIX}_audit.json")
fi

python loadtest/summarize_results.py \
  --stats "${PREFIX}_stats.csv" \
  --output "${PREFIX}_summary.json" \
  --users "$USERS" \
  --spawn-rate "$SPAWN_RATE" \
  --run-time "$RUN_TIME" \
  "${extras[@]}"

echo "Benchmark complete: ${PREFIX}_summary.json"
exit "$status"
