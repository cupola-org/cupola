from __future__ import annotations

# Oracle 1, env_setup
DOCKER_MIN_VERSION = (26, 1, 4)
README_PATH = "README.md"
RUN_SH_PATH = "run.sh"
DOCKERFILE_PATH = "Dockerfile"

# Oracles 2 and 3, artifact_build and benchmark_prep

# Paths relative to the golf container root
GOLF_BINARY_PATH = "golf/bin/go"
BASELINE_BINARY_PATH = "baseline/bin/go"
TESTER_BINARY_PATH = "tester/golf-tester"

# Oracle 3, benchmark_prep
BENCHMARKS_REF = "benchmarks.ref.json"
DEADLOCK_GOKER_PATH = "tester/tests/deadlock/gobench/goker"
DEADLOCK_CGO_PATH = "tester/tests/deadlock/cgo-examples"
CORRECT_PATH = "tester/tests/correct"
