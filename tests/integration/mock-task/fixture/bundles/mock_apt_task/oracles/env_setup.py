"""Environment setup oracle, which always passes."""

from typing import Sequence

from evaluator.oracles.bases import TaskOracleEnvSetupBase
from evaluator.oracles.reporting import BaseCheck


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		return []
