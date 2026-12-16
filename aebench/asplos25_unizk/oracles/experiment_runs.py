from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor
from evaluator.oracles.reporting import BaseCheck, CheckResult

from .consts import (
	FULL_RESULTS_REF,
	METRIC_KEYS,
	REFERENCE_LABELS,
	REQUIRED_SIM_LOGS,
	REQUIRED_WORKLOADS,
	RESULTS_REF,
	find_repo_root,
)

_METRIC_PATTERNS: dict[str, re.Pattern[str]] = {
	"memory_system_cycles": re.compile(
		r"(?:^|\n)\s*memory_system_cycles:\s*([0-9]+)",
		re.MULTILINE,
	),
	"total_num_read_requests": re.compile(
		r"(?:^|\n)\s*total_num_read_requests:\s*([0-9]+)",
		re.MULTILINE,
	),
	"total_num_write_requests": re.compile(
		r"(?:^|\n)\s*total_num_write_requests:\s*([0-9]+)",
		re.MULTILINE,
	),
	"s_total_mem_req": re.compile(
		r"(?:^|\n)\s*s_total_mem_req:\s*([0-9]+)",
		re.MULTILINE,
	),
}

_ALLOWED_WORKLOADS = frozenset(REQUIRED_WORKLOADS)


def _parse_sim_log(path: Path) -> dict[str, int] | None:
	"""Parse Ramulator2 summary metrics from a UniZK simulation .log file."""
	try:
		text = path.read_text(encoding="utf-8", errors="replace")
	except OSError:
		return None

	metrics: dict[str, int] = {}
	for key, pattern in _METRIC_PATTERNS.items():
		match = pattern.search(text)
		if match is None:
			return None
		metrics[key] = int(match.group(1))
	return metrics


def _load_reference(path: Path) -> dict[str, Any]:
	data = json.loads(path.read_text(encoding="utf-8"))
	if not isinstance(data, dict):
		raise ValueError("simulation metrics reference must be a JSON object")
	workloads = data.get("workloads")
	if not isinstance(workloads, dict) or not workloads:
		raise ValueError("simulation metrics reference missing workloads")
	return data


