from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from evaluator.oracles.freshness import read_sha256
from evaluator.oracles.oracle_checks_runtime import (
	OraclePath,
	RuntimeCheckExecutor,
	check_read_file_text,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult

# The statuses with which Herbie reports a benchmark it produced no program for.
FAILED_STATUSES = ("timeout", "error", "crash")


@dataclass(frozen=True, slots=True, kw_only=True)
class BaselineReportCheck(BaseCheck):
	"""Checks the Herbie 2.0.2 results that baseline.py copies to baseline/<suite>-1/baseline.json.

	The report must come from a run with seed 1 and a positive iteration count, and must have one
	test for each reference benchmark of the suite. The message lists the benchmarks that Herbie
	timed out or failed on, which the comparison leaves out.
	"""

	path: OraclePath
	suite: str
	names: Sequence[str]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			report = json.loads(check_read_file_text(self.path, executor=executor))
			seed = report["seed"]
			iterations = report["iterations"]
			tests = report["tests"]
			names = [test["name"] for test in tests]
			statuses = {test["name"]: test["status"] for test in tests}
		except (OSError, RuntimeError, UnicodeError, ValueError, KeyError, TypeError) as exc:
			return CheckResult.failure(f"{self.suite}: cannot read the Herbie baseline: {exc}")
		if seed != "1" or type(iterations) is not int or iterations <= 0:
			return CheckResult.failure(
				f"{self.suite}: the Herbie baseline ran with seed {seed!r} and {iterations!r} "
				"iterations, not with seed 1"
			)
		if len(names) != len(set(names)) or set(names) != set(self.names):
			missing = sorted(set(self.names) - set(names))
			extra = sorted(set(names) - set(self.names))
			return CheckResult.failure(
				f"{self.suite}: the Herbie baseline has {len(names)} tests for the "
				f"{len(self.names)} benchmarks, missing {missing[:5]}, unexpected {extra[:5]}"
			)
		failed = sorted(name for name, status in statuses.items() if status in FAILED_STATUSES)
		return CheckResult.success(
			f"{self.suite}: Herbie 2.0.2 ran all {len(names)} benchmarks with seed 1, and failed or "
			f"timed out on {len(failed)} of them {failed}"
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class NoShippedFigureCheck(BaseCheck):
	"""Fails when a figure is byte for byte one of the plots that ASPLOS25.md shows.

	The artifact ships each figure of four machines and of the tutorial under infra/figures, and
	several of them share a file name, so NoShippedCopiesCheck, which takes one checksum for each
	path, does not fit. A missing figure passes, since other checks require it.

	Attributes:
		root: The directory of the figures.
		shipped: The SHA-256 of each shipped plot, keyed by its file name and then its path.
	"""

	root: OraclePath
	shipped: Mapping[str, Mapping[str, str]]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		try:
			digests = read_sha256(self.root, sorted(self.shipped), executor)
		except OSError as exc:
			return CheckResult.failure(str(exc))
		copies = [
			f"{name} equals {shipped_path}"
			for name, digest in sorted(digests.items())
			for shipped_path, shipped_digest in sorted(self.shipped[name].items())
			if digest == shipped_digest
		]
		if copies:
			return CheckResult.failure("figures copied from the artifact, " + ", ".join(copies))
		return CheckResult.success(f"none of the {len(digests)} figures found is a shipped plot")
