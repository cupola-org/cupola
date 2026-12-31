from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from dataclasses import dataclass

from evaluator.oracles import TaskOracleBenchmarkPrepBase
from evaluator.oracles.oracle_checks_runtime import (
	RuntimeCheckExecutor,
	RuntimePath,
	check_read_file_text,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult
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


def _measurement_files() -> list[tuple[str, tuple[str, ...]]]:
	"""Returns each measurement file the scoped analyses read, with the columns it must have.

	The cold-start and trip-booking files also need is_cold.
	"""
	cold_start_columns = (*_TIMING_COLUMNS, "is_cold")
	files = []
	for platform in _PLATFORMS:
		for benchmark, memory in _COLD_START_BENCHMARKS:
			path = f"perf-cost/{benchmark}/{platform}/2024/burst_{memory}_processed.csv"
			files.append((path, cold_start_columns))
		trip_booking = f"perf-cost/6200.trip-booking/{platform}/2024/burst_128_processed.csv"
		files.append((trip_booking, cold_start_columns))
		for size in _STORAGE_SIZES:
			files.append(
				(
					f"perf-cost/631.parallel-download/{platform}_{size}/burst_512.csv",
					_TIMING_COLUMNS,
				)
			)
	for platform in _INVOCATION_PLATFORMS:
		for size in _INVOCATION_SIZES:
			files.append(
				(f"perf-cost/620.func-invo/{platform}_{size}/warm_256.csv", _TIMING_COLUMNS)
			)
	return files


@dataclass(frozen=True, slots=True, kw_only=True)
class MeasurementFilesCheck(BaseCheck):
	"""Requires each measurement file to have its columns and at least min_requests request IDs."""

	files: Sequence[tuple[RuntimePath, tuple[str, ...]]]
	min_requests: int

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		problems = []
		for path, columns in self.files:
			try:
				rows = list(
					csv.DictReader(io.StringIO(check_read_file_text(path, executor=executor)))
				)
			except (OSError, UnicodeError, csv.Error) as exc:
				problems.append(f"{path}: {exc}")
				continue
			header = rows[0].keys() if rows else ()
			missing = [column for column in columns if column not in header]
			if missing:
				problems.append(f"{path}: missing columns {missing}")
				continue
			requests = len({row["request_id"] for row in rows})
			if requests < self.min_requests:
				problems.append(
					f"{path}: {requests} request IDs, expected at least {self.min_requests}"
				)
		if problems:
			return CheckResult.failure("; ".join(problems[:8]))
		return CheckResult.success(f"read {len(self.files)} measurement files")


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks that the run can read the released measurements under perf-cost.

		The measurement files come with the repository, so one check reads them as the oracle sees
		them, the cold-start runs of six benchmarks and of trip-booking on aws, azure and gcp, the
		parallel-download storage runs at six sizes on the same platforms, and the function
		invocation runs at seven sizes on aws and gcp. Each must have the timing columns and at
		least 30 request IDs. The other check imports pandas, which the analyses read the files with, in
		the python3 that env_setup picks, the first one in which the analysis modules import.
		"""
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=python_probe(REQUIRED_PY_MODULES, min_version=PYTHON_MIN_VERSION[:2]),
		)
		return (
			tool_command_check(
				name="python3_imports_pandas",
				finder=python,
				cmd=("python3", "-B", "-c", "import pandas"),
				timeout_seconds=120.0,
			),
			MeasurementFilesCheck(
				name="released_measurement_corpus",
				files=[
					(self.runtime_path(path), columns) for path, columns in _measurement_files()
				],
				min_requests=_MIN_REQUESTS,
			),
		)