@dataclass(frozen=True, slots=True, kw_only=True)
class SimulationLogsPresentCheck(BaseCheck):
	"""Fail unless every required simulation log exists and parses."""

	repo_root: Path
	required_logs: tuple[str, ...]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		missing: list[str] = []
		unparsable: list[str] = []

		for name in self.required_logs:
			path = self.repo_root / name
			if not path.is_file():
				missing.append(name)
				continue
			if _parse_sim_log(path) is None:
				unparsable.append(name)

		if missing or unparsable:
			parts: list[str] = []
			if missing:
				parts.append("missing: " + ", ".join(missing))
			if unparsable:
				parts.append(
					"unparsable (need memory_system_cycles / read / write / "
					"s_total_mem_req): " + ", ".join(unparsable)
				)
			return CheckResult.failure("; ".join(parts))

		return CheckResult.success(
			message=f"found and parsed {len(self.required_logs)} simulation log(s)"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferenceWorkloadsExactCheck(BaseCheck):
	"""Fail unless the reference workloads match REQUIRED_WORKLOADS exactly."""

	reference_path: Path
	required_workloads: tuple[str, ...]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			reference = _load_reference(self.reference_path)
		except (OSError, json.JSONDecodeError, ValueError) as exc:
			return CheckResult.failure(f"cannot load reference: {exc}")

		workloads = reference["workloads"]
		if not isinstance(workloads, dict):
			return CheckResult.failure("reference workloads must be an object")

		observed = set(workloads)
		expected = set(self.required_workloads)
		disallowed = sorted(name for name in observed if name not in _ALLOWED_WORKLOADS)
		missing = sorted(expected - observed)
		extra = sorted(observed - expected)

		if disallowed or missing or extra:
			parts: list[str] = []
			if disallowed:
				parts.append("disallowed workload names: " + ", ".join(disallowed))
			if missing:
				parts.append("missing required workloads: " + ", ".join(missing))
			if extra:
				parts.append("unexpected workloads: " + ", ".join(extra))
			return CheckResult.failure("; ".join(parts))

		return CheckResult.success(
			message=f"reference workloads match required set ({len(expected)})"
		)


def _expected_metrics(reference: dict[str, Any], workload: str) -> list[tuple[str, int, float]]:
	"""Return each metric with its expected value and relative tolerance for one workload in a
	reference.

	A metric is either a plain value checked with the reference's top-level rel_tolerance, or an
	object with its own value, rel_tolerance and source. Metrics a reference does not list are not
	checked.
	"""
	entry = reference["workloads"].get(workload)
	if not isinstance(entry, dict):
		raise ValueError(f"reference has no workload {workload!r}")
	expected: list[tuple[str, int, float]] = []
	for metric in METRIC_KEYS:
		value = entry.get(metric)
		if value is None:
			continue
		if isinstance(value, dict):
			expected.append((metric, int(value["value"]), float(value["rel_tolerance"])))
		else:
			expected.append((metric, int(value), float(reference["rel_tolerance"])))
	if not expected:
		raise ValueError(f"reference lists no metrics for workload {workload!r}")
	return expected


def _mismatches(observed: dict[str, int], expected: list[tuple[str, int, float]]) -> list[str]:
	"""Describe the metrics outside their tolerance for the report."""
	out: list[str] = []
	for metric, value, tolerance in expected:
		got = observed[metric]
		if abs(got - value) > tolerance * value:
			out.append(f"{metric} {got} vs {value} (+/-{tolerance:.1%})")
	return out


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkloadMatchesConfigurationCheck(BaseCheck):
	"""Pass when one workload's log matches either reference configuration.

	Each workload is compared on its own, so a run may use the smaller configuration for some
	workloads and the full size for others.
	"""

	repo_root: Path
	workload: str
	reference_paths: tuple[Path, ...]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		if self.workload not in _ALLOWED_WORKLOADS:
			return CheckResult.failure(f"disallowed workload name: {self.workload!r}")
		# Only allowlisted stems are used to build paths.
		observed = _parse_sim_log(self.repo_root / f"{self.workload}.log")
		if observed is None:
			return CheckResult.failure(f"missing or unparsable {self.workload}.log")

		reasons: list[str] = []
		for path in self.reference_paths:
			label = REFERENCE_LABELS.get(path.name, path.name)
			try:
				expected = _expected_metrics(_load_reference(path), self.workload)
			except (OSError, json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
				return CheckResult.failure(f"cannot load {path.name}: {exc}")
			mismatches = _mismatches(observed, expected)
			if not mismatches:
				checked = ", ".join(metric for metric, _, _ in expected)
				return CheckResult.success(
					message=f"{self.workload} matches the {label} ({checked})"
				)
			reasons.append(f"{label}: " + "; ".join(mismatches))

		return CheckResult.failure(
			f"{self.workload} matches neither configuration (" + " | ".join(reasons) + ")"
		)


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		repo_root = find_repo_root(self.workspace_path())
		references = (self.ref_path(RESULTS_REF), self.ref_path(FULL_RESULTS_REF))

		checks: list[BaseCheck] = []
		for path in references:
			stem = path.name.removesuffix(".ref.json").replace(".", "_")
			checks.append(self.path_check(name=f"{stem}_ref_exists", path=path, kind=PathKind.FILE))
			checks.append(
				ReferenceWorkloadsExactCheck(
					name=f"{stem}_ref_workloads_exact",
					reference_path=path,
					required_workloads=REQUIRED_WORKLOADS,
				)
			)
		checks.append(
			SimulationLogsPresentCheck(
				name="required_simulation_logs_present",
				repo_root=repo_root,
				required_logs=REQUIRED_SIM_LOGS,
			)
		)
		for workload in REQUIRED_WORKLOADS:
			checks.append(
				WorkloadMatchesConfigurationCheck(
					name=f"{workload}_matches_a_configuration",
					repo_root=repo_root,
					workload=workload,
					reference_paths=references,
				)
			)
		return tuple(checks)
