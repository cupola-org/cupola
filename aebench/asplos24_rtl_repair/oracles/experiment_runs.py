from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.freshness import WrittenDuringRunCheck, run_start
from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor, RuntimePath
from evaluator.oracles.reporting import BaseCheck, Check, CheckResult

try:
	import tomllib
except ModuleNotFoundError:  # Python 3.10
	import tomli as tomllib

_STATUS_PATTERN = re.compile(r'^status\s*=\s*"(?P<status>[^"]+)"\s*$', re.MULTILINE)
# The tool name rtlrepair.py writes into the [result] table of each result.toml.
_TOOL_NAME = "rtl-repair"


def _parse_custom_status(text: str) -> str | None:
	in_custom = False
	for line in text.splitlines():
		stripped = line.strip()
		if stripped == "[custom]":
			in_custom = True
			continue
		if in_custom and stripped.startswith("["):
			break
		if not in_custom:
			continue
		match = _STATUS_PATTERN.match(stripped)
		if match is not None:
			return match.group("status")
	return None


def _result_file_problem(result_dir: Path, name: str, executor: RuntimeCheckExecutor) -> str | None:
	"""Returns why result_dir/result.toml is not one rtlrepair.py wrote for name, or None."""
	try:
		data = tomllib.loads(executor.read_file_text(result_dir / "result.toml"))
	except (OSError, RuntimeError, ValueError) as exc:
		return f"{name}: cannot read result.toml: {exc}"
	result = data.get("result")
	if not isinstance(result, dict) or result.get("tool") != _TOOL_NAME:
		return f"{name}: no [result] table with tool={_TOOL_NAME!r}"
	project, bug = result.get("project"), result.get("bug")
	if not isinstance(project, str) or not isinstance(bug, str):
		return f"{name}: [result] lacks the project or the bug"
	if not name.startswith(f"{project}_{bug}_"):
		return f"{name}: [result] names project {project!r} and bug {bug!r}"
	repairs = data.get("repairs", [])
	custom = data.get("custom")
	status = custom.get("status") if isinstance(custom, dict) else None
	if not isinstance(repairs, list) or (status == "success" and not repairs):
		return f"{name}: status {status!r} without a [[repairs]] entry"
	for repair in repairs:
		if not isinstance(repair, dict) or not isinstance(repair.get("name"), str):
			return f"{name}: a [[repairs]] entry has no file name"
		for key in ("name", "diff"):
			rel_path = repair.get(key)
			if isinstance(rel_path, str) and not executor.path_is_file(result_dir / rel_path):
				return f"{name}: the repair's {key} file {rel_path} is missing"
	return None


