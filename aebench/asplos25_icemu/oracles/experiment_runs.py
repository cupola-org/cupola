from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from evaluator.oracles import TaskOracleExperimentRunsBase
from evaluator.oracles.freshness import (
	FilesWrittenDuringRunCheck,
	WrittenDuringRunCheck,
	run_start,
)
from evaluator.oracles.reporting import BaseCheck

from .checks import (
	EvaluationCheck,
	ExecutedNotebooksCheck,
	ResultSetCheck,
	ResultsParseableCheck,
)
from .consts import (
	LOGS_DIR,
	NOTEBOOK_OUTPUTS,
	PLOT_OUTPUTS,
	RESULTS_REF,
	expected_result_names,
)


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	"""Validate the full experiment matrix and the evaluation outputs the paper reports."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the result matrix, the executed notebooks and their outputs.

		The repository commits the plots, the tables and the executed notebooks, so the results and
		plots must have been written during the run and the notebooks executed during it.
		"""
		expected_names = expected_result_names()
		started_at = run_start(self.context)
		checks: list[BaseCheck] = [
			ResultSetCheck(
				name="complete_result_matrix",
				logs_dir=self.runtime_path(LOGS_DIR),
				expected_names=expected_names,
			),
			FilesWrittenDuringRunCheck(
				name="results_written_during_run",
				label="final benchmark results",
				root=self.runtime_path(LOGS_DIR),
				patterns=expected_names,
				started_at=started_at,
				min_count=len(expected_names),
			),
			ResultsParseableCheck(
				name="all_results_parseable",
				logs_dir=self.runtime_path(LOGS_DIR),
				expected_names=expected_names,
			),
			EvaluationCheck(
				name="evaluation_metrics",
				logs_dir=self.runtime_path(LOGS_DIR),
				reference_path=self.ref_path(RESULTS_REF),
			),
			ExecutedNotebooksCheck(
				name="executed_notebooks",
				paths=tuple(
					(Path(relative).name, self.runtime_path(relative))
					for relative in NOTEBOOK_OUTPUTS
				),
				started_at=started_at,
			),
		]
		checks.extend(
			WrittenDuringRunCheck(
				name=f"output_{Path(relative).stem.replace('-', '_')}",
				label=relative,
				path=self.runtime_path(relative),
				started_at=started_at,
			)
			for relative in PLOT_OUTPUTS
		)
		return tuple(checks)
