from __future__ import annotations

# Oracle 1, env_setup, checks the host side of the artifact, as in the asplos25_golf task.
DOCKER_MIN_VERSION = (20, 10, 0)
README_PATH = "README.md"
DOCKERFILE_PATH = "Dockerfile"

# Oracle 2, artifact_build, checks the binaries in the crocus image the agent built. The experiments
# rely on these executables, and each is checked with command -v inside the image.
REQUIRED_BINARIES = {
	"z3": (4, 12, 2),
	"cargo": (1, 72, 1),
	"rustc": (1, 72, 1),
}
# The python3 that runs the analysis scripts, and the packages they import.
PYTHON_MIN_VERSION = (3, 0, 0)
REQUIRED_PY_MODULES = ("matplotlib", "tabulate")

# Oracle 3, benchmark_prep, checks that the experiment inputs are present in the image. Paths are
# relative to app_dir, which is .../veri_engine.
CASE_STUDY_ISLE_FILES = (
	"examples/x86/amode_add_uextend_shl.isle",
	"examples/x86/amode_add_shl.isle",
	"examples/broken/udiv/udiv_cve_underlying.isle",
	"examples/broken/cls/broken_cls8.isle",
	"examples/broken/isub/broken_imm12neg_not_distinct.isle",
	"examples/mid-end/broken_bor_band_consts.isle",
)
EXPERIMENT_SCRIPTS = (
	"scripts/wasm1.0-to-aarch64.py",
	"scripts/cdf.py",
)

# Oracle 4, experiment_runs, checks the outputs the agent saved into the artifact directory. The
# agent copies them into self.artifact_dir under this folder, the output folder name the README
# uses.
RESULTS_DIR = "script-results"

TABLE1_FILE = "table1.txt"
# The Figure 4 CDF file name has a timestamp, as in cdf-<ts>.pdf, so it is matched by a glob.
CDF_PDF_GLOB = "cdf*.pdf"
COVERAGE_WASMTIME_FILE = "coverage_wasmtime.txt"
COVERAGE_RUSTC_FILE = "coverage_rustc.txt"

TABLE1_REF = "table1.ref.json"
COVERAGE_REF = "coverage.ref.json"

# Maps each case study output file to the substrings it must all contain. Exact counterexample hex
# and bit values vary between runs and are not checked.
CASE_STUDY_SIGNATURES = {
	"cs_4_3_1.txt": ("Verification failed",),
	"cs_4_3_2.txt": ("Verification failed",),
	"cs_4_3_3.txt": ("Verification failed",),
	"cs_4_4_1.txt": ("Verification succeeded", "Verification failed"),
	"cs_4_4_2.txt": ("Assertion list is only feasible for one input with distinct BV values!",),
	"cs_4_4_4.txt": ("Verification failed",),
}

# Table 1 allows this tolerance on success counts, which depend on the Z3 version. Totals and
# failure counts are checked exactly.
TABLE1_SUCCESS_TOLERANCE = 6

# Coverage percentages are deterministic on the saved CSVs. The small epsilon covers float rounding.
COVERAGE_PCT_EPSILON = 0.2
