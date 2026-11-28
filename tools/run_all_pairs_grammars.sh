#!/usr/bin/env bash
set -eu

RESULTS_DIR=results/vs-all-pairs
SEED=2026
GRAMMARS=(java_points_to c_alias rdf aa vf)

cd -- "$(dirname "$0")/.."

status=0
for grammar in "${GRAMMARS[@]}"; do
    python3 tools/run_java_points_to.py vs-all-pairs "$RESULTS_DIR/$grammar" \
        --grammar "$grammar" --seed "$SEED" || status=1
done
exit "$status"
