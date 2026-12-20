from __future__ import annotations

import json
from collections.abc import Sequence

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.freshness import WrittenDuringRunCheck, run_start
from evaluator.oracles.reporting import BaseCheck

from .parsing import CalchasMetricsCheck, ExperimentLogCheck, LogMatchesMetricsCheck


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	"""Validate the complete Figure 12 and 13 logs and their prediction metrics."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the logs, the metric files and the paper's claims.

		Each log must be complete, and the thresholded result it prints for each predictor must match
		the prob row of that predictor's metric file. Hand-written files could still agree, so the
		logs and the metric files must also have been written during the run.
		"""
		reference = json.loads(self.ref_path("results.ref.json").read_text(encoding="utf-8"))
		started_at = run_start(self.context)
		checks: list[BaseCheck] = []
		for figure, specs in reference["figures"].items():
			log_path = self.runtime_path("evaluation", f"{figure}.log")
			checks += [
				ExperimentLogCheck(
					name=f"{figure}_log",
					path=log_path,
					figure=figure,
					required=tuple(reference["log_signatures"][figure]),
				),
				LogMatchesMetricsCheck(
					name=f"{figure}_log_matches_metrics",
					log_path=log_path,
					directory=self.runtime_path("evaluation", figure),
					figure=figure,
					specs=specs,
				),
				WrittenDuringRunCheck(
					name=f"{figure}_log_fresh",
					label=f"evaluation/{figure}.log",
					path=log_path,
					started_at=started_at,
				),
			]
			for filename in specs:
				checks.append(
					WrittenDuringRunCheck(
						name=f"{figure}_{filename.removesuffix('.csv')}_fresh",
						label=f"evaluation/{figure}/{filename}",
						path=self.runtime_path("evaluation", figure, filename),
						started_at=started_at,
					)
				)
		checks.append(
			CalchasMetricsCheck(
				name="prediction_metrics",
				root=self.runtime_path("evaluation"),
				reference=reference,
			)
		)
		return tuple(checks)
