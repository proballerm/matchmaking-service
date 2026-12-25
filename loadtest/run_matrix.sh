#!/usr/bin/env bash
# Repeats load tests, starting every run from empty containers and volumes.
#
#   SCENARIOS  space-separated "workers:users:spawn_rate:run_time" entries
#   REPEATS    runs per scenario
#   API_IMAGE  image to test, built from this checkout when unset
#
# This removes the Compose project's volumes, including its Redis data.
set -euo pipefail

SCENARIOS="${SCENARIOS:-1:50:5:2m 1:100:10:3m 1:200:20:3m 1:500:50:3m 1:1000:50:3m 2:500:50:3m 4:500:50:3m}"
REPEATS="${REPEATS:-3}"
export RESULT_DIR="${RESULT_DIR:-benchmark/results/matrix}"
# Keep the benchmark apart from a stack you use for anything else.
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-matchmaking-benchmark}"
export SAMPLE_RESOURCES=1
export AUDIT_REDIS_URL="${AUDIT_REDIS_URL:-redis://localhost:6379/0}"

mkdir -p "$RESULT_DIR"
if [[ -z "${API_IMAGE:-}" ]]; then
  docker compose build api
fi
python loadtest/describe_environment.py --output "$RESULT_DIR/environment.json"

trap 'docker compose down --volumes >/dev/null 2>&1' EXIT

failed=0
for repeat in $(seq 1 "$REPEATS"); do
  for scenario in $SCENARIOS; do
    IFS=: read -r workers users spawn_rate run_time <<<"$scenario"
    name="w${workers}-u${users}-r${repeat}"
    if [[ -f "$RESULT_DIR/${name}_summary.json" ]]; then
      echo "Skipping $name, it already has a summary"
      continue
    fi

    docker compose down --volumes >/dev/null 2>&1
    API_WORKERS="$workers" docker compose up --detach --no-build redis api >/dev/null 2>&1
    curl --silent --fail --retry 30 --retry-delay 1 --retry-all-errors \
      http://localhost:8000/health >/dev/null

    USERS="$users" SPAWN_RATE="$spawn_rate" RUN_TIME="$run_time" RUN_NAME="$name" \
      bash loadtest/run_benchmark.sh >"$RESULT_DIR/$name.log" 2>&1 || {
      echo "$name reported a problem:"
      grep -E "BENCHMARK FAILED|duplicate assignments" "$RESULT_DIR/$name.log" || true
      failed=1
    }
    echo "Finished $name"
  done
done
exit "$failed"
