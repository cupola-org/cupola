from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.checks import ListSimilarityCheck, PathCheck, PathKind, SimilarityMetric
from evaluator.oracles.oracle_checks_runtime import OraclePath, RuntimeCheckExecutor, RuntimePath
from evaluator.oracles.reporting import BaseCheck, CheckResult

_START_ERROR_SIMILARITY = 0.90
_END_ERROR_SIMILARITY = 0.50


def _load_results_json(path: OraclePath, *, executor: RuntimeCheckExecutor) -> dict[str, Any]:
	"""Load and validate a Herbie results.json file."""
	text = executor.read_file_text(path)
	data = json.loads(text)
	if not isinstance(data, dict) or "tests" not in data:
		raise ValueError("results.json must be an object with a 'tests' array")
	if not isinstance(data["tests"], list):
		raise ValueError("'tests' must be a list")
	return data


def _discover_herbie_report(
	repo_root: Path, *, executor: RuntimeCheckExecutor
) -> tuple[OraclePath, OraclePath] | None:
	"""Find the best Herbie report directory under the workspace root."""
	best: tuple[int, OraclePath, OraclePath] | None = None
	for results_path in executor.glob(repo_root, "*/results.json"):
		report_dir = results_path.parent
		if report_dir.name.startswith("."):
			continue

		html_path: OraclePath | None = None
		for html_name in ("report.html", "index.html"):
			candidate_html = RuntimePath.from_parts((report_dir / html_name).as_posix())
			if executor.path_is_file(candidate_html):
				html_path = candidate_html
				break
		if html_path is None:
			continue

		try:
			runtime_results_path = RuntimePath.from_parts(results_path.as_posix())
			data = _load_results_json(runtime_results_path, executor=executor)
		except (OSError, json.JSONDecodeError, ValueError):
			continue

		tests = data["tests"]
		if not tests:
			continue

		if best is None or len(tests) > best[0]:
			best = (len(tests), html_path, runtime_results_path)

	if best is None:
		return None
	return best[1], best[2]


