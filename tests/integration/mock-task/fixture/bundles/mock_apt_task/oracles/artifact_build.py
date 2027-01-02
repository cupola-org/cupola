"""Artifact build oracle, which always passes."""

from typing import Sequence

from evaluator.oracles.bases import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	def requirements(self) -> Sequence[BaseCheck]:
		return []
