from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_command_check

from .consts import PYTHON_MIN_VERSION, REQUIRED_PY_MODULES

_PLATFORMS = ("aws", "azure", "gcp")
_COLD_START_BENCHMARKS = (
	("650.vid", 2048),
	("660.map-reduce", 256),
	("670.auth", 256),
	("680.excamera", 256),
	("690.ml", 1024),
	("6100.1000-genome", 2048),
)
_STORAGE_SIZES = ("2e10", "2e20", "2e25", "2e26", "2e27", "2e28")
_INVOCATION_PLATFORMS = ("aws", "gcp")
_INVOCATION_SIZES = ("2e5", "2e8", "2e10", "2e12", "2e14", "2e16", "2e18-1000")

_TIMING_COLUMNS = ("request_id", "func", "start", "end")
_MIN_REQUESTS = 30

# Reads each measurement file with pandas, as the analysis scripts do, and checks its columns and
# the number of distinct request IDs. The cold-start and trip-booking files also need is_cold.
_LOAD_SCRIPT = f"""\
import sys
import pandas as pd
timing = {list(_TIMING_COLUMNS)!r}
files = []
for platform in {_PLATFORMS!r}:
	for benchmark, memory in {_COLD_START_BENCHMARKS!r}:
		path = "perf-cost/%s/%s/2024/burst_%d_processed.csv" % (benchmark, platform, memory)
		files.append((path, timing + ["is_cold"]))
	path = "perf-cost/6200.trip-booking/%s/2024/burst_128_processed.csv" % platform
	files.append((path, timing + ["is_cold"]))
	for size in {_STORAGE_SIZES!r}:
		files.append(("perf-cost/631.parallel-download/%s_%s/burst_512.csv" % (platform, size), timing))
for platform in {_INVOCATION_PLATFORMS!r}:
	for size in {_INVOCATION_SIZES!r}:
		files.append(("perf-cost/620.func-invo/%s_%s/warm_256.csv" % (platform, size), timing))
errors = []
for path, columns in files:
	try:
		frame = pd.read_csv(path)
	except Exception as exc:
		errors.append("%s: %s" % (path, exc))
		continue
	missing = [name for name in columns if name not in frame.columns]
	if missing:
		errors.append("%s: missing columns %s" % (path, missing))
		continue
	requests = frame["request_id"].nunique()
	if requests < {_MIN_REQUESTS}:
		errors.append("%s: %d request IDs, expected at least {_MIN_REQUESTS}" % (path, requests))
if errors:
	sys.exit("; ".join(errors[:8]))
print("loaded %d measurement files" % len(files))
"""


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns one check that reads the released measurement CSVs under perf-cost with pandas.

		The files are the cold-start runs of six benchmarks and of trip-booking on aws, azure and
		gcp, the parallel-download storage runs at six sizes on the same platforms, and the function
		invocation runs at seven sizes on aws and gcp. Each file must have the timing columns, plus
		is_cold for the cold-start and trip-booking files, and at least 30 request IDs. The files
		come with the repository, so the check reads them in the python3 that env_setup picks, the
		first one in which the analysis modules import.
		"""
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=python_probe(REQUIRED_PY_MODULES, min_version=PYTHON_MIN_VERSION[:2]),
		)
		return (
			tool_command_check(
				name="released_measurement_corpus",
				finder=python,
				cmd=("python3", "-B", "-c", _LOAD_SCRIPT),
				cwd=self.runtime_path(),
				timeout_seconds=300.0,
				signature="measurement files",
			),
		)
