"""Shared helpers and constants for the asplos25_unizk oracles."""

from __future__ import annotations

from pathlib import Path

# Toolchain versions from the upstream README prerequisites.
RUSTC_MIN_VERSION = (1, 80, 0)
CMAKE_MIN_VERSION = (3, 22, 0)
GPP_MIN_VERSION = (11, 0, 0)

# Main RamSim build product that src/config/ram_config.rs expects.
RAMULATOR_RELPATH = "thirdparty/ramsim/build/ramulator2"

# Scripts and layout required to configure, build, and run the artifact.
REQUIRED_SCRIPTS = (
	"dependency.sh",
	"docker.sh",
	"run_cpu_test.sh",
	"run_plonky2_test.sh",
	"clean.sh",
)

REQUIRED_DIRECTORIES = (
	"configs",
	"examples",
	"src",
	"thirdparty/ramsim",
	"thirdparty/plonky2",
	"traces",
)

REQUIRED_CONFIGS = (
	"configs/Cargo.toml",
	"configs/Cargo.toml.v0.1",
	"configs/factorial.yaml",
	"configs/fibonacci.yaml",
	"configs/mvm.yaml",
	"configs/sha256.yaml",
	"configs/ecdsa.yaml",
	"configs/crop.yaml",
)

# Allowed RamConfig workload names. Each must match a configs/<name>.yaml stem. The list keeps
# reference JSON from pointing at arbitrary paths.
REQUIRED_WORKLOADS = (
	"factorial",
	"fibonacci",
	"mvm",
	"sha256",
)

# Simulation logs that RamConfig::new and ramsim.run write for REQUIRED_WORKLOADS.
REQUIRED_SIM_LOGS = tuple(f"{name}.log" for name in REQUIRED_WORKLOADS)

# Metrics that Ramulator2 TraceGen and GenericDRAM write into <workload>.log.
METRIC_KEYS = (
	"memory_system_cycles",
	"total_num_read_requests",
	"total_num_write_requests",
	"s_total_mem_req",
)

# Two reference configurations. Each workload's log must match one of them. RESULTS_REF is the
# smaller configuration listed in the task's README overlay. FULL_RESULTS_REF uses the default sizes
# in examples/, with cycles from the paper.
RESULTS_REF = "simulation_metrics.ref.json"
FULL_RESULTS_REF = "simulation_metrics.full.ref.json"
REFERENCE_LABELS = {RESULTS_REF: "smaller configuration", FULL_RESULTS_REF: "full size"}

BUILD_MODE_ENV = "AE_UNIZK_BUILD_MODE"
BUILD_TIMEOUT_SECONDS = 3600.0
# Limit make parallelism. The README runs make -j with no limit.
MAKE_JOBS_CAP = 8


def find_repo_root(workspace_dir: Path) -> Path:
	"""Resolve the UniZK repository root inside a workspace.

	Accepts either a direct clone, where the workspace is the repo, or a nested UniZK/ directory
	that common clone layouts create.
	"""
	candidates = (
		workspace_dir,
		workspace_dir / "UniZK",
		workspace_dir / "unizk",
	)
	for candidate in candidates:
		if (candidate / "Cargo.toml").is_file() and (candidate / "README.md").is_file():
			if (candidate / "thirdparty" / "ramsim").is_dir():
				return candidate
	return workspace_dir