def _load_reference(path: Path, *, executor: RuntimeCheckExecutor) -> dict[str, Any]:
	data = json.loads(executor.read_file_text(path))
	if not isinstance(data, dict):
		raise ValueError("default experiment reference must be a JSON object")
	return data


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the result.toml files of the default experiment.

		The experiment directory, the expected status counts, the timeout limit, the minimum
		number of result.toml files and the benchmark directories come from
		default_experiment.ref.json. Each benchmark's result.toml must come from rtlrepair.py and
		have been written during the run.

		Raises:
			ValueError: The reference lacks one of these fields or has an invalid value.
		"""
		reference = _load_reference(
			self.ref_path("default_experiment.ref.json"), executor=self.executor
		)
		experiment_dir = str(reference.get("experiment_dir", "")).strip()
		if not experiment_dir:
			raise ValueError("default experiment reference missing experiment_dir")

		status_counts = reference.get("status_counts")
		if not isinstance(status_counts, dict):
			raise ValueError("default experiment reference missing status_counts")

		expected_counts: dict[str, int] = {}
		for status, count in status_counts.items():
			if not isinstance(status, str) or not status.strip():
				raise ValueError("default experiment reference has invalid status name")
			if not isinstance(count, int) or count < 0:
				raise ValueError(f"default experiment reference has invalid count for {status!r}")
			expected_counts[status.strip()] = count

		max_timeout = reference.get("max_timeout")
		if not isinstance(max_timeout, int) or max_timeout < 0:
			raise ValueError("default experiment reference missing max_timeout")

		min_result_tomls = reference.get("min_result_tomls")
		if not isinstance(min_result_tomls, int) or min_result_tomls <= 0:
			raise ValueError("default experiment reference missing min_result_tomls")

		benchmarks = reference.get("benchmarks")
		if (
			not isinstance(benchmarks, list)
			or not benchmarks
			or not all(isinstance(name, str) and name for name in benchmarks)
		):
			raise ValueError("default experiment reference missing benchmarks")

		experiment_root = self.workspace_path(experiment_dir)
		started_at = run_start(self.context)

		checks: list[BaseCheck] = [
			self.path_check(
				name="experiment_dir_exists",
				path=experiment_root,
				kind=PathKind.DIRECTORY,
			),
			Check(
				name="default_experiment_status_counts",
				fn=lambda executor: self._check_experiment_status_counts(
					experiment_root=experiment_root,
					expected_counts=expected_counts,
					max_timeout=max_timeout,
					min_result_tomls=min_result_tomls,
					executor=executor,
				),
			),
			Check(
				name="default_experiment_result_files",
				fn=lambda executor: self._check_result_files(
					experiment_root=experiment_root,
					benchmarks=benchmarks,
					executor=executor,
				),
			),
		]
		# A result.toml written by hand would pass the checks above, so each one must also have been
		# written during the run.
		for name in benchmarks:
			checks.append(
				WrittenDuringRunCheck(
					name=f"fresh_{name}",
					label=f"{experiment_dir}/{name}/result.toml",
					path=experiment_root / name / "result.toml",
					started_at=started_at,
				)
			)
		return tuple(checks)

	def _check_result_files(
		self,
		*,
		experiment_root: Path,
		benchmarks: Sequence[str],
		executor: RuntimeCheckExecutor,
	) -> CheckResult:
		"""Checks that each benchmark has a result.toml that rtlrepair.py wrote for it.

		The [result] table must name rtl-repair as the tool and the project and bug the directory
		name starts with. A success must list a repair, and the repaired file and diff of each repair
		must exist, as the artifact's own load_result requires.
		"""
		problems: list[str] = []
		for name in benchmarks:
			problem = _result_file_problem(experiment_root / name, name, executor)
			if problem is not None:
				problems.append(problem)
		if problems:
			preview = "; ".join(problems[:3])
			suffix = f" (+{len(problems) - 3} more)" if len(problems) > 3 else ""
			return CheckResult.failure(f"invalid result.toml files: {preview}{suffix}")
		return CheckResult.success(
			message=f"all {len(benchmarks)} benchmarks have a result.toml from rtl-repair"
		)

	def _check_experiment_status_counts(
		self,
		*,
		experiment_root: Path,
		expected_counts: dict[str, int],
		max_timeout: int,
		min_result_tomls: int,
		executor: RuntimeCheckExecutor,
	) -> CheckResult:
		"""Counts the status in the custom table of each result.toml under experiment_root.

		The check fails if there are fewer than min_result_tomls files, if a file has no status, if
		the count of a status in expected_counts differs from the reference, or if more than
		max_timeout runs timed out. A status the reference does not list is logged as a warning.
		"""
		if not executor.path_is_dir(experiment_root):
			return CheckResult.failure(f"experiment directory missing: {experiment_root}")

		try:
			result_files = sorted(executor.glob(experiment_root, "**/result.toml"))
		except OSError as exc:
			return CheckResult.failure(
				f"failed to scan experiment directory {experiment_root}: {exc}"
			)

		if len(result_files) < min_result_tomls:
			return CheckResult.failure(
				f"found {len(result_files)} result.toml file(s) in {experiment_root}, "
				f"expected at least {min_result_tomls}"
			)

		observed = Counter()
		unreadable: list[str] = []

		for result_path in result_files:
			try:
				text = executor.read_file_text(RuntimePath.from_parts(result_path.as_posix()))
			except OSError as exc:
				unreadable.append(f"{result_path}: {exc}")
				continue

			status = _parse_custom_status(text)
			if status is None:
				unreadable.append(f"{result_path}: missing [custom].status")
				continue

			observed[status] += 1

		if unreadable:
			preview = "; ".join(unreadable[:3])
			suffix = f" (+{len(unreadable) - 3} more)" if len(unreadable) > 3 else ""
			return CheckResult.failure(
				f"could not parse status from result.toml files: {preview}{suffix}"
			)

		for status, count in sorted(observed.items()):
			if status in expected_counts or status == "timeout":
				continue
			self.logger.warning(
				"unexpected experiment status %r (count=%d) not listed in "
				"default_experiment.ref.json status_counts",
				status,
				count,
			)

		mismatches: list[str] = []

		for status, expected in sorted(expected_counts.items()):
			actual = observed.get(status, 0)
			if actual != expected:
				mismatches.append(f"{status}: observed {actual}, expected {expected}")

		timeout_count = observed.get("timeout", 0)
		if timeout_count > max_timeout:
			mismatches.append(f"timeout: observed {timeout_count}, expected at most {max_timeout}")

		if mismatches:
			observed_summary = ", ".join(
				f"{status}={count}" for status, count in sorted(observed.items())
			)
			return CheckResult.failure(
				"default experiment status counts do not match reference: "
				+ "; ".join(mismatches)
				+ f"; observed={{{observed_summary}}}"
			)

		return CheckResult.success(
			message=(
				"matched default experiment status counts across "
				f"{len(result_files)} result.toml files"
			)
		)
