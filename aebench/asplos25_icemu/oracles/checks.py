from __future__ import annotations

import json
import math
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from evaluator.oracles.freshness import read_sha256
from evaluator.oracles.oracle_checks_runtime import (
	RuntimeCheckExecutor,
	RuntimePath,
	check_read_file_text,
	glob,
	run_check_process_capture,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult

from .consts import nacho_power_result_name, reference_result_name


def _parse_metrics(text: str, label: str) -> dict[str, float]:
	metrics: dict[str, float] = {}
	for line in text.splitlines():
		if not line.strip():
			continue
		if ":" not in line:
			raise ValueError(f"{label}: malformed line {line!r}")
		key, raw_value = line.split(":", 1)
		key = key.strip()
		if not key or key in metrics:
			raise ValueError(f"{label}: empty or duplicate metric {key!r}")
		try:
			value = float(raw_value.strip())
		except ValueError as exc:
			raise ValueError(f"{label}: non-numeric {key} value {raw_value!r}") from exc
		if not math.isfinite(value) or value < 0:
			raise ValueError(f"{label}: invalid {key} value {value}")
		metrics[key] = value
	if metrics.get("cycles", 0) <= 0:
		raise ValueError(f"{label}: missing positive cycles metric")
	return metrics


def _within_rel_tol(observed: float, expected: float, rel_tol: float) -> bool:
	return abs(observed - expected) <= max(abs(expected) * rel_tol, 1e-9)


@dataclass(frozen=True, slots=True, kw_only=True)
class PatchedClangCheck(BaseCheck):
	"""Requires that the clang at path runs, reports version, and is not the LLVM release binary.

	The release clang names release_revision, the llvm-project commit it was built from, in its
	version line. A clang built from the artifact's patched sources names the checkout's commit or
	none, and prints "Initialized passes" before that line, so the check reads the first line that
	starts with "clang version".
	"""

	path: RuntimePath
	version: str
	release_revision: str

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Runs clang --version and checks its version line."""
		try:
			result = run_check_process_capture(
				cmd=(str(self.path), "--version"),
				cwd=None,
				env=None,
				timeout_seconds=60.0,
				executor=executor,
			)
		except (OSError, RuntimeError, ValueError) as exc:
			return CheckResult.failure(f"could not run {self.path}: {exc}")
		lines = [line.strip() for line in result.stdout.splitlines()]
		version_line = next((line for line in lines if line.startswith("clang version")), "")
		if result.returncode != 0 or not version_line.startswith(f"clang version {self.version}"):
			return CheckResult.failure(
				f"{self.path} --version exited {result.returncode} and printed {lines[:3]!r}, "
				f"expected clang version {self.version}",
				stdout=result.stdout,
				stderr=result.stderr,
			)
		if self.release_revision in version_line:
			return CheckResult.failure(
				f"{self.path} is the LLVM release binary, not a build of the patched sources "
				f"({version_line!r})"
			)
		return CheckResult.success(f"patched clang runs, {version_line!r}")


@dataclass(frozen=True, slots=True, kw_only=True)
class ReplayCacheElfsDifferCheck(BaseCheck):
	"""Requires that each replay-cache ELF differs from the uninstrumented ELF of its benchmark and
	optimization level.

	The patched clang adds ReplayCache instructions, so an identical pair was not built with it. A
	missing ELF fails the check.
	"""

	root: RuntimePath
	benchmarks: tuple[str, ...]
	opt_levels: tuple[str, ...]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Hashes every pair of ELFs and lists the pairs that are missing or identical."""
		pairs = [
			(
				f"{benchmark}/build-replay-cache-{opt}/{benchmark}.elf",
				f"{benchmark}/build-uninstrumented-{opt}/{benchmark}.elf",
			)
			for benchmark in self.benchmarks
			for opt in self.opt_levels
		]
		try:
			digests = read_sha256(self.root, [rel for pair in pairs for rel in pair], executor)
		except OSError as exc:
			return CheckResult.failure(f"could not hash the benchmark ELFs: {exc}")
		missing = sorted(rel for pair in pairs for rel in pair if rel not in digests)
		if missing:
			return CheckResult.failure(f"missing {len(missing)} ELF(s): {missing[:8]}")
		identical = [replay for replay, plain in pairs if digests[replay] == digests[plain]]
		if identical:
			return CheckResult.failure(
				f"{len(identical)} replay-cache ELF(s) equal their uninstrumented build: "
				f"{identical[:8]}"
			)
		return CheckResult.success(
			f"all {len(pairs)} replay-cache ELFs differ from their uninstrumented builds"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class ExpectedFilesCheck(BaseCheck):
	root: RuntimePath
	pattern: str
	expected_relative_paths: tuple[str, ...]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			observed_paths = glob(self.root, self.pattern, executor=executor)
		except (OSError, RuntimeError, ValueError) as exc:
			return CheckResult.failure(f"could not inspect generated files: {exc}")

		expected = set(self.expected_relative_paths)
		depths = {len(Path(relative).parts) for relative in expected}
		if len(depths) != 1:
			return CheckResult.failure("expected paths must have a uniform depth")
		depth = depths.pop()
		observed = {"/".join(path.parts[-depth:]) for path in observed_paths}
		missing = sorted(expected - observed)
		if missing:
			return CheckResult.failure(
				f"missing {len(missing)}/{len(expected)} expected files: {missing[:8]}"
			)
		return CheckResult.success(message=f"all {len(expected)} expected files are present")


@dataclass(frozen=True, slots=True, kw_only=True)
class ResultSetCheck(BaseCheck):
	logs_dir: RuntimePath
	expected_names: tuple[str, ...]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			observed = {path.name for path in glob(self.logs_dir, "*-final", executor=executor)}
		except (OSError, RuntimeError, ValueError) as exc:
			return CheckResult.failure(f"could not list final benchmark results: {exc}")

		expected = set(self.expected_names)
		missing = sorted(expected - observed)
		if missing:
			return CheckResult.failure(
				f"missing {len(missing)}/{len(expected)} final results: {missing[:8]}"
			)
		return CheckResult.success(
			message=f"complete {len(expected)}-result benchmark matrix is present"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class ResultsParseableCheck(BaseCheck):
	logs_dir: RuntimePath
	expected_names: tuple[str, ...]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		errors: list[str] = []
		for filename in self.expected_names:
			path = RuntimePath.from_parts(self.logs_dir.value, filename)
			try:
				_parse_metrics(check_read_file_text(path, executor=executor), filename)
			except (OSError, RuntimeError, ValueError) as exc:
				errors.append(str(exc))
				if len(errors) == 8:
					break
		if errors:
			return CheckResult.failure("invalid benchmark results: " + "; ".join(errors))
		return CheckResult.success(
			message=f"all {len(self.expected_names)} benchmark results contain positive cycles"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class EvaluationCheck(BaseCheck):
	logs_dir: RuntimePath
	reference_path: Path

	def _read_metrics(
		self,
		filename: str,
		*,
		executor: RuntimeCheckExecutor,
	) -> dict[str, float]:
		text = check_read_file_text(
			RuntimePath.from_parts(self.logs_dir.value, filename),
			executor=executor,
		)
		return _parse_metrics(text, filename)

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Compares the -Os benchmark results with refs/evaluation.ref.json and checks the NACHO
		runtime trend.

		Each metric of each benchmark and system in the reference must match within
		relative_tolerance. Averaged over the benchmarks, NACHO's cycles normalized to plain_c must
		be below those of clank, prowl and replay_cache. For each power-failure run, NACHO's
		re-execution overhead in percent over its continuous run must match the reference within
		power_reexecution_abs_tolerance. The failure lists up to 8 mismatches.
		"""
		try:
			reference = json.loads(self.reference_path.read_text(encoding="utf-8"))
			if not isinstance(reference, dict) or not isinstance(reference.get("runs"), dict):
				raise ValueError("reference runs must be an object")
		except (OSError, json.JSONDecodeError, ValueError) as exc:
			return CheckResult.failure(f"could not read evaluation reference: {exc}")

		try:
			rel_tol = float(reference["relative_tolerance"])
		except (KeyError, TypeError, ValueError) as exc:
			return CheckResult.failure(f"invalid relative tolerance: {exc}")
		observed_runs: dict[str, dict[str, dict[str, float]]] = {}
		errors: list[str] = []

		for benchmark, systems in reference["runs"].items():
			if not isinstance(benchmark, str) or not isinstance(systems, dict):
				return CheckResult.failure(
					"reference run entries must map benchmark names to systems"
				)
			observed_runs[benchmark] = {}
			for system, expected_metrics in systems.items():
				if not isinstance(system, str) or not isinstance(expected_metrics, dict):
					return CheckResult.failure(
						f"reference systems for {benchmark} must map names to metrics"
					)
				try:
					filename = reference_result_name(benchmark, system)
					metrics = self._read_metrics(filename, executor=executor)
				except (KeyError, OSError, RuntimeError, ValueError) as exc:
					errors.append(f"{benchmark}/{system}: {exc}")
					continue
				observed_runs[benchmark][system] = metrics
				for metric, expected in expected_metrics.items():
					observed = metrics.get(metric)
					if observed is None:
						errors.append(f"{filename}: missing {metric}")
					else:
						try:
							expected_value = float(expected)
						except (TypeError, ValueError):
							errors.append(f"{filename}: invalid reference value for {metric}")
							continue
						if not _within_rel_tol(observed, expected_value, rel_tol):
							errors.append(
								f"{filename}: {metric} {observed:g} != {expected} "
								f"(rel_tol {rel_tol})"
							)
				if len(errors) >= 8:
					return CheckResult.failure("evaluation mismatch: " + "; ".join(errors))

		try:
			mean_normalized_cycles = {
				system: sum(
					observed_runs[benchmark][system]["cycles"]
					/ observed_runs[benchmark]["plain_c"]["cycles"]
					for benchmark in observed_runs
				)
				/ len(observed_runs)
				for system in ("clank", "prowl", "replay_cache", "nacho", "nacho_oracle")
			}
		except (KeyError, ZeroDivisionError) as exc:
			return CheckResult.failure(f"could not evaluate runtime trend: missing {exc}")

		for baseline in ("clank", "prowl", "replay_cache"):
			if mean_normalized_cycles["nacho"] >= mean_normalized_cycles[baseline]:
				errors.append(
					f"NACHO mean normalized cycles {mean_normalized_cycles['nacho']:.3f} "
					f"not below {baseline} {mean_normalized_cycles[baseline]:.3f}"
				)

		try:
			power_abs_tol = float(reference["power_reexecution_abs_tolerance"])
			power_runs = reference["power_reexecution_percent"]
			if not isinstance(power_runs, dict):
				raise TypeError("power_reexecution_percent must be an object")
		except (KeyError, TypeError, ValueError) as exc:
			return CheckResult.failure(f"invalid power-failure reference: {exc}")
		for benchmark, durations in power_runs.items():
			if not isinstance(benchmark, str) or not isinstance(durations, dict):
				errors.append("invalid power-failure benchmark entry")
				continue
			try:
				base = observed_runs[benchmark]["nacho"]["cycles"]
			except KeyError:
				errors.append(f"{benchmark}: missing NACHO baseline")
				continue
			for raw_duration, expected in durations.items():
				try:
					duration = int(raw_duration)
					filename = nacho_power_result_name(benchmark, duration)
					observed = (
						self._read_metrics(filename, executor=executor)["cycles"] / base - 1
					) * 100
				except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
					filename = f"{benchmark} power-failure result {raw_duration}"
					errors.append(f"{filename}: {exc}")
					continue
				if abs(observed - float(expected)) > power_abs_tol:
					errors.append(
						f"{filename}: re-execution {observed:.3f}% != {expected}% "
						f"(abs_tol {power_abs_tol})"
					)
				if len(errors) >= 8:
					break

		if errors:
			return CheckResult.failure("evaluation mismatch: " + "; ".join(errors[:8]))
		return CheckResult.success(
			message=(
				"main -Os metrics and power-failure results match reference; "
				"NACHO preserves the lower mean-runtime trend"
			)
		)


def _execution_times(cells: list[Any]) -> Iterator[datetime]:
	"""Yields the cell execution times that nbclient records in each code cell's metadata.

	nbclient, which nbconvert --execute uses, stores the times as UTC ISO strings under
	metadata.execution. Values that are not such times are skipped.
	"""
	for cell in cells:
		execution = cell.get("metadata", {}).get("execution", {})
		if not isinstance(execution, dict):
			continue
		for value in execution.values():
			if not isinstance(value, str):
				continue
			try:
				moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
			except ValueError:
				continue
			yield moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecutedNotebooksCheck(BaseCheck):
	"""Requires that each notebook was executed during the run without errors.

	Every code cell needs an execution count and no error output. The repository commits its
	notebooks already executed, so each notebook must also hold the cell execution times nbclient
	records, all at or after started_at. A copy of a committed notebook has no such times.
	"""

	paths: tuple[tuple[str, RuntimePath], ...]
	started_at: datetime | None

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Reads each notebook and checks its code cells and their execution times."""
		if self.started_at is None:
			return CheckResult.failure(
				"no run start is known, so the notebooks cannot be shown to come from a run"
			)
		start = int(self.started_at.timestamp())
		errors: list[str] = []
		for label, path in self.paths:
			try:
				notebook = json.loads(check_read_file_text(path, executor=executor))
			except (OSError, RuntimeError, json.JSONDecodeError) as exc:
				errors.append(f"{label}: {exc}")
				continue
			code_cells = [
				cell
				for cell in notebook.get("cells", [])
				if cell.get("cell_type") == "code" and "".join(cell.get("source", [])).strip()
			]
			if not code_cells or any(cell.get("execution_count") is None for cell in code_cells):
				errors.append(f"{label}: contains unexecuted code cells")
			if any(
				output.get("output_type") == "error"
				for cell in code_cells
				for output in cell.get("outputs", [])
			):
				errors.append(f"{label}: contains an error output")
			times = list(_execution_times(code_cells))
			if not times:
				errors.append(f"{label}: records no cell execution times")
			elif int(min(times).timestamp()) < start:
				errors.append(
					f"{label}: cells executed at {min(times).isoformat()}, before the run started"
				)

		if errors:
			return CheckResult.failure("notebook execution incomplete: " + "; ".join(errors))
		return CheckResult.success(
			message=f"all {len(self.paths)} notebooks executed during the run without errors"
		)
