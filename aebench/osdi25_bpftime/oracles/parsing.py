from __future__ import annotations

import ast
import json
import math
import re
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from evaluator.oracles.oracle_checks_runtime import (
	OraclePath,
	RuntimeCheckExecutor,
	RuntimePath,
	check_read_file_text,
	glob,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult

from .consts import SYSCALL_CONFIGURATIONS, SYSCALL_OPERATION, UPROBE_OPERATIONS

# benchmark/uprobe/benchmark.py measures the kernel side first, then bpftime.
_UPROBE_ENVIRONMENTS = ("kernel_uprobe", "userspace_uprobe")
# benchmark/uprobe/benchmark.py runs 10 iterations by default, as the paper averages 10 trials, and
# benchmark/syscall/benchmark.py always runs 10. A configuration whose victim failed in some runs
# keeps fewer samples, and at least three are needed for a mean and its noise.
_MIN_UPROBE_RUNS = 10
_MIN_SYSCALL_RUNS = 10
_MIN_SAMPLES = 3
# The summary statistics are computed from the raw samples by the scripts, so they agree up to
# floating point rounding.
_STATS_REL_TOL = 1e-9
# A traced configuration counts as traced when its mean exceeds the native mean by more than this
# many standard errors of the difference. Without an attached program the two means come from the
# same distribution, so the difference is within about two standard errors.
_ATTACHED_STANDARD_ERRORS = 3.0
_MAX_LISTED_ERRORS = 8

# The lines benchmark.py logs at the start of each side, after its probe server printed
# "Successfully started!", and at its end. The timestamp prefix is "[YYYY-MM-DD HH:MM:SS] ".
_LOG_PREFIX = r"^\[[^\]\n]+\] "
_SECTION_START = {
	"kernel_uprobe": re.compile(_LOG_PREFIX + r"Starting kernel uprobe test with (\d+) runs$"),
	"userspace_uprobe": re.compile(
		_LOG_PREFIX + r"Starting userspace uprobe test with (\d+) runs$"
	),
}
_SERVER_STARTED = {
	"kernel_uprobe": re.compile(_LOG_PREFIX + r"Kernel uprobe server started successfully$"),
	"userspace_uprobe": re.compile(_LOG_PREFIX + r"Server started successfully$"),
}
_SECTION_END = {
	"kernel_uprobe": re.compile(_LOG_PREFIX + r"Kernel uprobe test completed with results:"),
	"userspace_uprobe": re.compile(_LOG_PREFIX + r"Userspace uprobe test completed with results:"),
}
_RUN_RESULTS = re.compile(_LOG_PREFIX + r"Run (\d+) results: (\{.*\})$")
# benchmark.py logs this when the probe server never printed "Successfully started!" in 10
# seconds, and then measures the victim anyway, without the probes.
_SERVER_TIMEOUT = "WARNING: Timeout waiting for server to start"


@dataclass(frozen=True, slots=True)
class Samples:
	"""The raw samples of one configuration and their mean."""

	values: tuple[float, ...]

	@property
	def mean(self) -> float:
		return statistics.fmean(self.values)

	@property
	def standard_error(self) -> float:
		return statistics.stdev(self.values) / math.sqrt(len(self.values))


def _join(base: OraclePath, name: str) -> OraclePath:
	if isinstance(base, RuntimePath):
		return RuntimePath.from_parts(base.value, name)
	return Path(base, name)


def _load_object(text: str, label: str) -> dict[str, object]:
	try:
		value = json.loads(text)
	except json.JSONDecodeError as exc:
		raise ValueError(f"{label} is not valid JSON, {exc}") from exc
	if not isinstance(value, dict):
		raise ValueError(f"{label} does not hold a JSON object")
	return value


def _number(value: object, label: str, *, allow_zero: bool = False) -> float:
	if not isinstance(value, (int, float)) or isinstance(value, bool):
		raise ValueError(f"{label} is {value!r}, not a number")
	number = float(value)
	if not math.isfinite(number) or number < 0 or (number == 0 and not allow_zero):
		raise ValueError(f"{label} is {value!r}, not a positive finite number")
	return number


def _runs(value: object, label: str, *, minimum: int) -> int:
	if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
		raise ValueError(f"{label} is {value!r}, fewer than {minimum} runs")
	return value


def _samples(metrics: object, label: str, *, runs: int) -> Samples:
	"""Reads the raw samples of one configuration, at most one per run and at least three."""
	if not isinstance(metrics, dict):
		raise ValueError(f"{label} is {metrics!r}, not a result with raw samples")
	raw = metrics.get("raw_values")
	if not isinstance(raw, list):
		raise ValueError(f"{label} has no raw_values list ({metrics.get('status', 'no status')})")
	values = tuple(_number(item, f"{label}.raw_values[{index}]") for index, item in enumerate(raw))
	if not _MIN_SAMPLES <= len(values) <= runs:
		raise ValueError(
			f"{label} has {len(values)} raw samples for {runs} runs, expected one per run and "
			f"at least {_MIN_SAMPLES}"
		)
	return Samples(values)


def _check_statistics(
	metrics: Mapping[str, object], expected: Mapping[str, float], label: str
) -> None:
	for name, calculated in expected.items():
		observed = _number(metrics.get(name), f"{label}.{name}", allow_zero=name.startswith("std"))
		if not math.isclose(observed, calculated, rel_tol=_STATS_REL_TOL, abs_tol=1e-9):
			raise ValueError(
				f"{label}.{name} is {observed:.6g}, but its raw samples give {calculated:.6g}"
			)


def load_uprobe_results(text: str) -> tuple[int, dict[str, dict[str, Samples]]]:
	"""Reads benchmark-output.json and checks each summary against its raw samples.

	benchmark.py computes avg, min, max and the population standard deviation of each operation's
	samples. Operations outside Table 3 are not read.

	Returns:
		The number of runs, and the samples of each Table 3 operation by environment.

	Raises:
		ValueError: The file misses an environment or operation, or a summary does not match.
	"""
	root = _load_object(text, "benchmark-output.json")
	info = root.get("benchmark_info")
	if not isinstance(info, dict):
		raise ValueError("benchmark-output.json has no benchmark_info")
	runs = _runs(info.get("num_runs"), "benchmark_info.num_runs", minimum=_MIN_UPROBE_RUNS)
	observed: dict[str, dict[str, Samples]] = {}
	for environment in _UPROBE_ENVIRONMENTS:
		entries = root.get(environment)
		if not isinstance(entries, dict):
			raise ValueError(f"benchmark-output.json has no {environment} results")
		if "skipped" in entries:
			raise ValueError(f"{environment} was skipped, {entries['skipped']}")
		missing = [operation for operation in UPROBE_OPERATIONS if operation not in entries]
		if missing:
			raise ValueError(f"{environment} has no results for {', '.join(missing)}")
		observed[environment] = {}
		for operation in UPROBE_OPERATIONS:
			label = f"{environment}.{operation}"
			metrics = entries[operation]
			samples = _samples(metrics, label, runs=runs)
			assert isinstance(metrics, dict)
			mean = sum(samples.values) / len(samples.values)
			variance = sum(value**2 for value in samples.values) / len(samples.values) - mean**2
			_check_statistics(
				metrics,
				{
					"avg": mean,
					"min": min(samples.values),
					"max": max(samples.values),
					"std_dev": math.sqrt(variance) if variance > 0 else 0.0,
				},
				label,
			)
			observed[environment][operation] = samples
	return runs, observed


def load_syscall_results(text: str, label: str) -> dict[str, Samples]:
	"""Reads a syscall_benchmark_results JSON and checks each summary against its raw samples.

	benchmark/syscall/benchmark.py computes avg, median, stdev, min and max with the statistics
	module, and writes status no_data for a configuration without samples.

	Returns:
		The samples of native, kernel_tracepoint and userspace_syscall.

	Raises:
		ValueError: A configuration is missing or has no data, or a summary does not match.
	"""
	root = _load_object(text, label)
	runs = _runs(root.get("runs"), f"{label} runs", minimum=_MIN_SYSCALL_RUNS)
	entries = root.get("results")
	if not isinstance(entries, dict):
		raise ValueError(f"{label} has no results")
	observed: dict[str, Samples] = {}
	for configuration in SYSCALL_CONFIGURATIONS:
		metrics = entries.get(configuration)
		samples = _samples(metrics, configuration, runs=runs)
		assert isinstance(metrics, dict)
		_check_statistics(
			metrics,
			{
				"avg": statistics.mean(samples.values),
				"median": statistics.median(samples.values),
				"stdev": statistics.stdev(samples.values),
				"min": min(samples.values),
				"max": max(samples.values),
			},
			configuration,
		)
		observed[configuration] = samples
	return observed


def _latest_syscall_results(
	directory: OraclePath, pattern: str, executor: RuntimeCheckExecutor
) -> tuple[str, str]:
	"""Returns the name and text of the newest results file, by the timestamp in its name."""
	matches = sorted(path.name for path in glob(directory, pattern, executor=executor))
	if not matches:
		raise ValueError(f"no {pattern} in benchmark/syscall")
	name = matches[-1]
	return name, check_read_file_text(_join(directory, name), executor=executor)


def _uprobe_log_runs(log: str, environment: str) -> tuple[int, list[dict[str, object]]]:
	"""Returns the run count that a side of the log announces and the results it logged per run.

	Raises:
		ValueError: The side's start, probe server or completion line is missing.
	"""
	lines = log.splitlines()
	starts = [i for i, line in enumerate(lines) if _SECTION_START[environment].match(line)]
	if len(starts) != 1:
		raise ValueError(f"expected one start line for {environment}, found {len(starts)}")
	start = starts[0]
	match = _SECTION_START[environment].match(lines[start])
	assert match is not None
	announced = int(match.group(1))
	ends = [
		i for i, line in enumerate(lines) if i > start and _SECTION_END[environment].match(line)
	]
	if not ends:
		raise ValueError(f"the {environment} side never logged its completion")
	section = lines[start : ends[0]]
	if not any(_SERVER_STARTED[environment].match(line) for line in section):
		raise ValueError(
			f"the {environment} probe server never logged that it started, so the "
			"victim ran without its probes"
		)
	results: list[dict[str, object]] = []
	for line in section:
		run = _RUN_RESULTS.match(line)
		if run is None:
			continue
		try:
			parsed = ast.literal_eval(run.group(2))
		except (ValueError, SyntaxError) as exc:
			raise ValueError(f"run {run.group(1)} of {environment} has unreadable results") from exc
		if not isinstance(parsed, dict):
			raise ValueError(f"run {run.group(1)} of {environment} has unreadable results")
		results.append(parsed)
	return announced, results


@dataclass(frozen=True, slots=True, kw_only=True)
class UprobeResultsCheck(BaseCheck):
	"""Requires kernel and bpftime samples for every Table 3 operation in benchmark-output.json."""

	path: OraclePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			runs, _ = load_uprobe_results(check_read_file_text(self.path, executor=executor))
		except (OSError, RuntimeError, ValueError) as exc:
			return CheckResult.failure(f"benchmark/uprobe/benchmark-output.json: {exc}")
		return CheckResult.success(
			f"{runs} runs with kernel eBPF and bpftime samples for the {len(UPROBE_OPERATIONS)} "
			"Table 3 uprobe operations, each matching its summary statistics"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class UprobeLogCheck(BaseCheck):
	"""Requires the benchmark log of the run that wrote benchmark-output.json.

	benchmark.py logs each victim run's results, so every raw sample in the JSON must appear in
	the log in the same order. The log must also show that each side's probe server started,
	since benchmark.py measures the victim without probes when it did not.
	"""

	log_path: OraclePath
	results_path: OraclePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			log = check_read_file_text(self.log_path, executor=executor)
			runs, observed = load_uprobe_results(
				check_read_file_text(self.results_path, executor=executor)
			)
		except (OSError, RuntimeError, ValueError) as exc:
			return CheckResult.failure(f"benchmark/uprobe: {exc}")
		errors: list[str] = []
		if _SERVER_TIMEOUT in log:
			errors.append(f"the log says {_SERVER_TIMEOUT!r}")
		for environment in _UPROBE_ENVIRONMENTS:
			try:
				announced, logged = _uprobe_log_runs(log, environment)
			except ValueError as exc:
				errors.append(str(exc))
				continue
			if announced != runs or len(logged) != runs:
				errors.append(
					f"{environment} announced {announced} runs and logged {len(logged)}, while "
					f"benchmark-output.json has {runs}"
				)
				continue
			for operation in UPROBE_OPERATIONS:
				values = [run.get(operation) for run in logged if operation in run]
				if tuple(values) != observed[environment][operation].values:
					errors.append(
						f"{environment}.{operation} samples in the JSON differ from the log, "
						f"{list(observed[environment][operation].values)} against {values}"
					)
		if errors:
			return CheckResult.failure(
				"benchmark/uprobe/benchmark-logs.txt: " + "; ".join(errors[:_MAX_LISTED_ERRORS])
			)
		return CheckResult.success(
			f"both probe servers started and all {runs} runs of each side match the JSON samples"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class SyscallResultsCheck(BaseCheck):
	"""Requires native, kernel tracepoint and bpftime samples in the newest syscall results.

	A tracepoint program that fails to attach leaves the victim untraced, and the script still
	records its timings, so both traced configurations must also be slower than native by more
	than the noise.
	"""

	directory: OraclePath
	pattern: str

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			name, text = _latest_syscall_results(self.directory, self.pattern, executor)
			observed = load_syscall_results(text, name)
		except (OSError, RuntimeError, ValueError) as exc:
			return CheckResult.failure(f"benchmark/syscall: {exc}")
		native = observed["native"]
		errors: list[str] = []
		overheads: list[str] = []
		for configuration in ("kernel_tracepoint", "userspace_syscall"):
			traced = observed[configuration]
			difference = traced.mean - native.mean
			noise = _ATTACHED_STANDARD_ERRORS * math.hypot(
				traced.standard_error, native.standard_error
			)
			if difference <= noise:
				errors.append(
					f"{configuration} averages {traced.mean:.2f} ns against {native.mean:.2f} ns "
					f"native, a difference of {difference:.2f} ns within {noise:.2f} ns of noise, "
					"so its tracepoint program did not run"
				)
			overheads.append(f"{configuration} +{difference:.2f} ns")
		if errors:
			return CheckResult.failure(f"benchmark/syscall/{name}: " + "; ".join(errors))
		return CheckResult.success(
			f"{name}: the native, kernel tracepoint and bpftime samples match their summaries, "
			f"and both traced configurations are slower than native ({', '.join(overheads)})"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class Table3DirectionCheck(BaseCheck):
	"""Requires the comparison Table 3 reports between kernel eBPF and bpftime for each operation.

	Table 3 has bpftime faster for uprobes, uretprobes, user memory reads and writes, and hash map
	updates and deletes, and slower for the syscall tracepoint and hash map lookups. Latencies and
	speedups vary with the CPU and the kernel, so only which side is faster is compared, on the
	mean of the samples.
	"""

	uprobe_results: OraclePath
	syscall_directory: OraclePath
	syscall_pattern: str
	reference: Mapping[str, Mapping[str, float]]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			_, uprobe = load_uprobe_results(
				check_read_file_text(self.uprobe_results, executor=executor)
			)
			name, text = _latest_syscall_results(
				self.syscall_directory, self.syscall_pattern, executor
			)
			syscall = load_syscall_results(text, name)
		except (OSError, RuntimeError, ValueError) as exc:
			return CheckResult.failure(f"cannot compare with Table 3: {exc}")
		means = {
			operation: (
				uprobe["kernel_uprobe"][operation].mean,
				uprobe["userspace_uprobe"][operation].mean,
			)
			for operation in UPROBE_OPERATIONS
		}
		means[SYSCALL_OPERATION] = (
			syscall["kernel_tracepoint"].mean,
			syscall["userspace_syscall"].mean,
		)
		errors: list[str] = []
		observed: list[str] = []
		for operation, (kernel, bpftime) in means.items():
			paper = self.reference[operation]
			paper_faster = paper["bpftime_ns"] < paper["ebpf_ns"]
			ratio = kernel / bpftime
			observed.append(f"{operation} {ratio:.2f}x")
			if (bpftime < kernel) != paper_faster:
				errors.append(
					f"{operation}: kernel eBPF {kernel:.2f} ns, bpftime {bpftime:.2f} ns, while "
					f"Table 3 has bpftime {'faster' if paper_faster else 'slower'} "
					f"({paper['ebpf_ns']:g} against {paper['bpftime_ns']:g} ns)"
				)
		if errors:
			return CheckResult.failure("Table 3 mismatch: " + "; ".join(errors))
		return CheckResult.success(
			f"all {len(means)} operations compare as in Table 3, kernel over bpftime "
			+ ", ".join(observed)
		)


def load_table3(text: str, operations: Sequence[str]) -> dict[str, dict[str, float]]:
	"""Reads the paper's Table 3 latencies, in ns, for each operation.

	Raises:
		ValueError: An operation is missing or has the same latency on both sides.
	"""
	root = _load_object(text, "table3.paper.json")
	entries = root.get("operations")
	if not isinstance(entries, dict):
		raise ValueError("table3.paper.json has no operations")
	table: dict[str, dict[str, float]] = {}
	for operation in operations:
		entry = entries.get(operation)
		if not isinstance(entry, dict):
			raise ValueError(f"table3.paper.json has no entry for {operation}")
		row = {
			side: _number(entry.get(side), f"{operation}.{side}")
			for side in ("ebpf_ns", "bpftime_ns")
		}
		if row["ebpf_ns"] == row["bpftime_ns"]:
			raise ValueError(f"table3.paper.json has equal latencies for {operation}")
		table[operation] = row
	return table
