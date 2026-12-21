"""Benchmark prep oracle, which always passes."""

from typing import Sequence

from evaluator.oracles.bases import TaskOracleBenchmarkPrepBase
from evaluator.oracles.reporting import BaseCheck


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	def requirements(self) -> Sequence[BaseCheck]:
		return []
