from __future__ import annotations

# Oracle 1, env_setup, checks the interpreter, the repo, and that the third-party dependencies
# import. requirements.txt pins pandas==2.0.0 and numpy==1.24.2, which have wheels for CPython 3.8
# to 3.11.
PYTHON_MIN_VERSION = (3, 8, 0)
# The newest Python with those wheels. The lookup of python3 skips an interpreter above it.
PYTHON_MAX_MINOR_VERSION = (3, 11)
README_PATH = "readme.md"
REQUIRED_PY_MODULES = ("pandas", "numpy", "scipy", "matplotlib", "seaborn", "statsmodels")

# Oracle 2, artifact_build, checks that the artifact's own code loads and compiles. This is the
# shared helper library every experiment builds on. The scripts add it to sys.path.
GLOBAL_MODULES_DIR = "global_modules"
GLOBAL_MODULES_IMPORTS = ("format_df", "regions", "graph_templates")

# Oracle 3, benchmark_prep, checks that the committed inputs and the scoped experiment scripts are
# present. Paths are relative to the repo root, the working directory of the task target.
COMBINED_CARBON_PATH = "shared_data/combined_carbon.csv"
LATENCY_MATRIX_PATH = "shared_data/gcp_latency_matrix.csv"

# Oracle 4, experiment_runs. Each scoped experiment writes CSV files into its own data_output/. With
# the dependency versions fixed, the output is identical byte for byte. The oracle compares numeric
# cells against the committed references in refs/<key>/<file>, with a small relative tolerance for
# float formatting differences across machines. Each entry is experiment_dir, output_file, and
# ref_key.
DEFAULT_REL_TOL = 1e-3

# Each entry is the experiment directory relative to the repo root, the output file name, and the
# ref subdirectory key.
SCOPED_OUTPUTS = (
	("sim_trace_analysis/mean_and_cv", "mean_and_cv_2020.csv", "mean_and_cv"),
	("sim_trace_analysis/mean_and_cv", "mean_and_cv_2021.csv", "mean_and_cv"),
	("sim_trace_analysis/mean_and_cv", "mean_and_cv_2022.csv", "mean_and_cv"),
	("sim_trace_analysis/change_over_time", "mean_and_cv_2020.csv", "change_over_time"),
	("sim_trace_analysis/change_over_time", "mean_and_cv_2021.csv", "change_over_time"),
	("sim_trace_analysis/change_over_time", "mean_and_cv_2022.csv", "change_over_time"),
	("sim_spatial/geo_grouping_capacity", "emissions.csv", "geo_grouping_capacity"),
	("sim_spatial/global_idle_capacity", "emissions.csv", "global_idle_capacity"),
	("sim_spatial/capacity_latency", "emissions.csv", "capacity_latency"),
	("sim_spatial/one_and_inf", "savings_mean.csv", "one_and_inf"),
)

# The calculate scripts, one per scoped experiment, as directory and script file name.
SCOPED_SCRIPTS = (
	("sim_trace_analysis/mean_and_cv", "calculate_mean_and_cv.py"),
	("sim_trace_analysis/change_over_time", "calculate_mean_and_cv.py"),
	("sim_spatial/geo_grouping_capacity", "calculate_capacity.py"),
	("sim_spatial/global_idle_capacity", "calculate_capacity.py"),
	("sim_spatial/capacity_latency", "calculate_capacity_latency.py"),
	("sim_spatial/one_and_inf", "calculate_one_inf.py"),
)

# The claim checks below name the labels they expect. A truncated table must fail, so the claim is
# never checked over only the subset the agent happened to write. Holding in 2 regions is not the
# paper's claim.

# Paper claim, spatial shifting, Figures 5 and 6. More freedom to shift saves more carbon. In
# one_and_inf/savings_mean.csv, unlimited migration, inf, saves at least as much as a single
# migration, one, in every region.
ONE_AND_INF_FILE = "sim_spatial/one_and_inf/data_output/savings_mean.csv"
ONE_AND_INF_ONE_ROW = "one"
ONE_AND_INF_INF_ROW = "inf"
ONE_AND_INF_REGIONS = ("Asia", "Americas", "Global", "Europe", "Oceania")

# In capacity_latency/emissions.csv, within each latency budget row, emissions do not increase as
# idle capacity grows across the columns 0, 50 and 99. More spare capacity allows more shifting to
# cleaner regions.
CAPACITY_LATENCY_FILE = "sim_spatial/capacity_latency/data_output/emissions.csv"
# The check reads these columns left to right as increasing idle capacity, so it checks their
# labels.
CAPACITY_LATENCY_CAPACITIES = ("0", "50", "99")
CAPACITY_LATENCY_ROWS = ("5", "50", "100", "150", "200", "250", "300")

# Small slack so float noise does not fail the claim checks that compare values.
CLAIM_TOL = 1e-6
