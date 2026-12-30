#!/bin/bash
# Stage3 A/B harness entry (CI). Results land in stage3/results/.
set -u
cd "$(dirname "$0")"
mkdir -p results
python3 bench_stage3.py 2>&1 | tee results/bench_log.txt
echo "exit=${PIPESTATUS[0]}"