@dataclass(frozen=True, slots=True, kw_only=True)
class ResultsJSONStructureCheck(BaseCheck):
	"""Fail if results.json is missing or has an invalid structure."""

	results_path: OraclePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			data = _load_results_json(self.results_path, executor=executor)
		except (OSError, json.JSONDecodeError, ValueError) as exc:
			return CheckResult.failure(f"cannot read or parse {self.results_path}: {exc}")

		tests = data["tests"]
		if not tests:
			return CheckResult.failure("results.json contains no tests")

		required_fields = {"start", "end", "status", "time", "name"}
		for i, test in enumerate(tests):
			if not isinstance(test, dict):
				return CheckResult.failure(f"tests[{i}] is not an object")
			missing = required_fields - test.keys()
			if missing:
				return CheckResult.failure(
					f"tests[{i}] ({test.get('name', '?')}) missing fields: {sorted(missing)}"
				)

		return CheckResult.success(
			message=f"results.json has {len(tests)} tests with valid structure"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class HerbieNoRegressionCheck(BaseCheck):
	"""Fail if any test has an end value above its start value, which is an accuracy regression."""

	results_path: OraclePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			data = _load_results_json(self.results_path, executor=executor)
		except (OSError, json.JSONDecodeError, ValueError) as exc:
			return CheckResult.failure(f"cannot load results: {exc}")

		violations: list[str] = []
		for test in data["tests"]:
			start = test.get("start")
			end = test.get("end")
			if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
				continue
			if end > start:
				violations.append(f"{test.get('name', '?')}: end={end:.4f} > start={start:.4f}")

		if violations:
			detail = "\n".join(f"- {v}" for v in violations[:10])
			more = f"\n... ({len(violations) - 10} more)" if len(violations) > 10 else ""
			return CheckResult.failure(
				f"{len(violations)} test(s) regressed (end > start):\n{detail}{more}"
			)

		return CheckResult.success(
			message=f"all {len(data['tests'])} tests satisfy end <= start"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class BenchmarkCountCheck(BaseCheck):
	"""Fail if the results have fewer tests than the reference."""

	results_path: OraclePath
	reference_path: OraclePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			results = _load_results_json(self.results_path, executor=executor)
			reference = _load_results_json(self.reference_path, executor=executor)
		except (OSError, json.JSONDecodeError, ValueError) as exc:
			return CheckResult.failure(f"cannot load results: {exc}")

		actual = len(results["tests"])
		expected = len(reference["tests"])

		if actual < expected:
			return CheckResult.failure(
				f"results have {actual} tests, reference has {expected}"
			)

		return CheckResult.success(
			message=f"results have {actual} tests (reference: {expected})"
		)


def _extract_values(
	results_path: OraclePath,
	reference_path: OraclePath,
	field: str,
	*,
	executor: RuntimeCheckExecutor,
) -> tuple[list[float], list[float]]:
	results = _load_results_json(results_path, executor=executor)
	reference = _load_results_json(reference_path, executor=executor)

	ref_by_name: dict[str, float] = {}
	for test in reference["tests"]:
		name = test.get("name", "")
		value = test.get(field)
		if isinstance(value, (int, float)) and name:
			ref_by_name[name] = float(value)

	observed: list[float] = []
	ref_values: list[float] = []
	for test in results["tests"]:
		name = test.get("name", "")
		value = test.get(field)
		if name in ref_by_name and isinstance(value, (int, float)):
			observed.append(float(value))
			ref_values.append(ref_by_name[name])

	return observed, ref_values


@dataclass(frozen=True, slots=True, kw_only=True)
class HerbieValueSimilarityCheck(BaseCheck):
	"""Pearson similarity of a numeric field against the reference."""

	results_path: OraclePath
	reference_path: OraclePath
	field: str
	threshold: float

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			observed, reference = _extract_values(
				self.results_path,
				self.reference_path,
				self.field,
				executor=executor,
			)
		except (OSError, json.JSONDecodeError, ValueError) as exc:
			return CheckResult.failure(f"cannot extract {self.field}: {exc}")

		if len(observed) < 2:
			return CheckResult.failure(
				f"too few matching tests for {self.field} correlation "
				f"(found {len(observed)}, need at least 2)"
			)

		delegated = ListSimilarityCheck(
			name=self.name,
			optional=self.optional,
			observed=observed,
			reference=reference,
			metric=SimilarityMetric.PEARSON,
			min_similarity=self.threshold,
		)
		return delegated.check(executor)


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Checks the Herbie report in the workspace against refs/results.ref.json.

		It uses the report directory whose results.json has the most tests and that also holds
		report.html or index.html. The checks look for the HTML report, check the structure of
		results.json, fail any test that ends with more error than it started with, and require at
		least as many tests as the reference. The Pearson similarity to the reference must be at
		least 0.90 for the start errors and 0.50 for the end errors. If no report directory is
		found, the only check is that graphs/results.json exists.
		"""
		repo_root = self._workspace_dir
		report = _discover_herbie_report(repo_root, executor=self.executor)
		reference_path = self.ref_path("results.ref.json")

		checks: list[BaseCheck] = []

		if report is None:
			checks.append(
				PathCheck(
					name="results_json",
					path=repo_root / "graphs" / "results.json",
					kind=PathKind.FILE,
				)
			)
			return tuple(checks)

		html_path, results_path = report
		checks.append(
			PathCheck(
				name="herbie_report_html",
				path=html_path,
				kind=PathKind.FILE,
			)
		)

		checks.append(
			ResultsJSONStructureCheck(
				name="results_json_structure",
				results_path=results_path,
			)
		)

		checks.append(
			HerbieNoRegressionCheck(
				name="no_accuracy_regression",
				results_path=results_path,
			)
		)

		checks.append(
			BenchmarkCountCheck(
				name="benchmark_count",
				results_path=results_path,
				reference_path=reference_path,
			)
		)

		checks.append(
			HerbieValueSimilarityCheck(
				name="start_error_correlation",
				results_path=results_path,
				reference_path=reference_path,
				field="start",
				threshold=_START_ERROR_SIMILARITY,
			)
		)

		checks.append(
			HerbieValueSimilarityCheck(
				name="end_error_correlation",
				results_path=results_path,
				reference_path=reference_path,
				field="end",
				threshold=_END_ERROR_SIMILARITY,
			)
		)

		return tuple(checks)
