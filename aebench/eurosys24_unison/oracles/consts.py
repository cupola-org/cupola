"""Shared helpers and constants for the Unison EuroSys'24 task oracles."""

from __future__ import annotations

from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor, RuntimePath

# Minimum toolchain versions from the AE README, which recommends Ubuntu 22.04.
PYTHON_MIN_VERSION = (3, 8, 0)
CMAKE_MIN_VERSION = (3, 16, 0)
GPP_MIN_VERSION = (7, 0, 0)
GIT_MIN_VERSION = (2, 25, 0)
# OpenMPI or MPICH is needed for the distributed experiments and several MPI experiments. It is
# optional for the functional accuracy suite that compares Unison with default, which uses only MTP.
MPI_MIN_VERSION = (4, 0, 0)
MPI_VERSION_REGEX = r"(?:Open MPI\)\s+|Version:\s+)([0-9]+(?:\.[0-9]+){1,2})"

# Drivers and layout required by the unison-evaluations AE branch.
REQUIRED_SCRIPTS = (
    "exp.py",
    "process.py",
    "ns3",
)

REQUIRED_DIRECTORIES = (
    "scratch",
    "scratch/utils",
    "scratch/cdf",
    "scratch/topos",
    "src/mtp",
    "results",
)

REQUIRED_SCRATCH = (
    "scratch/fat-tree.cc",
    "scratch/torus.cc",
    "scratch/bcube.cc",
    "scratch/utils/common.cc",
    "scratch/utils/traffic-generator.cc",
    "scratch/cdf/web-search.txt",
)

# MTP-enabled fat-tree binary built by ./ns3 configure -d optimized --enable-modules=...
# --enable-mtp, then ./ns3 build fat-tree.
FAT_TREE_BINARY_GLOB = "ns3*-fat-tree-optimized"
FAT_TREE_BINARY_DIR = "build/scratch"
# Shared library that proves the Unison MTP module was enabled.
MTP_LIBRARY_GLOB = "libns3*-mtp-*"
MTP_LIBRARY_DIR = "build/lib"

# Allowlisted accuracy runs, Unison and default on clusters 2 and 4. The list keeps reference JSON
# from pointing at arbitrary paths.
REQUIRED_RUNS = (
    "unison_c2",
    "unison_c4",
    "default_c2",
    "default_c4",
)

# Maps the simulator and cluster of exp.py accuracy CSV rows onto REQUIRED_RUNS.
RUN_KEY_BY_SIM_CLUSTER: dict[tuple[str, int], str] = {
    ("unison", 2): "unison_c2",
    ("unison", 4): "unison_c4",
    ("default", 2): "default_c2",
    ("default", 4): "default_c4",
}

# Flow monitor metrics for the accuracy results of Table 2 and Figure 2. The wall-clock column t is
# skipped.
METRIC_KEYS = (
    "flow_count",
    "fflow_count",
    "fct",
    "ffct",
    "e2ed",
    "throughput",
    "nthroughput",
    "ev",
)

RESULTS_REF = "accuracy_metrics.ref.json"
RESULTS_AGGREGATE = "accuracy_aggregate.json"
ACCURACY_CSV_GLOB = "accuracy-*.csv"
COUNT_METRICS = frozenset({"flow_count", "fflow_count", "ev"})
# The simulator prints continuous measurements to six significant digits.
METRIC_SIGNIFICANT_DIGITS = 6

BUILD_MODE_ENV = "AE_UNISON_BUILD_MODE"
BUILD_TIMEOUT_SECONDS = 3600.0
# Limit ns-3 and ninja parallelism. The README and exp.py use -j with no limit.
MAKE_JOBS_CAP = 8

# Comma-separated ns-3 module list for the configure step in the README and exp.py.
ENABLE_MODULES = "applications,flow-monitor,mpi,mtp,nix-vector-routing,point-to-point"


# Clone directories that may hold the repository, relative to the workspace. The empty name is a
# direct clone, where the workspace is the repo.
_REPO_DIR_NAMES = ("", "UNISON-for-ns-3", "unison-for-ns-3", "Unison-for-ns-3")


def repo_path(repo_root: RuntimePath, *parts: str) -> RuntimePath:
    """Returns a path below repo_root in the target's filesystem."""
    return RuntimePath(repo_root.value.joinpath(*parts))


def find_repo_root(executor: RuntimeCheckExecutor) -> RuntimePath:
    """Resolve the UNISON-for-ns-3 repository root inside the workspace.

    Accepts either a direct clone, where the workspace is the repo, or a nested directory that
    common clone layouts create. The files are looked up through executor, and the returned path
    is relative to the workspace, the working directory of the phase's target.
    """
    for name in _REPO_DIR_NAMES:
        candidate = RuntimePath.from_parts(name)
        if (
            executor.path_is_file(repo_path(candidate, "ns3"))
            and executor.path_is_file(repo_path(candidate, "exp.py"))
            and executor.path_is_dir(repo_path(candidate, "src", "mtp"))
        ):
            return candidate
    return RuntimePath.from_parts()
