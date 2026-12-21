from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles.bases import CaseOracleExperimentRunsBase
from evaluator.oracles.checks import PathKind
from evaluator.oracles.reporting import BaseCheck

from .common import BASELINE_REVISION


class OracleExperimentRuns(CaseOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		# Herbie's report Git metadata comes from the evaluation cwd, not its installed package.
		return (
			self.command_check(
				name="herbie_baseline_revision",
				cmd=("git", "rev-parse", "HEAD"),
				cwd=self.runtime_path("reports", "platforms", "herbie-2.0"),
				signature=BASELINE_REVISION,
				timeout_seconds=30,
			),
			self.command_check(
				name="herbie_baseline_unmodified",
				cmd=("git", "diff", "--exit-code", "HEAD"),
				cwd=self.runtime_path("reports", "platforms", "herbie-2.0"),
				timeout_seconds=30,
			),
			self.command_check(
				name="chassis_aggregate_comparisons",
				cmd=(
					"python3",
					"-m",
					"oracles.score",
					str(self.executor.resolve_path(self.ref_path("benchmarks.ref.json"))),
				),
				env={"PYTHONPATH": str(self.executor.resolve_path(self.case_path()))},
				cwd=self.runtime_path(),
				timeout_seconds=600,
			),
			*(
				self.path_check(
					name=figure,
					path=self.runtime_path("reports", "platforms", "output", figure),
					kind=PathKind.FILE,
				)
				for figure in (
					"c-pareto.png",
					"baseline-pareto.png",
					"baseline-pareto2.png",
					"cost-vs-time.png",
				)
			),
		)
