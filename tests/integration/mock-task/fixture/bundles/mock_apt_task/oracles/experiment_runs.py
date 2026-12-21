"""Experiment runs oracle, which always passes."""

from typing import Sequence

from evaluator.oracles.bases import TaskOracleExperimentRunsBase
from evaluator.oracles.reporting import BaseCheck


class OracleExperimentRuns(TaskOracleExperimentRunsBase):
	def requirements(self) -> Sequence[BaseCheck]:
		return []
