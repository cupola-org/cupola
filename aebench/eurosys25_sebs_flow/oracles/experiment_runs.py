from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypeAlias

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.freshness import (
	FilesWrittenDuringRunCheck,
	NoShippedCopiesCheck,
	run_start,
)
from evaluator.oracles.oracle_checks_runtime import (
	OraclePath,
	RuntimeCheckExecutor,
	check_read_file_text,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult

_RUN_NAMES = (
	"cold_starts",
	"trip_booking_overhead",
	"storage_overhead",
	"invocation_latency",
)
_RESULTS_PATH = "evaluation/results.json"
_LOG_PATH = "evaluation/analysis.log"
_FIGURES_DIR = "evaluation/figures"
_FIGURE_PATHS = (
	"evaluation/figures/overhead-trip-booking.pdf",
	"evaluation/figures/overhead-storage.pdf",
	"evaluation/figures/invocation-latency.pdf",
)
# The SHA-256 of the figures that come with the repository in figures/plots/overhead, namely
# overhead-6200.trip-booking.pdf, overhead-parallel-download.pdf and overhead-620.func-invo.pdf,
# keyed by the name of the output that the same script writes. Matplotlib writes the creation time
# into each PDF, so a figure the run regenerates differs from these.
_UPSTREAM_FIGURES = {
	"overhead-trip-booking.pdf": "d3a245b24ed48e1d10de0fb12f6ebc5588a063f3691d3ac8c880614fc1c71af5",
	"overhead-storage.pdf": "e2b1b58685f46a363cb19c390afdf86385bf2fd7df9511e6134842d41be64dd5",
	"invocation-latency.pdf": "5af0f2dc8ecf80553d6232281f62e7f812c6676d25005a24e9e4648d0501df96",
}
_RESULT_REL_TOL = 1e-5
_RESULT_ABS_TOL = 1e-6

# Prints three lines for the file given as the argument, its size, then pdf when it starts with
# the PDF header, then eof when its last 1024 bytes hold the PDF end marker, and none for a part
# that is missing. The output is ASCII for any file, so it decodes as UTF-8.
_PDF_PARTS_SCRIPT = (
	'stat -c %s -- "$1" && '
	'{ head -c 5 -- "$1" | grep -a -q "^%PDF-" && echo pdf || echo none; } && '
	'{ tail -c 1024 -- "$1" | grep -a -q "%%EOF" && echo eof || echo none; }'
)

# The lines that cold_starts.py, overhead.py and overhead_storage.py print for the values in the
# reference. overhead.py prints a line with the platform and the year before the platform's
# averages, and overhead_storage.py prints the platform, the size, the total and the overhead.
_COLD_START_LINE = re.compile(r"benchmark:\s+(\S+)\s+platform:\s+(\S+)\s+% cold:\s+(\S+)")
_TRIP_BOOKING_PLATFORM_LINE = re.compile(r"(aws|azure|gcp)/2024 burst 128")
_TRIP_BOOKING_VALUE_LINE = re.compile(r"(total|execution|overhead) avg:\s+(\S+)")
_TRIP_BOOKING_KEYS = {
	"total": "total_seconds",
	"execution": "critical_path_seconds",
	"overhead": "orchestration_overhead_seconds",
}
_STORAGE_LINE = re.compile(r"(aws|azure|gcp) (2e\d+) \S+ (\S+)")

JsonObject: TypeAlias = Mapping[str, object]


def _number(text: str) -> float | None:
	try:
		return float(text)
	except ValueError:
		return None


def _printed_values(sections: Mapping[str, str]) -> dict[str, dict[str, dict[str, float]]]:
	"""Returns the values that the scripts printed in the log, in the layout of the reference.

	The result has cold_start_percent, trip_booking and storage_overhead_seconds, each keyed by
	platform. A line whose value is no number is left out.
	"""
	values: dict[str, dict[str, dict[str, float]]] = {
		"cold_start_percent": {},
		"trip_booking": {},
		"storage_overhead_seconds": {},
	}
	for line in sections["cold_starts"].splitlines():
		match = _COLD_START_LINE.fullmatch(line.strip())
		if match and (value := _number(match[3])) is not None:
			values["cold_start_percent"].setdefault(match[2], {})[match[1]] = value
	platform = None
	for line in sections["trip_booking_overhead"].splitlines():
		if platform_match := _TRIP_BOOKING_PLATFORM_LINE.fullmatch(line.strip()):
			platform = platform_match[1]
		elif platform and (match := _TRIP_BOOKING_VALUE_LINE.fullmatch(line.strip())):
			if (value := _number(match[2])) is not None:
				key = _TRIP_BOOKING_KEYS[match[1]]
				values["trip_booking"].setdefault(platform, {})[key] = value
	for line in sections["storage_overhead"].splitlines():
		match = _STORAGE_LINE.fullmatch(line.strip())
		if match and (value := _number(match[3])) is not None:
			values["storage_overhead_seconds"].setdefault(match[1], {})[match[2]] = value
	return values


def _read_json_object(path: OraclePath, executor: RuntimeCheckExecutor) -> JsonObject:
	payload = json.loads(check_read_file_text(path, executor=executor))
	if not isinstance(payload, dict):
		raise ValueError("top-level JSON value must be an object")
	return payload


def _compare_results(
	observed: object,
	reference: object,
	*,
	label: str,
	errors: list[str],
) -> int:
	"""Compares observed with reference value by value and returns how many values it compared.

	Every key of a reference object must be in observed. A number must match within a relative
	tolerance of 1e-5 or an absolute tolerance of 1e-6, and any other value must be equal. Each
	mismatch is added to errors, under its dotted path that starts with label.
	"""
	if isinstance(reference, dict):
		if not isinstance(observed, dict):
			errors.append(f"{label}: expected an object")
			return 0
		missing = sorted(set(reference) - set(observed))
		if missing:
			errors.append(f"{label}: missing {missing}")
			return 0
		return sum(
			_compare_results(observed[key], value, label=f"{label}.{key}", errors=errors)
			for key, value in reference.items()
		)

	if isinstance(reference, int | float) and not isinstance(reference, bool):
		if not isinstance(observed, int | float) or isinstance(observed, bool):
			errors.append(f"{label}: expected a number")
			return 0
		observed_value = float(observed)
		reference_value = float(reference)
		if not math.isfinite(observed_value):
			errors.append(f"{label}: non-finite value {observed!r}")
			return 0
		if not math.isclose(
			observed_value,
			reference_value,
			rel_tol=_RESULT_REL_TOL,
			abs_tol=_RESULT_ABS_TOL,
		):
			errors.append(f"{label}: got {observed_value}, expected {reference_value}")
		return 1

	if observed != reference:
		errors.append(f"{label}: got {observed!r}, expected {reference!r}")
	return 1


@dataclass(frozen=True, slots=True, kw_only=True)
class AnalysisResultsCheck(BaseCheck):
	observed_path: OraclePath
	reference_path: OraclePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			observed = _read_json_object(self.observed_path, executor)
			reference = _read_json_object(self.reference_path, executor)
		except (OSError, RuntimeError, json.JSONDecodeError, ValueError) as exc:
			return CheckResult.failure(f"could not read analysis results: {exc}")

		errors: list[str] = []
		metric_count = _compare_results(observed, reference, label="results", errors=errors)
		if errors:
			return CheckResult.failure("; ".join(errors[:8]))
		return CheckResult.success(
			f"{metric_count} fixed-corpus metrics match reference tolerances"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class AnalysisLogCheck(BaseCheck):
	"""Requires the four delimited runs in the log, and the values the scripts print in them.

	cold_starts.py, overhead.py and overhead_storage.py print the cold-start percentages, the
	trip-booking averages and the storage overheads, which must match the reference as in
	results.json. invo_lat.py prints no values, so its run needs only its markers.
	"""

	path: OraclePath
	reference_path: OraclePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			text = check_read_file_text(self.path, executor=executor)
			reference = _read_json_object(self.reference_path, executor)
		except (OSError, RuntimeError, json.JSONDecodeError, ValueError) as exc:
			return CheckResult.failure(f"could not read analysis log: {exc}")

		position = 0
		sections: dict[str, str] = {}
		for run_name in _RUN_NAMES:
			begin = f"===== BEGIN {run_name} ====="
			end = f"===== END {run_name} status=0 ====="
			begin_at = text.find(begin, position)
			end_at = text.find(end, begin_at + len(begin))
			if begin_at < 0 or end_at < 0:
				return CheckResult.failure(f"analysis.log: missing ordered markers for {run_name}")
			sections[run_name] = text[begin_at + len(begin) : end_at]
			position = end_at + len(end)

		lower = text.lower()
		for forbidden in ("traceback (most recent call last)", "timed out"):
			if forbidden in lower:
				return CheckResult.failure(f"analysis.log contains failure marker {forbidden!r}")

		printed = _printed_values(sections)
		errors: list[str] = []
		value_count = _compare_results(
			printed,
			{key: reference[key] for key in printed},
			label="analysis.log",
			errors=errors,
		)
		if errors:
			return CheckResult.failure("; ".join(errors[:8]))
		return CheckResult.success(
			f"all {len(_RUN_NAMES)} scoped analysis runs completed, and the {value_count} values "
			"the scripts printed match the reference"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class PdfOutputCheck(BaseCheck):
	"""Requires a PDF of at least 1024 bytes with the PDF header and end marker.

	The Docker runtime decodes the files it reads as UTF-8, which a PDF is not, so the check reads
	the size with stat and the header and end with head and tail.
	"""

	path: OraclePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		resolved = str(executor.resolve_path(self.path))
		result = executor.run_process_capture(
			cmd=("bash", "-c", _PDF_PARTS_SCRIPT, "bash", resolved),
			cwd=None,
			env=None,
			timeout_seconds=30.0,
		)
		lines = result.stdout.splitlines()
		if result.returncode != 0 or len(lines) != 3 or not lines[0].isdigit():
			detail = result.stderr.strip() or f"rc={result.returncode}"
			return CheckResult.failure(f"could not read PDF output {resolved}: {detail}")
		size, header, end = int(lines[0]), lines[1], lines[2]
		if size < 1024:
			return CheckResult.failure(f"PDF output {resolved} is only {size} bytes")
		if header != "pdf":
			return CheckResult.failure(f"PDF output {resolved} has no PDF header")
		if end != "eof":
			return CheckResult.failure(f"PDF output {resolved} has no EOF marker")
		return CheckResult.success(f"valid PDF output {resolved} ({size} bytes)")


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the analysis log, results.json and the three figures.

		Each output must have been written during the run, and no figure may be a copy of the one
		that comes with the repository.
		"""
		outputs = (_LOG_PATH, _RESULTS_PATH, *_FIGURE_PATHS)
		checks: list[BaseCheck] = [
			FilesWrittenDuringRunCheck(
				name="outputs_written_during_run",
				label="analysis log, results and figures",
				root=self.runtime_path(),
				patterns=outputs,
				started_at=run_start(self.context),
				min_count=len(outputs),
			),
			NoShippedCopiesCheck(
				name="figures_not_upstream_copies",
				root=self.runtime_path(_FIGURES_DIR),
				shipped=_UPSTREAM_FIGURES,
			),
			AnalysisLogCheck(
				name="scoped_analysis_log",
				path=self.runtime_path(_LOG_PATH),
				reference_path=self.ref_path("analysis.ref.json"),
			),
			AnalysisResultsCheck(
				name="fixed_corpus_results",
				observed_path=self.runtime_path(_RESULTS_PATH),
				reference_path=self.ref_path("analysis.ref.json"),
			),
		]

		for rel_path in _FIGURE_PATHS:
			checks.append(
				PdfOutputCheck(
					name=f"pdf_{Path(rel_path).stem.replace('-', '_')}",
					path=self.runtime_path(rel_path),
				)
			)
		return tuple(checks)
