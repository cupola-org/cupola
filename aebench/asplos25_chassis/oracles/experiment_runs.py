from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import CommandCheck, PathKind, TaskOracleExperimentRunsBase
from evaluator.oracles.reporting import BaseCheck

from .common import (
	SOURCE_REVISION,
	TARGETS,
	ToolsCommandCheck,
	python_finder,
	racket_finder,
)

# Enough for the Pareto helper to combine the frontiers of every target in one Racket server.
_SCORE_TIMEOUT_SECONDS = 900.0

FIGURES = ("c-pareto.png", "baseline-pareto.png", "baseline-pareto2.png", "cost-vs-time.png")


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	"""Check the reports and figures, and score the aggregate frontiers."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the scoring of the reports and a check of each figure.

		score.py runs in the checkout with the python3 of the evaluation and racket on PATH, since it
		calls the artifact's Pareto helper, which starts the Chassis server.
		"""
		repo = self.runtime_path()
		config = {
			"reference": json.loads(
				self.ref_path("benchmarks.ref.json").read_text(encoding="utf-8")
			),
			"source_revision": SOURCE_REVISION,
			"targets": sorted(TARGETS),
		}
		script = self.task_path("oracles", "score.py").read_text(encoding="utf-8")
		return (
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
			*(
				self.path_check(
					name=figure,
					path=self.runtime_path("reports", "platforms", "output", figure),
					kind=PathKind.FILE,
				)
				for figure in FIGURES
			),
		)
