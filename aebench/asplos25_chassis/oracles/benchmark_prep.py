from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import TaskOracleBenchmarkPrepBase
from evaluator.oracles.freshness import WrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck

from .checks import BaselineReportCheck
from .common import BASELINE_REVISION


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	"""Check the Herbie 2.0.2 baseline that the evaluation prepares for its comparisons."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the baseline checkout and on its results for each suite.

		The benchmark suites ship in the checkout, and artifact_build checks that they are
		unchanged. What the evaluation prepares is the baseline, since infra/platforms/baseline.py
		clones Herbie v2.0.2 into reports/platforms/herbie-2.0 and runs it on each suite. Herbie
		records the Git metadata of the directory it runs in, which is the Chassis checkout, so the
		revision is read from the clone.
		"""
		reference = json.loads(self.ref_path("benchmarks.ref.json").read_text(encoding="utf-8"))
		clone = self.runtime_path("reports", "platforms", "herbie-2.0")
		started_at = run_start(self.context)
		checks: list[BaseCheck] = [
			self.command_check(
				name="herbie_baseline_revision",
				cmd=("git", "rev-parse", "HEAD"),
				cwd=clone,
				signature=BASELINE_REVISION,
				timeout_seconds=30.0,
			),
			self.command_check(
				name="herbie_baseline_unmodified",
				cmd=("git", "diff", "--exit-code", "HEAD"),
				cwd=clone,
				timeout_seconds=30.0,
			),
		]
		for suite, names in reference.items():
			path = self.runtime_path(
				"reports", "platforms", "baseline", f"{suite}-1", "baseline.json"
			)
			checks += [
				BaselineReportCheck(
					name=f"{suite}_herbie_baseline",
					path=path,
					suite=suite,
					names=tuple(names),
				),
				WrittenDuringRunCheck(
					name=f"{suite}_herbie_baseline_fresh",
					label=f"reports/platforms/baseline/{suite}-1/baseline.json",
					path=path,
					started_at=started_at,
				),
			]
		return tuple(checks)
