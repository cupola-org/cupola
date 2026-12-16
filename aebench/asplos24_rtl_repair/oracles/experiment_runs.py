from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor, RuntimePath
from evaluator.oracles.reporting import BaseCheck, Check, CheckResult

_STATUS_PATTERN = re.compile(r'^status\s*=\s*"(?P<status>[^"]+)"\s*$', re.MULTILINE)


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


def _load_reference(path: Path, *, executor: RuntimeCheckExecutor) -> dict[str, Any]:
	data = json.loads(executor.read_file_text(path))
	if not isinstance(data, dict):
		raise ValueError("default experiment reference must be a JSON object")
	return data


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the result.toml files of the default experiment.

		The experiment directory, the expected status counts, the timeout limit and the minimum
		number of result.toml files come from default_experiment.ref.json.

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

		experiment_root = self.workspace_path(experiment_dir)

		return (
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
