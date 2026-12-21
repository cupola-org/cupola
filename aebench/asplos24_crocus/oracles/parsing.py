from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from evaluator.oracles.oracle_checks_runtime import (
	OraclePath,
	RuntimeCheckExecutor,
	check_read_file_text,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult

# Regexes for the Table 1 rows. They read only the counts and ignore counterexample and runtime
# details. Example rows are Rules 98 86 (all types) / 93 (any type) ... 2 (0) and Type Insts. 377
# 245 28 104 4 (0).
_RULES_ROW = re.compile(
	r"^Rules\b\s+(\d+)\s+(\d+)\s*\(all types\)\s*/\s*(\d+)\s*\(any type\).*?(\d+)\s*\(\d+\)\s*$",
	re.MULTILINE,
)
_TYPE_INSTS_ROW = re.compile(
	r"^Type Insts\.\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s*\(\d+\)\s*$",
	re.MULTILINE,
)

_NAMED_USES = re.compile(r"Named uses:.*?=\s*([\d.]+)\s*%")
_NAMED_COVERED = re.compile(r"Named covered:.*?=\s*([\d.]+)\s*%")


@dataclass(frozen=True, slots=True, kw_only=True)
class FileContainsCheck(BaseCheck):
	"""Pass only if the file exists and contains every required substring."""

	path: OraclePath
	required: tuple[str, ...]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			text = check_read_file_text(self.path, encoding="utf-8", executor=executor)
		except (OSError, UnicodeError) as exc:
			return CheckResult.failure(f"failed to read {self.path}: {exc}")

		missing = [needle for needle in self.required if needle not in text]
		if missing:
			return CheckResult.failure(f"{self.path.name} missing expected signature(s): {missing}")

		return CheckResult.success(message=f"{self.path.name} contains all expected signatures")


@dataclass(frozen=True, slots=True, kw_only=True)
class Table1CountsCheck(BaseCheck):
	"""Validate the reproduced Table 1 counts against the reference.

	Totals and failure counts must match exactly. Success counts may fall below the reference by at
	most the tolerance, because timeouts that depend on the Z3 version can reduce them.
	"""

	path: OraclePath
	rules_total: int
	rules_success_all: int
	rules_success_any: int
	rules_failure: int
	type_insts_total: int
	type_insts_success: int
	type_insts_inapplicable: int
	type_insts_failure: int
	success_tolerance: int

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Parses the Rules and Type Insts. rows from the output file and compares them with the
		reference counts.

		It also fails when the all types success count is higher than the any type count, or when
		the Type Insts. success, timeout and inapplicable counts do not add up to the total. The
		class docstring gives the tolerances.
		"""
		try:
			text = check_read_file_text(self.path, encoding="utf-8", executor=executor)
		except (OSError, UnicodeError) as exc:
			return CheckResult.failure(f"failed to read {self.path}: {exc}")

		rules = _RULES_ROW.search(text)
		insts = _TYPE_INSTS_ROW.search(text)
		if rules is None or insts is None:
			return CheckResult.failure(
				"could not parse the Table 1 'Rules'/'Type Insts.' rows from the output"
			)

		r_total, r_succ_all, r_succ_any, r_fail = (int(g) for g in rules.groups())
		ti_total, ti_succ, ti_timeout, ti_inapp, ti_fail = (int(g) for g in insts.groups())

		errors: list[str] = []

		def expect_exact(label: str, got: int, want: int) -> None:
			if got != want:
				errors.append(f"{label}: got {got}, expected {want}")

		def expect_range(label: str, got: int, lo: int, hi: int) -> None:
			# The lower bound absorbs Z3 version differences. The upper bound catches inflated
			# output.
			if not (lo <= got <= hi):
				errors.append(f"{label}: got {got}, expected in [{lo}, {hi}]")

		# Rules row. Totals and failures are deterministic. Successes vary with Z3, so they get a
		# lower and an upper bound.
		expect_exact("rules_total", r_total, self.rules_total)
		expect_exact("rules_failure", r_fail, self.rules_failure)
		expect_range(
			"rules_success_all", r_succ_all, self.rules_success_all - self.success_tolerance, r_total
		)
		expect_range(
			"rules_success_any", r_succ_any, self.rules_success_any - self.success_tolerance, r_total
		)
		# The all types criterion is stricter than any type, so its count cannot be higher.
		if r_succ_all > r_succ_any:
			errors.append(
				f"rules success ordering violated: all={r_succ_all} > any={r_succ_any}"
			)

		# Type Insts. row. Total, failures, and inapplicable do not vary between runs, so they must
		# match exactly.
		expect_exact("type_insts_total", ti_total, self.type_insts_total)
		expect_exact("type_insts_failure", ti_fail, self.type_insts_failure)
		expect_exact("type_insts_inapplicable", ti_inapp, self.type_insts_inapplicable)
		# Successes may fall by the Z3 tolerance but cannot exceed the total.
		expect_range(
			"type_insts_success", ti_succ, self.type_insts_success - self.success_tolerance, ti_total
		)
		# Partition identity, success + timeout + inapplicable == total. Failure is a separate
		# annotation for a counterexample found, and (0) means 0 true failures, so it is not part of
		# this sum. This lets successes and timeouts trade off under Z3 while it rejects made-up
		# counts.
		if ti_succ + ti_timeout + ti_inapp != ti_total:
			errors.append(
				f"type insts partition mismatch: success({ti_succ}) + timeout({ti_timeout}) "
				f"+ inapplicable({ti_inapp}) = {ti_succ + ti_timeout + ti_inapp} != total({ti_total})"
			)

		if errors:
			return CheckResult.failure("Table 1 mismatch: " + "; ".join(errors))

		return CheckResult.success(
			message=(
				f"Table 1 reproduced: rules {r_total} (success {r_succ_all}/{r_succ_any}, "
				f"fail {r_fail}); type insts {ti_total} (success {ti_succ}, timeout {ti_timeout}, "
				f"inapplicable {ti_inapp}, fail {ti_fail})"
			)
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class CoveragePercentCheck(BaseCheck):
	"""Validate the Named uses and Named covered percentages, which are deterministic on the saved
	CSVs.
	"""

	path: OraclePath
	expected_uses_pct: float
	expected_covered_pct: float
	epsilon: float

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			text = check_read_file_text(self.path, encoding="utf-8", executor=executor)
		except (OSError, UnicodeError) as exc:
			return CheckResult.failure(f"failed to read {self.path}: {exc}")

		uses = _last_pct(_NAMED_USES.findall(text))
		covered = _last_pct(_NAMED_COVERED.findall(text))
		if uses is None or covered is None:
			return CheckResult.failure(
				f"could not parse 'Named uses'/'Named covered' percentages from {self.path.name}"
			)

		errors: list[str] = []
		if abs(uses - self.expected_uses_pct) > self.epsilon:
			errors.append(f"named uses {uses}% != expected {self.expected_uses_pct}%")
		if abs(covered - self.expected_covered_pct) > self.epsilon:
			errors.append(f"named covered {covered}% != expected {self.expected_covered_pct}%")

		if errors:
			return CheckResult.failure("coverage mismatch: " + "; ".join(errors))

		return CheckResult.success(message=f"coverage reproduced: uses {uses}%, covered {covered}%")


def _last_pct(matches: Sequence[str]) -> float | None:
	if not matches:
		return None
	try:
		return float(matches[-1])
	except ValueError:
		return None
