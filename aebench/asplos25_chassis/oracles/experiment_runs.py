from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import CommandCheck, TaskOracleExperimentRunsBase
from evaluator.oracles.freshness import (
	FilesWrittenDuringRunCheck,
	WrittenDuringRunCheck,
	run_start,
)
from evaluator.oracles.reporting import BaseCheck

from .checks import NoShippedFigureCheck
from .common import (
	SOURCE_REVISION,
	TARGETS,
	ToolsCommandCheck,
	python_finder,
	racket_finder,
)

# Room for the Chassis server to load and combine the frontiers of every target in one call.
_SCORE_TIMEOUT_SECONDS = 1800.0

FIGURES = ("c-pareto.png", "baseline-pareto.png", "baseline-pareto2.png", "cost-vs-time.png")

# The per-target reports of each suite, relative to reports/platforms/output. Eight targets run on
# ARM and nine on x86-64, so two suites give at least 16 of each.
_TARGET_REPORTS = ("improve.json", "cross-compile-baseline.json", "herbie.json")
_MIN_TARGET_REPORTS = 16


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	"""Check the reports and figures, and score the aggregate frontiers."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the scoring of the reports and the checks that the run wrote them and the figures.

		score.py runs in the checkout with the python3 of the evaluation and racket on PATH, since it
		calls the artifact's Pareto helper, which starts the Chassis server. It also requires each
		results.json to equal the target reports that merge.py builds it from. The reports and the
		figures must be written during the run, and the figures must not be copies of the plots that
		the artifact ships under infra/figures. The scoring imports infra/platforms and runs the
		server in src, so this phase also requires them unchanged, whatever artifact_build finds.
		"""
		repo = self.runtime_path()
		output = self.runtime_path("reports", "platforms", "output")
		started_at = run_start(self.context)
		config = {
			"reference": json.loads(
				self.ref_path("benchmarks.ref.json").read_text(encoding="utf-8")
			),
			"source_revision": SOURCE_REVISION,
			"targets": sorted(TARGETS),
		}
		shipped = json.loads(self.ref_path("shipped_figures.ref.json").read_text(encoding="utf-8"))
		script = self.task_path("oracles", "score.py").read_text(encoding="utf-8")
		return (
			self.command_check(
				name="scoring_code_unmodified",
				cmd=("git", "diff", "--exit-code", "HEAD", "--", "infra/platforms", "src"),
				cwd=repo,
				timeout_seconds=30.0,
			),
			ToolsCommandCheck(
				name="chassis_aggregate_comparisons",
				finders=(python_finder(repo), racket_finder(repo)),
				inner=CommandCheck(
					name="chassis_aggregate_comparisons",
					cmd=("python3", "-B", "-c", script, json.dumps(config)),
					cwd=repo,
					timeout_seconds=_SCORE_TIMEOUT_SECONDS,
				),
			),
			FilesWrittenDuringRunCheck(
				name="merged_results_fresh",
				label="reports/platforms/output/<suite>-1/results.json",
				root=output,
				patterns=("*-1/results.json",),
				started_at=started_at,
				min_count=2,
			),
			*(
				FilesWrittenDuringRunCheck(
					name=f"{report.removesuffix('.json')}_reports_fresh",
					label=f"reports/platforms/output/<suite>-1/<target>/{report}",
					root=output,
					patterns=(f"*-1/*/{report}",),
					started_at=started_at,
					min_count=_MIN_TARGET_REPORTS,
				)
				for report in _TARGET_REPORTS
			),
			*(
				WrittenDuringRunCheck(
					name=f"{figure.removesuffix('.png')}_fresh",
					label=f"reports/platforms/output/{figure}",
					path=self.runtime_path("reports", "platforms", "output", figure),
					started_at=started_at,
				)
				for figure in FIGURES
			),
			NoShippedFigureCheck(name="figures_not_shipped_copies", root=output, shipped=shipped),
		)
