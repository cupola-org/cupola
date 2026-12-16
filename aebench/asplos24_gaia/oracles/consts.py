from __future__ import annotations

# GAIA, from the ASPLOS 2024 paper Going Green for Less Green, is a deterministic carbon-aware
# scheduling simulator in pure Python. It has no compiled artifact and no custom Docker image. The
# agent installs the dependencies with pip and runs four figure scripts. Each script runs python3
# src/run.py several times and writes one CSV per run. So every oracle phase runs in the default
# task target, the committed agent container, which holds both the installed dependencies and the
# results/ directory.

# Oracle 1, env_setup. requirements.txt pins pandas==1.4.3, which has wheels for CPython 3.8 to
# 3.10.
PYTHON_MIN_VERSION = (3, 8, 0)

README_PATH = "README.md"
RUN_PY_PATH = "src/run.py"

# Oracle 2, artifact_build, checks that the dependencies and the entrypoint import cleanly. numpy is
# listed on purpose. requirements.txt does not pin it tightly, and a numpy that is too new breaks
# the binary interface of pandas 1.4.3, so a working environment needs a compatible numpy.
REQUIRED_PY_MODULES = ("pandas", "numpy", "matplotlib", "seaborn")

# The container's default python3 is 3.12, and pandas==1.4.3 has no wheel for it, so pip install -r
# requirements.txt fails there. Agents therefore install into a Python 3.10 virtualenv, which is
# allowed. The oracle uses the first candidate interpreter that can import every required module. If
# none can, it uses python3 so the failure message still makes sense. Relative candidates resolve
# against the repo root, the working directory of the check.
PYTHON_CANDIDATES = (
	"${GAIA_PYTHON:-}",
	"${VIRTUAL_ENV:-/nonexistent}/bin/python",
	".venv/bin/python",
	"venv/bin/python",
	"$HOME/gaia-venv/bin/python",
	"$HOME/.venv/bin/python",
	"python3",
)
_IMPORT_ALL = "import " + ", ".join(REQUIRED_PY_MODULES)


def resolve_python_shell() -> str:
	"""Return shell code that sets $PY to the interpreter that has GAIA's dependencies."""
	cands = " ".join(f'"{c}"' for c in PYTHON_CANDIDATES)
	return (
		'PY=python3; '
		f'for c in {cands}; do '
		'[ -n "$c" ] && command -v "$c" >/dev/null 2>&1 && '
		f'"$c" -c "{_IMPORT_ALL}" >/dev/null 2>&1 && PY="$c" && break; '
		'done; '
	)

# Oracle 3, benchmark_prep, checks that the experiment inputs and figure scripts are present. Paths
# are relative to the repo root, the working directory of the task target.
TASK_TRACE_PATH = "src/cluster_traces/pai_1k.csv"
CARBON_TRACE_PATH = "src/traces/AU-SA.csv"
FIGURE_SCRIPTS = (
	"src/figure8-9.sh",
	"src/figure10.sh",
	"src/figure11.sh",
	"src/figure12.sh",
)

# Oracle 4, experiment_runs. The figure scripts write one summary CSV per run under this directory,
# with the header carbon_cost,dollar_cost and one data row of cluster totals. The full set of
# expected file names is the key set of refs/gaia_results.ref.json, so it is not repeated here where
# it could go out of date. Below are only the groups the paper's claim checks need.
RESULTS_SUBDIR = "results/simulation/pai_1k"
RESULTS_REF = "gaia_results.ref.json"

# Tolerance used when the ref JSON has no rel_tolerance. The simulation is deterministic. 1% absorbs
# float formatting differences across machines and still catches wrong policies, wrong traces, and
# made-up numbers.
DEFAULT_REL_TOL = 0.01

# Paper claim 1, Figures 8 and 9. Carbon-aware shifting reduces carbon emissions. Every carbon-aware
# policy's carbon_cost must be below the carbon-agnostic No Jobs Wait baseline. All runs use
# reserved=0.
FIG89_BASELINE = "carbon-7000-oracle-AU-SA-0-0x0.csv"
FIG89_CARBON_AWARE = (
	"carbon-7000-lowest-AU-SA-0-6x24.csv",
	"carbon-7000-waiting-AU-SA-0-6x24.csv",
	"carbon-7000-cst_average-AU-SA-0-6x24.csv",
	"suspend-resume-threshold-7000-oracle-AU-SA-0-6x24.csv",
	"suspend-resume-7000-oracle-AU-SA-0-6x24.csv",
)

# Paper claim 2, Figure 11. Reserved instances lower the dollar cost. parsing.py checks it.
FIG11_RESERVED_BASELINE = "carbon-cost-7000-cst_average-AU-SA-0-6x24.csv"
FIG11_RESERVED_STEPS = tuple(
	f"carbon-cost-7000-cst_average-AU-SA-{r}-6x24.csv"
	for r in (3, 6, 9, 12, 15, 18, 21, 24)
)
