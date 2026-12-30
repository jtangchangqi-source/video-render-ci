#!/bin/bash
set -e
cd "$(dirname "$0")"
mkdir -p results
python3 bench_stage4.py 2>&1 | tee results/bench_log.txt
